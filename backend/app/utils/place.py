# app/utils/place.py
"""地点文本判定：两条自由填写的地点是否属于「同一地点」。

用途：自动匹配的**邮件推送约束**。校园里同类物品很多（水杯、耳机、房卡），
相似度高但发生在不同地点的两件物品，大概率不是同一件——给用户发邮件只会
造成打扰。因此在发信前先做一次地点一致性判断。

判定顺序（从强到弱）：
1. 归一化：去空白/标点、全角转半角、英文转小写
2. 任一方为空 → ``None``（**无法判断**，由调用方决定放行，避免漏推）
3. 完全相等 → 同地点
4. 楼号冲突（一号楼 vs 二号楼）→ 不同地点，**优先于包含判断**
5. 一方包含另一方 → 同地点（"图书馆" vs "图书馆三楼"）
6. 共有地标词 → 同地点（"4号实验楼" vs "实验楼4-501"）
7. 其余 → 不同地点

局限：这是**文本启发式**，不做地理编码。"图书馆三楼"与"图书馆二楼"会判为
同地点（同一栋楼），符合"邮件只提醒大致区域"的定位。
"""
import re
from typing import Optional

# 地标词表：出现在地点文本中即可代表一个区域。
# 只收校园常见场所，不做上下位推理（"实验楼" 与 "机房" 不互通）。
_LANDMARKS = (
    "图书馆", "实验楼", "教学楼", "实训楼", "行政楼", "综合楼", "办公楼",
    "体育馆", "体育场", "操场", "田径场", "篮球场", "足球场", "球场",
    "食堂", "餐厅", "宿舍", "公寓", "礼堂", "报告厅", "会议厅",
    "大门", "南门", "北门", "东门", "西门", "广场", "停车场",
)

# 「一号楼 / 1号楼 / A栋 / 3号馆」这类带编号的建筑
_BUILDING_NO = re.compile(r"([0-9a-z一二三四五六七八九十]{1,3})(?:号|栋|幢)(?:楼|馆|舍)?")

# 方位词：两侧都出现且不同 → 视为不同区域（南区食堂 vs 北区食堂）
_DIRECTIONS = ("东", "南", "西", "北")


def _normalize(text: Optional[str]) -> str:
    """去掉空白与标点、全角转半角、英文小写。"""
    if not text:
        return ""
    s = str(text).strip()
    # 全角 ASCII（！-～）转半角
    s = "".join(
        chr(ord(ch) - 0xFEE0) if 0xFF01 <= ord(ch) <= 0xFF5E else ch
        for ch in s
    )
    # 只保留中文、字母、数字
    return re.sub(r"[^\u4e00-\u9fffa-z0-9]", "", s.lower())


def _building_no(text: str) -> Optional[str]:
    m = _BUILDING_NO.search(text)
    return m.group(1) if m else None


def same_place(a: Optional[str], b: Optional[str]) -> Optional[bool]:
    """判断两处地点是否同一地点。

    Returns:
        ``True`` 同地点 / ``False`` 不同地点 / ``None`` 无法判断（任一为空）
    """
    na, nb = _normalize(a), _normalize(b)
    if not na or not nb:
        return None
    if na == nb:
        return True

    # 楼号冲突优先：「一号楼」与「二号楼」虽然共享「号楼」二字，但不是同一地点
    no_a, no_b = _building_no(na), _building_no(nb)
    if no_a and no_b and no_a != no_b:
        return False

    # 方位冲突：「南区食堂」与「北区食堂」
    dir_a = next((d for d in _DIRECTIONS if d in na), None)
    dir_b = next((d for d in _DIRECTIONS if d in nb), None)
    if dir_a and dir_b and dir_a != dir_b:
        return False

    if na in nb or nb in na:
        return True

    if any(word in na and word in nb for word in _LANDMARKS):
        return True

    return False
