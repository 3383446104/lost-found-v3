# backend/scripts/probe_text_channel.py
"""文本通道诊断：量化各向异性，对比三种修正方案的排序效果。

为什么要这个脚本
----------------
2026-11-19 实测「房卡」查询：正解 #110「操场捡到一个宿舍房卡」的标题余弦只有
0.5621，而无关的 #85「眼镜」有 0.7725 —— **正解的语义分低于噪声**，全靠字面
命中加分才勉强排第一。这说明瓶颈在文本通道的**输入分布**，不在融合权重。

本脚本对比三条修正路径，用同一批向量、同一批查询给结论：

1. ``baseline``  ：现状，直接 cos(query, title_vector)
2. ``centered``  ：去中心化，cos(q−μ, t−μ)，μ = 库内文本向量均值
                   （CLIP 文本向量聚在窄锥内，减均值是标准去各向异性手法）
3. ``keyword``   ：标题关键词化后再编码，剥掉「操场/捡到/一个」这类场景噪声

用法（在 ``backend`` 目录）::

    venv\\Scripts\\python.exe scripts\\probe_text_channel.py
    venv\\Scripts\\python.exe scripts\\probe_text_channel.py --type lost
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from typing import Dict, List, Optional, Tuple

import numpy as np

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)
os.chdir(BACKEND_DIR)

from app.clip_service import clip_service  # noqa: E402
from app.database import DB_PATH, json_to_vector  # noqa: E402

#: 查询 → 期望命中的物品 id（found 池；由物品标题人工标注）
EXPECTED_FOUND: Dict[str, List[int]] = {
    "房卡": [110],
    "身份证": [112, 126],
    "眼镜": [85],
    "蓝牙耳机": [64, 97, 117],
    "充电宝": [99],
    "学生证": [111],
    "电脑包": [96],
    "中性笔": [80],
    "假条": [108],
    "U盘": [114],
}

#: 场景噪声：地点前缀 + 动作词 + 量词。只剥描述性成分，保留物品名词。
_RE_SCENE = re.compile(
    r"^(在)?(路边|操场|教室|图书馆|宿舍|实验室|食堂|门口|三教|二教|一教|"
    r"[A-Za-z]?\d{1,2}[-－]?\d{0,3}|[A-Za-z]\d)[^，。]{0,10}?(捡到|看到|发现|落下|丢)"
)
_RE_WHO = re.compile(r"^谁在[^，。]{0,12}?(落下|丢失|丢|发现|看到)了?")
_RE_ACT = re.compile(r"(捡到|看到|发现|落下|遗失|丢失|捡了)了?")
_RE_QUANT = re.compile(r"^(一个|一部|一张|一本|一只|一件|一条|一把|一支|一块|一副|一位)")


def clean_title(title: str) -> str:
    """剥掉场景噪声，留下物品核心表述；剥空了就退回原串。"""
    s = (title or "").strip()
    if not s:
        return s
    original = s
    s = _RE_WHO.sub("", s)
    s = _RE_SCENE.sub("", s)
    s = _RE_ACT.sub("", s)
    s = _RE_QUANT.sub("", s)
    s = s.strip(" ，,。的")
    # 只剩一两个字通常意味着剥过头了（如「谁在S3-205教室落下一部」），退回原串
    return s if len(s) >= 2 else original


def _norm(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n else v


def _cos(a: Optional[np.ndarray], b: Optional[np.ndarray]) -> Optional[float]:
    if a is None or b is None:
        return None
    return float(np.dot(_norm(a), _norm(b)))


def _load(db_path: str, target_type: str):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            """SELECT id, title, image_vector, text_vector, title_vector
               FROM items
               WHERE type=? AND status='active' AND review_status='approved'
               ORDER BY id""",
            (target_type,),
        ).fetchall()
    finally:
        conn.close()


def _anisotropy(vecs: List[np.ndarray]) -> Tuple[float, float]:
    """库内文本向量两两余弦的均值/中位数 —— 越高说明锥形越窄、判别力越差。"""
    vals: List[float] = []
    for i in range(len(vecs)):
        for j in range(i + 1, len(vecs)):
            vals.append(_cos(vecs[i], vecs[j]) or 0.0)
    if not vals:
        return 0.0, 0.0
    arr = np.asarray(vals)
    return float(arr.mean()), float(np.median(arr))


def _rank(rows, scores: Dict[int, float], expected: List[int], k: int = 5):
    order = sorted(scores.items(), key=lambda kv: -kv[1])[:k]
    pos = None
    for idx, (iid, _s) in enumerate(sorted(scores.items(), key=lambda kv: -kv[1])):
        if iid in expected:
            pos = idx + 1
            break
    titles = {r["id"]: (r["title"] or "") for r in rows}
    return order, pos, titles


def _mrr(pos: Optional[int]) -> float:
    return 1.0 / pos if pos else 0.0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="文本通道诊断")
    p.add_argument("--type", default="found", choices=["lost", "found"])
    p.add_argument("--db", default=None)
    p.add_argument("--top", type=int, default=5)
    args = p.parse_args(argv)

    rows = _load(args.db or DB_PATH, args.type)
    if not rows:
        print(f"[空] type={args.type}")
        return 0

    expected_map = EXPECTED_FOUND if args.type == "found" else {}

    # ---- 向量准备 ----
    title_vecs: Dict[int, np.ndarray] = {}
    full_vecs: Dict[int, np.ndarray] = {}
    for r in rows:
        tv = json_to_vector(r["title_vector"])
        fv = json_to_vector(r["text_vector"])
        if tv is not None:
            title_vecs[r["id"]] = np.asarray(tv, dtype=np.float32)
        if fv is not None:
            full_vecs[r["id"]] = np.asarray(fv, dtype=np.float32)

    pool = list(title_vecs.values())
    mu = np.mean(np.stack(pool), axis=0) if pool else None

    mean_c, med_c = _anisotropy(pool)
    print(f"库内标题向量各向异性：mean_cos={mean_c:.4f}  median={med_c:.4f}  "
          f"（越接近 0 越有判别力）")
    print(f"候选={len(rows)}  有标题向量={len(title_vecs)}  有全文向量={len(full_vecs)}")
    print("=" * 96)

    # ---- 关键词化后的标题向量（每个候选只编码一次）----
    kw_vecs: Dict[int, np.ndarray] = {}
    for r in rows:
        if r["id"] in title_vecs:
            kw_vecs[r["id"]] = np.asarray(
                clip_service.get_text_feature(clean_title(r["title"] or "")),
                dtype=np.float32,
            )

    agg = {"baseline": [], "centered": [], "keyword": [], "keyword+centered": []}

    for query, expected in expected_map.items():
        qv = np.asarray(clip_service.get_text_feature(query), dtype=np.float32)

        s_base = {i: _cos(qv, v) for i, v in title_vecs.items()}
        s_cent = ({i: _cos(qv - mu, v - mu) for i, v in title_vecs.items()}
                  if mu is not None else {})
        s_kw = {i: _cos(qv, v) for i, v in kw_vecs.items()}
        # keyword 空间的 μ 必须用它自己的均值：原始标题空间的 μ 混入长句噪声方向，
        # 套到清洗后的短短语上会放大偏差（实测 baseline 空间做中心化 MRR 反而从
        # 0.4728 掉到 0.4411）。
        kw_pool = list(kw_vecs.values())
        kw_mu = np.mean(np.stack(kw_pool), axis=0) if kw_pool else None
        s_kwc = ({i: _cos(qv - kw_mu, v - kw_mu) for i, v in kw_vecs.items()}
                 if kw_mu is not None else {})

        print(f"\n查询 {query!r}   期望={expected}")
        for name, scores in (("baseline", s_base), ("centered", s_cent),
                             ("keyword", s_kw), ("keyword+centered", s_kwc)):
            if not scores:
                continue
            order, pos, titles = _rank(rows, scores, expected, args.top)
            agg[name].append(_mrr(pos))
            head = "  ".join(f"#{i} {titles[i][:12]} {s:.4f}" for i, s in order)
            tag = f"pos={pos}" if pos else "MISS"
            print(f"  {name:<17} [{tag:<6}] {head}")

        # 关键词化后的标题，便于肉眼核对有没有剥过头
        best = expected[0] if expected else None
        if best and best in {r["id"]: r for r in rows}:
            raw = next((r["title"] for r in rows if r["id"] == best), "")
            print(f"  {'关键词化':<17} {raw!r} -> {clean_title(raw)!r}")

    print("\n" + "=" * 96)
    print("MRR（越高越好，1.0 = 正解恒排第一）：")
    for name, vals in agg.items():
        if vals:
            print(f"  {name:<17} {sum(vals) / len(vals):.4f}   样本={len(vals)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
