# -*- coding: utf-8 -*-
"""临时匹配图：匹配后**保留** + 按 TTL 惰性清理（v3.7.3）。

旧行为是 ``/match`` 结束就删临时图，用户改条件（换类别 / 补文字 / 切目标池）
重匹配时必须重传。v3.7.3 改为保留到 TTL 到期。本文件锁住三条语义：

1. 匹配结束后文件仍在磁盘（「不用重传」的前提）；
2. 同一个 ``path`` 可以连续匹配多次；
3. 清理只针对 ``temp_`` 前缀且已过期的文件，**绝不碰正式物品图**。
"""
import io
import os
import time

from app.api.items import purge_stale_temp_files
from app.config import settings

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _png(name="t.png"):
    return (name, io.BytesIO(PNG_1X1), "image/png")


def _upload(client, headers) -> str:
    r = client.post("/api/items/temp-upload",
                    files={"image": _png()}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["path"]


def _abs(path: str) -> str:
    return os.path.join(settings.UPLOAD_FOLDER, path)


def test_match_keeps_temp_image(client, make_user, create_item, approve_item):
    """匹配结束后临时图仍在磁盘 —— 否则用户必须重传。"""
    user = make_user(username="tmp_keep_user")
    owner = make_user(username="tmp_keep_owner")
    item_id = create_item(owner["headers"], type="found", title="黑色钱包")
    approve_item(item_id)

    path = _upload(client, user["headers"])
    assert os.path.exists(_abs(path))

    resp = client.post(
        "/api/items/match",
        json={"image_path": path, "text": "黑色钱包",
              "target_type": "found", "threshold": 0.0},
        headers=user["headers"],
    )
    assert resp.status_code == 200, resp.text
    assert os.path.exists(_abs(path)), "匹配后临时图被删除，用户将被迫重传"


def test_same_temp_image_reusable_for_second_match(client, make_user, create_item, approve_item):
    """同一个 path 连续匹配两次都要成功 —— 这是「改条件重匹配」的实际路径。"""
    user = make_user(username="tmp_reuse_user")
    owner = make_user(username="tmp_reuse_owner")
    approve_item(create_item(owner["headers"], type="found", title="黑色钱包"))

    path = _upload(client, user["headers"])
    for target_type in ("found", "lost"):
        resp = client.post(
            "/api/items/match",
            json={"image_path": path, "text": "黑色钱包",
                  "target_type": target_type, "threshold": 0.0},
            headers=user["headers"],
        )
        assert resp.status_code == 200, f"{target_type}: {resp.text}"
    assert os.path.exists(_abs(path))


def test_purge_removes_only_expired_temp_files(monkeypatch):
    """过期 temp_ 删除；未过期 temp_ 与正式图（无 temp_ 前缀）都必须保留。"""
    expired = _abs("temp_expired.png")
    fresh = _abs("temp_fresh.png")
    official = _abs("official_cover.png")
    for p in (expired, fresh, official):
        with open(p, "wb") as f:
            f.write(PNG_1X1)

    past = time.time() - 48 * 3600
    os.utime(expired, (past, past))

    monkeypatch.setattr(settings, "TEMP_IMAGE_TTL_HOURS", 24)
    assert purge_stale_temp_files() == 1

    assert not os.path.exists(expired)
    assert os.path.exists(fresh)
    assert os.path.exists(official), "非 temp_ 前缀的正式图不能被误删"


def test_purge_disabled_when_ttl_zero(monkeypatch):
    """TTL=0 表示永不清理（留档场景），不能把文件删掉。"""
    old = _abs("temp_never.png")
    with open(old, "wb") as f:
        f.write(PNG_1X1)
    past = time.time() - 10_000 * 3600
    os.utime(old, (past, past))

    monkeypatch.setattr(settings, "TEMP_IMAGE_TTL_HOURS", 0)
    assert purge_stale_temp_files() == 0
    assert os.path.exists(old)
