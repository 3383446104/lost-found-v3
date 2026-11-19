# app/api/items.py
import os
import json
import time
import uuid
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
import numpy as np
from ..config import settings, match_threshold
from ..database import get_db_connection, vector_to_json, json_to_vector, CATEGORIES
from ..dependencies.auth import get_current_user, resolve_optional_viewer
from ..utils.file import allowed_file
from ..utils.privacy import mask_phone
from ..utils.time_utils import format_beijing_time, days_since_utc
from ..utils.text_clean import clean_title


def _is_claim_party(item_id: int, user_id: Optional[int]) -> bool:
    """该用户是否为这件物品**已通过/已完成**认领的申请人。

    用于 ``get_item`` 的可见性例外：认领中（claiming）物品不进公共列表，
    但当事申请人必须能打开详情页 —— 否则「认领通过后查看发布者完整联系方式」
    这条业务链路（FR-CLAIM-05）在页面上根本走不到。

    只认 status ∈ {1, 3}：待审核（0）不享受例外，避免"提交申请即可围观"。
    """
    if not user_id:
        return False
    with get_db_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM claims WHERE item_id=? AND claimer_id=? AND status IN (1, 3) LIMIT 1",
            (item_id, user_id),
        ).fetchone()
    return bool(row)
from ..clip_service import clip_service
from ..validators import validate_item_title, validate_contact
from ..logger import logger
from ..models.match import MatchRequest
from ..services.match_service import find_dim_mismatch


router = APIRouter(prefix="/items", tags=["物品"])

# ---------- 配置默认值 ----------
MAX_UPLOAD_SIZE = getattr(settings, "MAX_UPLOAD_SIZE", 5 * 1024 * 1024)
ALLOWED_EXTENSIONS = getattr(settings, "ALLOWED_EXTENSIONS", {"jpg", "jpeg", "png", "gif", "webp"})


def _match_threshold_default() -> float:
    """手动匹配默认下界（v3.5.0-R-T4）。

    **每次调用时**从 ``config.match_threshold()`` 读取（按打分口径分派 v1/v2 阈值），
    与同模块的 ``resolve_legend()`` 共享**同一数据源**。

    历史：旧实现 ``MATCH_THRESHOLD = getattr(settings, ...)`` 是**导入期快照**——
    与 ``resolve_legend()`` 的「每次访问 settings」语义不一致；线上通过环境变量
    调整 ``MATCH_THRESHOLD_MANUAL`` 后，旧快照仍读旧值，配置变更**只在图例**生效、
    实际过滤仍按旧值，行为割裂。
    """
    return match_threshold("manual")


def resolve_legend() -> dict:
    """解析前端图例阈值（C5：图例派生，单一数据源）。

    ``legend.high`` = 能触发**自动推送**的区间下界（默认 = ``MATCH_THRESHOLD_AUTO``）；
    ``legend.mid``  = **手动匹配**的宽松下界（默认 = ``MATCH_THRESHOLD_MANUAL``）。
    ``MATCH_LEGEND_HIGH`` / ``MATCH_LEGEND_MID`` 为可选覆盖（None 即派生）。

    Returns:
        ``{"high": float, "mid": float}``，随 ``POST /match`` 响应的 ``legend`` 字段下发，
        彻底消除前端硬编码（v3.4.1：前端 0.75/0.5 vs 后端 0.20）割裂。
    """
    high = settings.MATCH_LEGEND_HIGH
    mid = settings.MATCH_LEGEND_MID
    if high is None:
        high = match_threshold("auto")
    if mid is None:
        mid = match_threshold("manual")
    return {"high": float(high), "mid": float(mid)}


# ---------- 辅助函数 ----------
def _query_dim(query_img_vec, query_text_vec) -> Optional[int]:
    """当前模型输出的向量维度（= 查询向量长度；无图无文 → ``None``）。

    以**实际查询向量长度**为准（而非 config 声明值）：它才真正反映
    「当前运行模型」的输出维度，可同时覆盖「切了模型但库未重嵌入」的场景。
    """
    if query_img_vec is not None:
        return len(query_img_vec)
    if query_text_vec is not None:
        return len(query_text_vec)
    return None


def _assert_vector_dims_match(query_dim: Optional[int], target_items) -> None:
    """R2 维度预检：库中目标向量维度 ≠ 当前模型维度 → 抛 ``HTTPException(500)``。

    动机：打分循环的 ``except → continue`` 会把「未重嵌入导致的 ``np.dot`` 维度不符」
    **静默**吞成「匹配为空」（HTTP 200 + ``matches: []``），与「真的没找到」外观一致
    → 全站匹配静默失效。此预检在**逐条打分前**把该情形变成**明确错误**，
    提示先运行重嵌入脚本。检测逻辑复用 ``match_service.find_dim_mismatch``。
    """
    mismatch_dim = find_dim_mismatch(query_dim, target_items)
    if mismatch_dim is not None:
        raise HTTPException(
            500,
            f"向量维度不匹配（库中 {mismatch_dim} 维 / 当前模型 {query_dim} 维），"
            "请先运行 scripts/reembed_all_vectors.py 重嵌入",
        )


def is_safe_path(base_dir: str, target_path: str) -> bool:
    base = os.path.abspath(base_dir)
    target = os.path.abspath(os.path.join(base, os.path.basename(target_path)))
    return os.path.commonpath([base, target]) == base

def delete_file_if_exists(file_path: str):
    if file_path and os.path.exists(file_path):
        try:
            os.remove(file_path)
        except Exception as e:
            logger.warning(f"删除文件失败: {file_path}, 错误: {e}")

def is_temp_file(file_path: str) -> bool:
    return file_path and os.path.basename(file_path).startswith("temp_")


def purge_stale_temp_files() -> int:
    """清理超过 ``TEMP_IMAGE_TTL_HOURS`` 的临时匹配图，返回删除数量。

    WHY（v3.7.3）：匹配后**不再立即删除**临时图 —— 用户经常要改条件（换类别、
    补文字）后重新匹配，每次都要重传会打断操作。但也不能无限堆积，故改为
    **惰性清理**：每次 ``/temp-upload`` 顺带扫一次目录。成本只是几十个文件的
    ``listdir``，比挂定时任务简单，也不会在没人用的时候空转。
    """
    ttl_hours = int(getattr(settings, "TEMP_IMAGE_TTL_HOURS", 24) or 0)
    if ttl_hours <= 0:
        return 0
    cutoff = time.time() - ttl_hours * 3600
    removed = 0
    try:
        for name in os.listdir(settings.UPLOAD_FOLDER):
            if not name.startswith("temp_"):
                continue
            full = os.path.join(settings.UPLOAD_FOLDER, name)
            try:
                if os.path.isfile(full) and os.path.getmtime(full) < cutoff:
                    os.remove(full)
                    removed += 1
            except OSError:
                continue
    except FileNotFoundError:
        return 0
    except OSError as e:
        logger.warning(f"清理临时图片失败: {e}")
        return removed
    if removed:
        logger.info(f"清理过期临时图片 {removed} 个（TTL={ttl_hours}h）")
    return removed


# ---------- v3.6.0 多图辅助 ----------
MAX_IMAGES = 3  # 每物品最多 3 张图


def _parse_stored_images(item_row) -> List[str]:
    """解析物品已存图片有序列表（images JSON；缺省回退单图 image_path）。"""
    item_row = dict(item_row) if item_row is not None else None
    if item_row and item_row.get("images"):
        try:
            arr = json.loads(item_row["images"])
            if isinstance(arr, list):
                return [s for s in arr if s]
        except (json.JSONDecodeError, TypeError):
            logger.warning(f"物品 {item_row.get('id')} 的 images 字段解析失败，回退单图")
    if item_row and item_row.get("image_path"):
        return [item_row["image_path"]]
    return []


async def _save_upload(file: UploadFile) -> str:
    """保存一个上传文件到 UPLOAD_FOLDER（校验类型与大小），返回磁盘路径。"""
    content = await file.read()
    if not allowed_file(file.filename, content):
        raise HTTPException(400, "文件类型不支持")
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(400, f"图片大小不能超过 {MAX_UPLOAD_SIZE//1024//1024}MB")
    ext = os.path.splitext(file.filename)[1][1:].lower()
    filename = f"{uuid.uuid4().hex}.{ext}" if ext else uuid.uuid4().hex
    file_path = os.path.join(settings.UPLOAD_FOLDER, filename)
    try:
        with open(file_path, "wb") as f:
            f.write(content)
    except Exception as e:
        logger.error(f"保存图片失败: {e}")
        raise HTTPException(500, "图片上传失败，请稍后重试")
    return file_path


def _aggregate_query_vectors(vectors) -> np.ndarray:
    """多图查询聚合：各向量 L2 归一化 → 均值 → 再归一化（参考项目「多图综合评分」）。

    聚合只发生在查询侧向量层面，不触碰 compute_match_detail 与阈值尺度。
    """
    if not vectors:
        raise ValueError("vectors 不能为空")
    vecs = []
    for v in vectors:
        v = np.asarray(v, dtype=np.float32)
        norm = float(np.linalg.norm(v))
        vecs.append(v / norm if norm > 0 else v)
    mean = np.mean(vecs, axis=0)
    norm = float(np.linalg.norm(mean))
    return mean / norm if norm > 0 else mean

# ---------- 接口 ----------
@router.post("/", status_code=201)
async def create_item(
        type: str = Form(...),
        title: str = Form(...),
        description: str = Form(""),
        category: str = Form("其他"),
        contact: str = Form(""),
        location: str = Form(""),
        image: Optional[UploadFile] = File(None),
        images: Optional[List[UploadFile]] = File(None),
        current_user: dict = Depends(get_current_user)
):
    """发布物品（失物/招领；v3.6.0 支持 1-3 张图，首图作封面，仅封面参与向量检索）"""
    if type not in ['lost', 'found']:
        raise HTTPException(400, "物品类型无效")

    valid, msg = validate_item_title(title)
    if not valid:
        raise HTTPException(400, msg)
    valid, msg = validate_contact(contact)
    if not valid:
        raise HTTPException(400, msg)

    if image == "":
        image = None

    # 归一化上传文件列表：优先 images 多图字段；兼容旧单图字段 image
    files: List[UploadFile] = []
    if images:
        files = list(images)
    elif image is not None and image.filename:
        files = [image]
    if len(files) > MAX_IMAGES:
        raise HTTPException(400, f"最多上传 {MAX_IMAGES} 张图片")

    saved_paths: List[str] = []
    image_path = None
    image_vector = None
    try:
        for i, f in enumerate(files):
            p = await _save_upload(f)
            saved_paths.append(p)
            if i == 0:
                image_path = p
        if image_path:
            # 仅封面参与向量检索（匹配口径不变）
            image_vector = await run_in_threadpool(clip_service.get_image_feature, image_path)
    except HTTPException:
        for p in saved_paths:
            delete_file_if_exists(p)
        raise
    except Exception as e:
        for p in saved_paths:
            delete_file_if_exists(p)
        logger.error(f"图片特征提取失败: {e}")
        raise HTTPException(500, "图片特征提取失败")

    text_vector = None
    title_vector = None
    full_text = f"{title} {description}".strip()
    if full_text:
        try:
            text_vector = await run_in_threadpool(clip_service.get_text_feature, full_text)
            # v3.7.0：标题单独编码。全文向量会被描述稀释，标题才是「是什么」。
            # v3.7.2：编码的是**关键词化**后的标题 —— 原始标题里的场景词
            # （操场/捡到/一个）会把物品词稀释成嵌合体，实测会让正解余弦
            # 低于无关项（房卡 0.5621 vs 眼镜 0.7725）。见 utils/text_clean。
            keyword = clean_title(title)
            if keyword:
                title_vector = await run_in_threadpool(clip_service.get_text_feature, keyword)
        except Exception as e:
            for p in saved_paths:
                delete_file_if_exists(p)
            logger.error(f"文本特征提取失败: {e}")
            raise HTTPException(500, "文本特征提取失败")

    cover_name = os.path.basename(image_path) if image_path else None
    images_json = json.dumps([os.path.basename(p) for p in saved_paths]) if saved_paths else None

    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO items (type, title, description, category, image_path,
                                   images, cover_image, image_vector, text_vector, title_vector,
                                   contact, location, status, user_id, review_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (type, title, description, category, image_path,
                  images_json, cover_name,
                  vector_to_json(image_vector), vector_to_json(text_vector),
                  vector_to_json(title_vector),
                  contact, location, 'pending', current_user['user_id'], 'pending'))
            item_id = cursor.lastrowid
    except Exception as e:
        for p in saved_paths:
            delete_file_if_exists(p)
        logger.error(f"数据库插入失败: {e}")
        raise HTTPException(500, "发布失败，请检查内容后重试")

    logger.info(f"用户 {current_user['user_id']} 发布了物品 {item_id}（{len(saved_paths)} 张图）")
    return {"success": True, "id": item_id}


@router.get("/")
async def get_items(
    request: Request,
    type: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    keyword: Optional[str] = Query(""),
    user_id: Optional[int] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0)
):
    """获取物品列表（首页统一规则：已审核+活跃 OR 自己的物品，管理员也不例外）"""
    # C1：公开接口身份统一经 resolve_optional_viewer 解析；
    # 无/非法 token 或 status!='active'（disabled/deleted）一律降级为匿名。
    viewer = resolve_optional_viewer(request)
    viewer_id = viewer["user_id"] if viewer else None
    is_admin = bool(viewer and viewer.get("role") == "admin")

    with get_db_connection() as conn:
        cursor = conn.cursor()
        base_query = """SELECT id, type, title, description, category, image_path, cover_image, images,
                          contact, location, status, review_status, user_id, created_at, review_time
                   FROM items WHERE 1=1"""
        count_query = "SELECT COUNT(*) AS total FROM items WHERE 1=1"
        params = []
        count_params = []

        # 可见性规则分两种上下文：
        # - 「我的发布」上下文（user_id = 自己）：展示自己的全部物品（含待审/驳回，排除已找回/已关闭）
        # - 公共浏览（首页/大厅）：仅 已审核 + 活跃（驳回/待审物品只出现在管理后台与个人中心，不进公共大厅）
        if user_id and user_id == viewer_id:
            base_query += " AND status NOT IN ('claimed', 'closed')"
            count_query += " AND status NOT IN ('claimed', 'closed')"
        else:
            base_query += " AND review_status = 'approved' AND status = 'active'"
            count_query += " AND review_status = 'approved' AND status = 'active'"

        if user_id:
            base_query += " AND user_id = ?"
            count_query += " AND user_id = ?"
            params.append(user_id)
            count_params.append(user_id)
        if type:
            base_query += " AND type = ?"
            count_query += " AND type = ?"
            params.append(type)
            count_params.append(type)

        if category:
            base_query += " AND category = ?"
            count_query += " AND category = ?"
            params.append(category)
            count_params.append(category)
        if keyword:
            base_query += " AND (title LIKE ? OR description LIKE ?)"
            count_query += " AND (title LIKE ? OR description LIKE ?)"
            params.extend([f'%{keyword}%', f'%{keyword}%'])
            count_params.extend([f'%{keyword}%', f'%{keyword}%'])

        cursor.execute(count_query, count_params)
        total = cursor.fetchone()['total']

        base_query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        cursor.execute(base_query, params)
        items = [dict(row) for row in cursor.fetchall()]

    for item in items:
        item['created_at'] = format_beijing_time(item.get('created_at'))
        item['review_time'] = format_beijing_time(item.get('review_time'))
        # 隐私：联系方式仅发布者本人/管理员可见完整号码，其余一律脱敏
        if not (is_admin or item.get('user_id') == viewer_id):
            item['contact'] = mask_phone(item.get('contact'))

    return {"items": items, "total": total}


@router.get("/categories")
async def get_categories():
    """获取类别列表（v3.6.0 表驱动：查 categories 表；空表回退常量，响应结构不变）"""
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM categories ORDER BY sort_no ASC, id ASC")
        names = [r["name"] for r in cursor.fetchall()]
    if not names:
        names = list(CATEGORIES)
    return {"categories": names}


@router.get("/uploads/{filename:path}")
async def uploaded_file(filename: str):
    """访问图片（公开）"""
    base_name = os.path.basename(filename)
    if '..' in base_name or '/' in base_name or '\\' in base_name:
        raise HTTPException(400, "非法文件名")
    file_path = os.path.join(settings.UPLOAD_FOLDER, base_name)
    if not os.path.exists(file_path):
        raise HTTPException(404, "图片不存在")
    return FileResponse(file_path)


@router.get("/recommend")
async def recommend_items(
    limit: int = Query(8, ge=1, le=20),
    type: Optional[str] = Query(None, description="可选：仅推荐 lost / found")
):
    """首页「为你推荐」：自动展示一排**最近审核通过**的物品（review_time 降序，缺失回退发布时间）。

    注意：本路由须注册在 ``/{item_id:int}`` 之前（静态路径优先）。
    """
    params: List = []
    where = "status = 'active' AND review_status = 'approved'"
    if type:
        if type not in ("lost", "found"):
            raise HTTPException(400, "type 必须为 lost 或 found")
        where += " AND items.type = ?"
        params.append(type)

    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"""SELECT id, type, title, description, category, image_path, cover_image,
                       images, location, created_at
                FROM items WHERE {where}
                ORDER BY COALESCE(review_time, created_at) DESC LIMIT ?""",
            params + [limit],
        )
        items = [dict(r) for r in cursor.fetchall()]

    for item in items:
        item['created_at'] = format_beijing_time(item.get('created_at'))
    return {"items": items}


@router.get("/{item_id:int}")
async def get_item(item_id: int, request: Request):
    """获取物品详情（公开，未审核物品仅限发布者/管理员查看）"""
    with get_db_connection() as conn:
        cursor = conn.cursor()
        # 显式列清单：不 SELECT *，避免把内部向量列泄露给客户端
        cursor.execute('''
            SELECT id, type, title, description, category, image_path,
                   image_vector, text_vector, contact, location, status,
                   user_id, review_status, reviewer_id, review_time, reject_reason,
                   is_recommend, created_at, updated_at, cover_image, images
            FROM items WHERE id = ?
        ''', (item_id,))
        item = cursor.fetchone()
        if not item:
            raise HTTPException(404, "物品不存在")

    # C1：公开接口身份统一经 resolve_optional_viewer 解析；
    # 无/非法 token 或 status!='active'（disabled/deleted）降级为匿名，
    # 从而不再以「属主」身份放行自己的未审核物品。
    viewer = resolve_optional_viewer(request)
    viewer_id = viewer["user_id"] if viewer else None
    is_admin = bool(viewer and viewer["role"] == "admin")

    if not (is_admin or item['user_id'] == viewer_id):
        if item['review_status'] != 'approved':
            raise HTTPException(404, "物品不存在")
        # 认领中的物品对**非属主**默认不可见（公共列表也按 status='active' 过滤）；
        # 但交接当事方必须例外，否则「同意认领后从认领中心点进来」直接 404：
        #   - 申请人需要该页面展示发布者完整联系方式（FR-CLAIM-05 的分级可见）；
        #   - 交接完成（claimed）后双方也应能回看。
        if item['status'] != 'active' and not _is_claim_party(item_id, viewer_id):
            raise HTTPException(404, "物品不存在")

    result = dict(item)
    result.pop('image_vector', None)
    result.pop('text_vector', None)
    if not (is_admin or result['user_id'] == viewer_id):
        result.pop('user_id', None)
        # 隐私：联系方式对非发布者/非管理员脱敏（138****1234），并标记，便于前端提示
        has_contact = bool(result.get('contact'))
        result['contact'] = mask_phone(result.get('contact'))
        result['contact_masked'] = has_contact
    result['created_at'] = format_beijing_time(result.get('created_at'))
    result['review_time'] = format_beijing_time(result.get('review_time'))
    return {"item": result}


@router.get("/{item_id:int}/similar")
async def similar_items(
    item_id: int,
    limit: int = Query(6, ge=1, le=12),
):
    """详情页相似推荐（v3.6.0，公开异步加载）：失物推相似招领 / 招领推相似失物。

    复用物品自身的图/文向量作查询，走 ``compute_match_detail`` 同一打分口径，
    以 content_score ≥ 手动阈值过滤、reference_score 降序返回。
    """
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, type, image_vector, text_vector, review_status, status FROM items WHERE id = ?",
            (item_id,),
        )
        target = cursor.fetchone()
        if not target:
            raise HTTPException(404, "物品不存在")
        # 相似推荐只读、不涉及隐私，故只要求**已审核通过**，不再要求 status='active'。
        # 否则属主/申请人在详情页（物品处于 claiming/claimed）时，
        # 这个子请求会 404，被全局拦截器弹成「物品不存在」，看起来像页面坏了。
        if target['review_status'] != 'approved':
            raise HTTPException(404, "物品不存在")

        opposite = 'found' if target['type'] == 'lost' else 'lost'
        cursor.execute(
            """SELECT id, title, description, image_vector, text_vector, title_vector,
                      image_path, cover_image, category, location, created_at
               FROM items
               WHERE type = ? AND status = 'active' AND review_status = 'approved' AND id != ?""",
            (opposite, item_id),
        )
        candidates = cursor.fetchall()

    query_img_vec = json_to_vector(target['image_vector'])
    query_text_vec = json_to_vector(target['text_vector'])
    if query_img_vec is None and query_text_vec is None:
        return {"items": [], "legend": resolve_legend()}

    # 相似推荐是**系统主动呈现**（用户没在搜），误报成本高于手动检索结果，
    # 故门槛取 auto 档而非 manual 档：manual（0.6763）会把 69% 的弱相关物品推到详情页，
    # 用户看到"69% + 高度疑似"只会觉得系统不靠谱。
    threshold = match_threshold("auto")
    results = []
    for cand in candidates:
        cand_img = json_to_vector(cand['image_vector'])
        cand_text = json_to_vector(cand['text_vector'])
        if cand_img is None and cand_text is None:
            continue
        days_old = days_since_utc(cand['created_at'])
        try:
            detail = await run_in_threadpool(
                clip_service.compute_match_detail,
                query_img_vec, query_text_vec, cand_img, cand_text,
                cat1='', cat2=cand['category'] or '',
                loc1='', loc2=cand['location'] or '',
                days_old=days_old,
                # 查询侧是「物品自身」而非用户输入 → 不启用字面特征（query_text 留空），
                # 避免同标题物品被自比抬分。
                title_vec2=json_to_vector(cand['title_vector']),
                target_title=cand['title'] or '',
                target_desc=cand['description'] or '',
            )
        except Exception as e:
            logger.warning(f"相似推荐打分失败（物品 {cand['id']}，已跳过）: {e}")
            continue
        if detail["content_score"] >= threshold:
            results.append({
                "id": cand['id'],
                "title": cand['title'],
                "category": cand['category'],
                "location": cand['location'],
                "image_path": cand['image_path'],
                "cover_image": cand['cover_image'],
                "similarity": round(detail["reference_score"], 6),
                "level": detail["level"],
            })

    results.sort(key=lambda x: x['similarity'], reverse=True)
    return {"items": results[:limit], "legend": resolve_legend()}


@router.put("/{item_id:int}/mark-claimed")
async def mark_item_claimed(
    item_id: int,
    current_user: dict = Depends(get_current_user)
):
    """发布者标记物品已找回/已认领（自标记，替代原确认/拒绝流程）"""
    user_id = current_user['user_id']

    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            'SELECT id, user_id, title, type, status FROM items WHERE id = ?',
            (item_id,)
        )
        item = cursor.fetchone()

        if not item:
            raise HTTPException(404, "物品不存在")
        if item['user_id'] != user_id:
            cursor.execute('SELECT role FROM users WHERE id = ?', (user_id,))
            u = cursor.fetchone()
            if not u or u['role'] != 'admin':
                raise HTTPException(403, "仅物品发布者可标记")
        # v3.6.0：认领中（claiming）物品也可自标记完成（与认领闭环的 complete 等价）
        if item['status'] not in ('active', 'claiming'):
            raise HTTPException(400, "该物品已处理或不可操作")

        cursor.execute(
            "UPDATE items SET status = 'claimed' WHERE id = ?",
            (item_id,)
        )
        cursor.execute(
            "UPDATE notifications SET is_read = 1 WHERE user_id = ? AND link = ? AND (title LIKE '%认领%' OR title LIKE '%归还%')",
            (user_id, f"/items/{item_id}")
        )

        # v3.6.0 联动：若存在已通过的认领申请，一并置为「已完成」（不自增计数器，避免重复计数）
        cursor.execute(
            """UPDATE claims SET status = 3, completed_at = CURRENT_TIMESTAMP,
               updated_at = CURRENT_TIMESTAMP WHERE item_id = ? AND status = 1""",
            (item_id,)
        )
        linked_claimer_id = None
        if cursor.rowcount > 0:
            cursor.execute(
                "SELECT claimer_id FROM claims WHERE item_id = ? AND status = 3 ORDER BY id DESC LIMIT 1",
                (item_id,)
            )
            linked = cursor.fetchone()
            linked_claimer_id = linked['claimer_id'] if linked else None

        action_label = '已找回' if item['type'] == 'lost' else '已归还'

    # 事务已提交，计数器 +1
    from ..database import increment_counter
    increment_counter('total_claimed', 1)

    # 通知关联申请人（若有）
    if linked_claimer_id:
        from ..database import add_notification
        add_notification(
            linked_claimer_id,
            f"[{action_label}] 交接完成",
            f"物品 '{item['title']}' 已完成交接，感谢您的配合！",
            f"/items/{item_id}"
        )

    logger.info(f"用户 {user_id} 将物品 {item_id} 标记为 {action_label}")
    return {"success": True, "message": f"物品已标记为{action_label}", "new_status": "claimed"}


@router.put("/{item_id:int}")
async def update_item(
    item_id: int,
    request: Request,
    current_user: dict = Depends(get_current_user)
):
    """编辑物品（本人或管理员；v3.6.0 多图：keep=保留文件新顺序 + images=新增图）"""
    user_id = current_user['user_id']

    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM items WHERE id = ?', (item_id,))
        item = cursor.fetchone()
        if not item:
            raise HTTPException(404, "物品不存在")

        cursor.execute('SELECT role FROM users WHERE id = ?', (user_id,))
        user = cursor.fetchone()
        if item['user_id'] != user_id and user['role'] != 'admin':
            raise HTTPException(403, "无权修改此物品")
        # v3.7.0：物品一旦审核通过，**任何人（含管理员）都不可再修改**。
        # WHY：审核结论必须与线上内容一致。若管理员可事后改标题/图片/描述，
        # 「已审核」就退化成一次性动作，且改动不留审核痕迹 —— 这是数据风险。
        # 管理员需要处置违规内容时，走管理后台的**状态接口**（下架/关闭）
        # 或**删除接口**，两者都留痕且不改变内容本身。
        if item['review_status'] == 'approved':
            raise HTTPException(403, "该物品已审核通过，无法修改；如需更正请联系管理员下架后重新发布")

    form = await request.form()
    title = form.get('title')
    description = form.get('description', '')
    category = form.get('category', '其他')
    contact = form.get('contact', '')
    location = form.get('location', '')
    if not title:
        raise HTTPException(400, "标题不能为空")

    # 添加输入验证
    valid, msg = validate_item_title(title)
    if not valid:
        raise HTTPException(400, msg)
    valid, msg = validate_contact(contact)
    if not valid:
        raise HTTPException(400, msg)

    # ---- v3.6.0 多图处理 ----
    # stored：库中已有图（有序）；keep：前端提交的保留子集（新顺序）；
    # 新文件：images 多图字段（兼容旧单图 image 字段，旧语义=整组替换）。
    stored = _parse_stored_images(item)
    keep_raw = form.get('keep')
    kept: Optional[List[str]] = None
    if keep_raw:
        try:
            kept = json.loads(keep_raw)
            if not isinstance(kept, list):
                raise ValueError
        except (json.JSONDecodeError, ValueError, TypeError):
            raise HTTPException(400, "keep 参数格式不正确")
        # 只能保留库中已存在的文件
        if not set(kept).issubset(set(stored)):
            raise HTTPException(400, "keep 包含不属于该物品的图片")

    new_files: List[UploadFile] = []
    multi_files = form.getlist('images') if hasattr(form, 'getlist') else None
    if multi_files:
        new_files = [f for f in multi_files if f and f.filename]
    if not new_files and 'image' in form:
        f = form['image']
        if f and f.filename:
            new_files = [f]

    if kept is not None:
        final_names = list(kept)
    elif new_files:
        final_names = []  # 旧单图语义：有图上传但未传 keep → 整组替换
    else:
        final_names = list(stored)  # 未动图片
    if len(new_files) > MAX_IMAGES:
        raise HTTPException(400, f"最多上传 {MAX_IMAGES} 张图片")

    # 保存新文件（失败清理已存的新文件）
    saved_new: List[str] = []
    try:
        for f in new_files:
            saved_new.append(await _save_upload(f))
    except HTTPException:
        for p in saved_new:
            delete_file_if_exists(p)
        raise
    final_names = final_names + [os.path.basename(p) for p in saved_new]

    # 仅当用户主动调整了图片（传了 keep 或新图）时才要求至少一张；
    # 无图物品（旧数据）不带图片字段编辑时保持无图状态不变。
    if (kept is not None or new_files) and not final_names:
        raise HTTPException(400, "物品至少需要一张图片")
    if len(final_names) > MAX_IMAGES:
        for p in saved_new:
            delete_file_if_exists(p)
        raise HTTPException(400, f"图片总数不能超过 {MAX_IMAGES} 张")

    new_cover = final_names[0] if final_names else None
    old_cover = os.path.basename(item['image_path']) if item['image_path'] else None
    cover_changed = new_cover != old_cover

    image_vector = None
    if cover_changed:
        cover_path = os.path.join(settings.UPLOAD_FOLDER, new_cover)
        if not os.path.exists(cover_path):
            for p in saved_new:
                delete_file_if_exists(p)
            raise HTTPException(400, "封面图片文件不存在")
        try:
            image_vector = await run_in_threadpool(clip_service.get_image_feature, cover_path)
        except Exception as e:
            for p in saved_new:
                delete_file_if_exists(p)
            logger.error(f"新封面特征提取失败: {e}")
            raise HTTPException(500, "图片特征提取失败")

    text_vector = None
    title_vector = None
    full_text = f"{title} {description}".strip()
    if full_text:
        try:
            text_vector = await run_in_threadpool(clip_service.get_text_feature, full_text)
            # v3.7.0：标题改了就同步重算标题向量，否则 v2 会拿旧标题向量打分。
            # v3.7.2：与发布一致，编码关键词化后的标题。
            keyword = clean_title(title)
            if keyword:
                title_vector = await run_in_threadpool(clip_service.get_text_feature, keyword)
        except Exception as e:
            for p in saved_new:
                delete_file_if_exists(p)
            logger.error(f"文本特征提取失败: {e}")
            raise HTTPException(500, "文本特征提取失败")

    image_vector_json = vector_to_json(image_vector) if image_vector is not None else item['image_vector']
    review_status = item['review_status']
    status = item['status']
    reviewer_id = None
    review_time = None
    reject_reason = None
    if user['role'] != 'admin' and review_status != 'pending':
        review_status = 'pending'
        status = 'pending'

    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE items SET
                title = ?, description = ?, category = ?,
                contact = ?, location = ?, image_path = ?,
                images = ?, cover_image = ?,
                image_vector = ?, text_vector = ?, title_vector = ?,
                review_status = ?, status = ?,
                reviewer_id = ?, review_time = ?, reject_reason = ?
            WHERE id = ?
        ''', (title, description, category, contact, location,
              os.path.join(settings.UPLOAD_FOLDER, new_cover) if new_cover else None,
              json.dumps(final_names) if final_names else None, new_cover,
              image_vector_json,
              vector_to_json(text_vector), vector_to_json(title_vector),
              review_status, status,
              reviewer_id, review_time, reject_reason, item_id))

    # 删除已不再属于该物品的旧图文件（不在 final_names 中的 stored 文件）
    removed = [s for s in stored if s not in final_names]
    for r in removed:
        delete_file_if_exists(os.path.join(settings.UPLOAD_FOLDER, os.path.basename(r)))

    # 如果是从驳回状态重新提交，标记旧驳回通知为已读
    if item['review_status'] == 'rejected':
        from ..database import add_notification
        with get_db_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE notifications SET is_read=1 WHERE user_id=? AND link=? AND title LIKE '%驳回%'",
                (user_id, f"/items/{item_id}")
            )

    logger.info(f"用户 {user_id} 更新了物品 {item_id}（图片 {len(final_names)} 张，封面 {new_cover}）")
    return {"success": True, "id": item_id}


@router.delete("/{item_id:int}")
async def delete_item(
    item_id: int,
    current_user: dict = Depends(get_current_user)
):
    """删除物品（本人或管理员），使用 rowcount 检查防止并发"""
    user_id = current_user['user_id']

    # 先获取图片路径用于删除文件
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT user_id, image_path, images FROM items WHERE id = ?', (item_id,))
        item = cursor.fetchone()
        if not item:
            raise HTTPException(404, "物品不存在")

        # 检查权限
        cursor.execute('SELECT role FROM users WHERE id = ?', (user_id,))
        user = cursor.fetchone()
        if item['user_id'] != user_id and user['role'] != 'admin':
            raise HTTPException(403, "无权删除此物品")

        # 执行删除，检查影响行数
        cursor.execute('DELETE FROM items WHERE id = ?', (item_id,))
        if cursor.rowcount == 0:
            raise HTTPException(404, "物品已不存在")
        # 保存图片路径以备删除（v3.6.0：多图全部清理）
        image_paths = _parse_stored_images(item)

    # 事务已提交，删除图片文件
    for p in image_paths:
        delete_file_if_exists(os.path.join(settings.UPLOAD_FOLDER, os.path.basename(p)))
    logger.info(f"用户 {user_id} 删除了物品 {item_id}")
    return {"success": True}


@router.post("/match")
async def match_items(req: MatchRequest, current_user: dict = Depends(get_current_user)):
    """智能匹配（基于图片或文本描述，需登录；v3.6.0 支持多图综合评分）"""
    query_paths: List[str] = []
    if req.image_paths:
        query_paths = list(req.image_paths)
    elif req.image_path:
        query_paths = [req.image_path]

    if not query_paths and not req.text:
        raise HTTPException(400, "需要提供图片路径或文本描述")

    if req.target_type not in ('lost', 'found'):
        raise HTTPException(400, "target_type 必须为 'lost' 或 'found'")

    valid_paths: List[str] = []
    for p in query_paths:
        filename = os.path.basename(p)
        full = os.path.join(settings.UPLOAD_FOLDER, filename)
        if not is_safe_path(settings.UPLOAD_FOLDER, full):
            raise HTTPException(400, "图片路径不合法")
        if not os.path.exists(full):
            if req.text:
                logger.warning(f"临时图片不存在，跳过: {p}")
                continue
            raise HTTPException(404, "图片文件不存在")
        valid_paths.append(full)

    query_img_vec = None
    query_text_vec = None
    try:
        if valid_paths:
            vecs = []
            for p in valid_paths:
                vecs.append(await run_in_threadpool(clip_service.get_image_feature, p))
            # 多图综合评分：归一化 → 均值 → 再归一化（单图时退化为普通查询向量）
            query_img_vec = _aggregate_query_vectors(vecs) if len(vecs) > 1 else vecs[0]
        if req.text:
            query_text_vec = await run_in_threadpool(clip_service.get_text_feature, req.text)
    except Exception as e:
        logger.error(f"特征提取失败: {e}")
        raise HTTPException(500, "特征提取失败")

    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT id, title, description, image_vector, text_vector, title_vector,
                   image_path, category, location, created_at
            FROM items
            WHERE type = ? AND status = 'active' AND review_status = 'approved'
        ''', (req.target_type,))
        target_items = cursor.fetchall()

    threshold = req.threshold if req.threshold is not None else _match_threshold_default()

    # 匹配来源（按查询实际可用输入判定）：仅文 → text；仅图 → image；图文 → mixed。
    if query_img_vec is not None and query_text_vec is not None:
        match_source = "mixed"
    elif query_img_vec is not None:
        match_source = "image"
    else:
        match_source = "text"

    # R2 维度预检：在逐条打分前拦截「模型维度 ≠ 库中向量维度」，避免静默返回空集
    _assert_vector_dims_match(_query_dim(query_img_vec, query_text_vec), target_items)

    results = []
    skipped = 0
    for item in target_items:
        target_img_vec = json_to_vector(item['image_vector'])
        target_text_vec = json_to_vector(item['text_vector'])
        # 时间衰减（统一走 days_since_utc：修正 naive/aware 相减导致衰减静默失效的缺陷）
        days_old = days_since_utc(item['created_at'])
        try:
            detail = await run_in_threadpool(
                clip_service.compute_match_detail,
                query_img_vec, query_text_vec, target_img_vec, target_text_vec,
                cat1=req.category or '', cat2=item['category'] or '',
                loc1=req.location or '', loc2=item['location'] or '',
                days_old=days_old,
                # v3.7.0：标题独立向量 + 原始字符串（字面命中特征）。
                # 旧库 title_vector 为 NULL 时 v2 自动回退到全文向量，不抛错。
                title_vec2=json_to_vector(item['title_vector']),
                query_text=req.text or '',
                target_title=item['title'] or '',
                target_desc=item['description'] or '',
            )
        except Exception as e:
            skipped += 1
            logger.error(f"匹配物品 {item['id']} 时打分出错（已跳过）: {e}")
            continue
        # score          = **唯一判定分**（v2 下与 content_score 同值）
        # content_score  = 内容/判定分（与标定同尺度；v2 起二者合一）
        # ranking_score  = 排序分（v2 = score × 时间衰减，实现「新物品优先」）
        similarity = detail["score"]
        content_score = detail["content_score"]
        ranking_score = detail.get("ranking_score", similarity)
        logger.info(
            f"  匹配计算: 物品{item['id']} 判定分={content_score:.4f} 排序分={ranking_score:.4f} "
            f"等级={detail['level']}"
        )
        if content_score >= threshold:
            results.append({
                'id': item['id'],
                'title': item['title'],
                'description': item['description'],
                'category': item['category'],
                'location': item['location'],
                'image_path': item['image_path'],
                # 展示分 = **与判定分同源**（v2 起只有一个分数，杜绝「展示高分、判定低分」）
                'similarity': round(similarity, 6),
                # 判定分（阈值用它，与标定同尺度）
                'content_score': round(content_score, 6),
                # 排序分（v2 = 判定分 × 时间衰减，仅影响先后，不影响入选）
                'match_score': round(ranking_score, 6),
                # 证据链：等级 + 命中依据 + 各通道原始值
                'level': detail["level"],
                'basis': detail["basis"],
                'literal_hit': detail.get("literal_hit", 0.0),
                'channels': {
                    k: (round(v, 6) if isinstance(v, float) else v)
                    for k, v in detail["channels"].items()
                },
                # 加权融合的逐项贡献（v2 口径才有；legacy 为 None）。
                # 前端可忽略，但答辩/排错时能直接看到「分数是怎么加出来的」。
                'breakdown': detail.get("breakdown"),
                'match_source': match_source,
                'created_at': item['created_at'],
            })

    results.sort(key=lambda x: x['match_score'], reverse=True)

    if not results:
        # 区分「真的没找到」与「全挂了」：若所有目标都因异常被跳过，属系统性错误
        # （如维度不符/特征损坏），必须记 ERROR，避免运维把「模型不兼容」误当「无命中」。
        if target_items and skipped == len(target_items):
            logger.error(
                f"手动匹配全部失败：{skipped}/{len(target_items)} 条目标打分均抛异常，"
                "**并非「未找到」**！疑似模型维度不匹配（未重嵌入）或特征损坏，"
                "请检查并运行 scripts/reembed_all_vectors.py"
            )
        logger.info(
            f"手动匹配无结果: target_type={req.target_type} target_items_count={len(target_items)} "
            f"threshold={threshold:.6f} mode={settings.MATCH_SCORING_MODE} "
            f"has_image={query_img_vec is not None} has_text={query_text_vec is not None} "
            f"skipped={skipped}"
        )

    # v3.7.3：**不再删除**本次用到的临时图。用户经常要改条件（换类别 / 补文字）
    # 后立刻再匹配一次，每次重传都会打断操作；前端也据此保留预览。
    # 过期文件由 purge_stale_temp_files() 按 TEMP_IMAGE_TTL_HOURS 惰性清理。
    return {
        "matches": results[:20],
        "legend": resolve_legend(),
        # 让调用方（含前端/答辩 curl）直接确认服务端跑的是哪套口径，
        # 不必靠阈值反推 —— 见 main.py 启动横幅的同一条注释。
        "scoring_mode": settings.MATCH_SCORING_MODE,
    }


@router.post("/temp-upload")
async def temp_upload(
    image: UploadFile = File(...),
    current_user: dict = Depends(get_current_user)
):
    """临时上传图片（供匹配使用）。

    v3.7.3 起文件**不在匹配后删除**：用户常要改条件（换类别 / 补文字）后重匹配，
    每次重传会打断操作。改为保留，并按 ``TEMP_IMAGE_TTL_HOURS``（默认 24h）
    惰性清理 —— 每次上传顺带扫一次目录，无需定时任务。
    """
    if not image or not image.filename:
        raise HTTPException(400, "请选择图片")
    content = await image.read()
    if not allowed_file(image.filename, content):
        raise HTTPException(400, "文件类型不支持")
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(400, f"图片大小不能超过 {MAX_UPLOAD_SIZE//1024//1024}MB")

    purge_stale_temp_files()

    ext = os.path.splitext(image.filename)[1][1:].lower()
    temp_filename = f"temp_{uuid.uuid4().hex}.{ext}" if ext else f"temp_{uuid.uuid4().hex}"
    temp_path = os.path.join(settings.UPLOAD_FOLDER, temp_filename)
    try:
        with open(temp_path, "wb") as f:
            f.write(content)
    except Exception as e:
        logger.error(f"临时文件保存失败: {e}")
        raise HTTPException(500, "文件保存失败")

    return {"path": temp_filename, "success": True}
