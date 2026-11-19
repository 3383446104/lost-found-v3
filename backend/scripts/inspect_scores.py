# backend/scripts/inspect_scores.py
"""打印某个查询在真实库上的打分拆解（答辩演示 / 调参排错用）。

为什么需要
----------
线上日志只打印一个综合分，排错时无法回答「它为什么排第一」「哪个通道在拖后腿」。
本脚本用**与 ``/match`` 完全相同的代码路径**（``compute_match_detail``）逐条打分，
把每个通道的原始余弦、字面命中、判定分、排序分全部打出来。

用法（在 ``backend`` 目录或任意目录均可）::

    venv\\Scripts\\python.exe scripts\\inspect_scores.py --text 房卡 --type lost
    venv\\Scripts\\python.exe scripts\\inspect_scores.py --text 笔记本 --type found --top 10
    venv\\Scripts\\python.exe scripts\\inspect_scores.py --text 房卡 --mode legacy   # 对照旧口径
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from typing import Any, List, Optional

import numpy as np

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)
os.chdir(BACKEND_DIR)

from app.config import settings, match_threshold  # noqa: E402
from app.database import json_to_vector  # noqa: E402
from app.clip_service import clip_service  # noqa: E402
from app.utils.time_utils import days_since_utc  # noqa: E402


def _rows(db_path: str, target_type: str) -> List[sqlite3.Row]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            """SELECT id, type, title, description, category, location, created_at,
                      image_vector, text_vector, title_vector
               FROM items
               WHERE type=? AND status='active' AND review_status='approved'
               ORDER BY id""",
            (target_type,),
        ).fetchall()
    finally:
        conn.close()


def _aggregate_query(vecs: List[np.ndarray]) -> np.ndarray:
    """多图查询向量：归一化 → 均值 → 再归一化（与 api/items.py 的聚合口径一致）。"""
    if len(vecs) == 1:
        return vecs[0]
    arr = np.stack([np.asarray(v, dtype=np.float32) for v in vecs])
    mean = arr.mean(axis=0)
    norm = float(np.linalg.norm(mean))
    return mean / norm if norm else mean


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="打印查询的打分拆解")
    p.add_argument("--text", default="", help="查询文本（与 --image 至少给一个）")
    p.add_argument("--image", action="append", default=[],
                   help="查询图片磁盘路径，可重复（≤3 张，多图取均值）")
    p.add_argument("--type", default="found", choices=["lost", "found"], help="目标类型")
    p.add_argument("--mode", default=None, choices=["v2", "legacy"], help="打分口径（默认取配置）")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--explain", type=int, default=3,
                   help="打印前 N 条候选的加权融合分解（0 = 不打印）")
    p.add_argument("--db", default=None)
    return _run(p.parse_args(argv), p)


def _run(args: Any, parser: argparse.ArgumentParser) -> int:
    from app.database import DB_PATH

    mode = str(args.mode or settings.MATCH_SCORING_MODE).lower()
    threshold = (match_threshold("manual") if mode == "v2"
                 else float(settings.MATCH_THRESHOLD_MANUAL))

    rows = _rows(args.db or DB_PATH, args.type)
    if not rows:
        print(f"[空] type={args.type} 没有可匹配物品")
        return 0

    text = (args.text or "").strip()
    if not text and not args.image:
        print("需要 --text 或 --image（至少给一个）")
        return 2
    if len(args.image) > 3:
        print("--image 最多 3 张（与 /match 的 image_paths 上限一致）")
        return 2

    q_text = clip_service.get_text_feature(text) if text else None
    q_img = None
    if args.image:
        missing = [p for p in args.image if not os.path.exists(p)]
        if missing:
            print(f"图片不存在: {missing}")
            return 2
        q_img = _aggregate_query([
            np.asarray(clip_service.get_image_feature(p), dtype=np.float32)
            for p in args.image
        ])

    desc = f"text={text!r}" if text else ""
    if args.image:
        desc = (desc + " " if desc else "") + f"image×{len(args.image)}"
    print(f"口径={mode}  查询={desc}  目标类型={args.type}  "
          f"候选={len(rows)}  门槛={threshold:.4f}")
    print("-" * 108)
    header = (f"{'id':>4} {'title':<14} {'score':>9} {'t_title':>8} {'t_full':>8} "
              f"{'t_img':>8} {'t2i':>8} {'lit':>5} {'rank':>8} {'ok':>3}")
    print(header)
    print("-" * 108)

    out = []
    for r in rows:
        d = clip_service.compute_match_detail(
            q_img, q_text,
            json_to_vector(r["image_vector"]), json_to_vector(r["text_vector"]),
            cat1="", cat2=r["category"] or "",
            loc1="", loc2=r["location"] or "",
            days_old=days_since_utc(r["created_at"]),
            title_vec2=json_to_vector(r["title_vector"]),
            query_text=text,
            target_title=r["title"] or "",
            target_desc=r["description"] or "",
            scoring_mode=mode,
        )
        ch = d["channels"]

        def fmt(v, w=7):
            return f"{v:>{w}.4f}" if isinstance(v, float) else f"{'-':>{w}}"

        out.append((d["score"], d, r))
        print(f"{r['id']:>4} {(r['title'] or '')[:14]:<14} {fmt(d['content_score'], 9)} "
              f"{fmt(ch.get('sim_text_title'))} {fmt(ch.get('sim_text_text'))} "
              f"{fmt(ch.get('sim_img_img'))} {fmt(ch.get('sim_t2i'))} "
              f"{d.get('literal_hit', 0.0):>5.2f} {fmt(d.get('ranking_score'), 7)} "
              f"{'Y' if d['content_score'] >= threshold else '':>4}")

    out.sort(key=lambda x: -x[0])
    print("-" * 108)
    print("按判定分排序 Top{}：".format(args.top))
    for score, d, r in out[: args.top]:
        print(f"  {score:.4f}  #{r['id']} {(r['title'] or '')[:20]}  "
              f"[{d['level']}] {'+'.join(d['basis']) or '无依据'}")

    for _score, d, r in out[: max(0, args.explain)]:
        _print_breakdown(r, d)
    return 0


def _print_breakdown(row: sqlite3.Row, detail: dict) -> None:
    """打印一条候选的**加权融合分解**：Score == Σ(各项贡献)。

    这是答辩与排错的核心视图 —— 综合分只说明「差多少」，分解才说明「差在哪」。
    """
    bd = detail.get("breakdown")
    print()
    print(f"融合分解  #{row['id']} {(row['title'] or '')[:24]}  "
          f"判定分={detail['score']:.4f}")
    if not bd:
        print("  （当前口径不提供分解）")
        return
    # 「通道值」而非「原始值」：跨模态在这一步已经是仿射映射后的可比值，
    # 原始余弦见上方表格的 t2i 列。
    print(f"  {'项':<6} {'通道值':>10} {'权重':>6} {'贡献':>10} {'占比':>8}")
    for it in bd["items"]:
        w = f"{it['weight']:.2f}" if it["weight"] else "-"
        print(f"  {it['label']:<6} {it['raw']:>10.4f} {w:>6} "
              f"{it['value']:>+10.4f} {it['share'] * 100:>7.1f}%")
    tail = "  ← 已裁剪到 [0,1]" if bd["clipped"] else ""
    print(f"  {'合计':<6} {'':>10} {'':>6} {bd['raw_sum']:>+10.4f} {'100.0%':>8}{tail}")


if __name__ == "__main__":
    raise SystemExit(main())
