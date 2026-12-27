"""``liveclip.benchmark.manifest`` 单测 —— append-only / 版本递增 / 场次校验。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from liveclip.benchmark.manifest import (
    ManifestError,
    add_version,
    find_version_for_session,
    load_manifest,
    manifest_path,
)


def _make_sessions(root: Path, *ids: str) -> None:
    for sid in ids:
        (root / "sessions" / sid).mkdir(parents=True, exist_ok=True)
        (root / "recut" / sid).mkdir(parents=True, exist_ok=True)


def test_load_manifest_missing_returns_empty(tmp_path: Path) -> None:
    manifest = load_manifest(tmp_path)
    assert manifest.versions == ()
    assert manifest.latest() is None
    assert manifest.next_version() == "v1"


def test_add_version_creates_v1_with_gold_dirs(tmp_path: Path) -> None:
    _make_sessions(tmp_path, "s1", "s2")

    version = add_version(tmp_path, ["s1", "s2"], "2 场起步")

    assert version == "v1"
    manifest = load_manifest(tmp_path)
    assert [v.version for v in manifest.versions] == ["v1"]
    entry = manifest.get("v1")
    assert entry is not None
    assert entry.note == "2 场起步"
    assert [s.session_id for s in entry.sessions] == ["s1", "s2"]
    for s in entry.sessions:
        assert (tmp_path / "benchmark" / "v1" / "gold" / s.session_id).is_dir()
        assert s.gold.endswith(f"benchmark/v1/gold/{s.session_id}/")
        assert s.source.endswith(f"sessions/{s.session_id}")
        assert s.recut.endswith(f"recut/{s.session_id}")
    assert manifest_path(tmp_path).is_file()


def test_add_version_appends_and_keeps_old_version_immutable(tmp_path: Path) -> None:
    _make_sessions(tmp_path, "s1", "s2")

    assert add_version(tmp_path, ["s1"], "v1") == "v1"
    raw_before = json.loads(manifest_path(tmp_path).read_text(encoding="utf-8"))
    assert add_version(tmp_path, ["s2"], "v2 加一场") == "v2"
    raw_after = json.loads(manifest_path(tmp_path).read_text(encoding="utf-8"))

    assert raw_after["versions"][0] == raw_before["versions"][0]
    assert [v["version"] for v in raw_after["versions"]] == ["v1", "v2"]
    manifest = load_manifest(tmp_path)
    assert find_version_for_session(manifest, "s1") == "v1"
    assert find_version_for_session(manifest, "s2") == "v2"
    assert find_version_for_session(manifest, "nope") is None


def test_add_version_dedupes_session_ids(tmp_path: Path) -> None:
    _make_sessions(tmp_path, "s1")
    add_version(tmp_path, ["s1", " s1 ", "s1"], "")
    entry = load_manifest(tmp_path).get("v1")
    assert entry is not None
    assert [s.session_id for s in entry.sessions] == ["s1"]


def test_add_version_requires_at_least_one_session(tmp_path: Path) -> None:
    with pytest.raises(ManifestError):
        add_version(tmp_path, ["  "], "")


def test_add_version_missing_dirs_raises(tmp_path: Path) -> None:
    _make_sessions(tmp_path, "s1")
    with pytest.raises(ManifestError, match="素材目录不存在"):
        add_version(tmp_path, ["s_missing"], "")
    (tmp_path / "recut" / "s1").rmdir()
    with pytest.raises(ManifestError, match="选片目录不存在"):
        add_version(tmp_path, ["s1"], "")


def test_load_manifest_corrupt_raises(tmp_path: Path) -> None:
    path = manifest_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ManifestError):
        load_manifest(tmp_path)


def test_load_manifest_invalid_structure_raises(tmp_path: Path) -> None:
    path = manifest_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"versions": [{"version": "bad"}]}), encoding="utf-8")
    with pytest.raises(ManifestError):
        load_manifest(tmp_path)


def test_add_version_records_style_and_legacy_manifest_loads_none(tmp_path: Path) -> None:
    _make_sessions(tmp_path, "s1")
    assert add_version(tmp_path, ["s1"], "v1") == "v1"
    entry = load_manifest(tmp_path).get("v1")
    assert entry is not None
    assert entry.sessions[0].style == "dense"
    assert entry.to_dict()["sessions"][0]["style"] == "dense"

    assert add_version(tmp_path, ["s1"], "v2", style="original") == "v2"
    entry2 = load_manifest(tmp_path).get("v2")
    assert entry2 is not None
    assert entry2.sessions[0].style == "original"

    # 旧版 manifest（无 style 字段）⇒ 读为 None（兼容）
    path = manifest_path(tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    del payload["versions"][0]["sessions"][0]["style"]
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    legacy = load_manifest(tmp_path).get("v1")
    assert legacy is not None
    assert legacy.sessions[0].style is None
