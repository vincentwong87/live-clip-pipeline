"""环节 4 同名元数据（``<同名>.json``）测试。

对应 spec §3.3 环节 4「目录内每条成片都有同名元数据文件」、
§2.7 待审定案（成片留 ``_packaged/``，是否确认由账本标记）。

⚠️ **空值原则**（用户 2026-12-09 定）：字段**没有来源就留空，绝不编造**。
"""

from __future__ import annotations

import json
from pathlib import Path

from liveclip.core.meta import MediaMeta, media_meta_path, read_media_meta, write_media_meta


def test_meta_path_is_same_name(tmp_path: Path) -> None:
    """同名元数据：``a.mp4`` → ``a.json``。"""
    assert media_meta_path(Path("x/A001.mp4")) == Path("x/A001.json")
    assert media_meta_path(Path("x/A001.mov")) == Path("x/A001.json")


def test_write_and_read_roundtrip(tmp_path: Path) -> None:
    clip = tmp_path / "A001.mp4"
    clip.write_bytes(b"x")
    meta = MediaMeta(
        style_code="101-25C23",
        replay_id="20261207",
        title="四经绞罗",
        description="夏季新款",
        hashtags=("香云纱", "真丝"),
        duration_seconds=36.2,
        template_version="abc123def456",
        product_id="",
    )
    path = write_media_meta(clip, meta)

    assert path.name == "A001.json"
    loaded = read_media_meta(path)
    assert loaded is not None
    assert loaded.style_code == "101-25C23"
    assert loaded.replay_id == "20261207"
    assert loaded.hashtags == ("香云纱", "真丝")
    assert loaded.duration_seconds == 36.2


def test_empty_values_are_kept_not_invented(tmp_path: Path) -> None:
    """空值必须**原样保留** —— 不能被默认值悄悄填上。"""
    clip = tmp_path / "A002.mp4"
    clip.write_bytes(b"x")
    meta = MediaMeta(style_code="", replay_id="20261207")
    path = write_media_meta(clip, meta)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["style_code"] == ""
    assert payload["title"] == ""
    assert payload["hashtags"] == []
    assert payload["duration_seconds"] == 0.0
    assert payload["product_id"] == ""


def test_read_returns_none_on_bad_payload(tmp_path: Path) -> None:
    """解析失败返回 None（不是抛异常）—— 由调用方判硬失败。"""
    path = tmp_path / "A003.json"
    path.write_text("{not json", encoding="utf-8")
    assert read_media_meta(path) is None

    path2 = tmp_path / "A004.json"
    path2.write_text("[1,2,3]", encoding="utf-8")
    assert read_media_meta(path2) is None
