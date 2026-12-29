"""`scripts/archive_session.py` 中间态白名单与默认直删 / `--archive` 归档行为（ADR-020 决策 2/4）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "archive_session.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("liveclip_test_archive_session", _SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ARCHIVE = _load()


def _make_session_tree(tmp_path: Path) -> tuple[Path, Path]:
    """构造最小 session 目录树：中间态 + `_packaged` 成片。"""
    raw_dir = tmp_path / "raw" / "s1"
    (raw_dir).mkdir(parents=True)
    (raw_dir / "s1.mp4").write_bytes(b"raw")
    work_dir = tmp_path / "work" / "s1"
    (work_dir / "segments").mkdir(parents=True)
    (work_dir / "segments" / "plan.json").write_text("{}", encoding="utf-8")
    (work_dir / "audio").mkdir(parents=True)
    (work_dir / "audio" / "a.wav").write_bytes(b"wav")
    (work_dir / "unmatched").mkdir(parents=True)
    (work_dir / "unmatched" / "u.mp4").write_bytes(b"u")
    (work_dir / "clips" / "_pending").mkdir(parents=True)
    (work_dir / "clips" / "_dense").mkdir(parents=True)
    packaged = tmp_path / "output" / "s1"
    packaged.mkdir(parents=True)
    (packaged / "s1@0.000.mp4").write_bytes(b"final")
    return tmp_path, packaged


def test_intermediate_whitelist_includes_audio_excludes_packaged(tmp_path: Path) -> None:
    paths = ARCHIVE._intermediate(tmp_path, "s1")
    names = [p.relative_to(tmp_path).as_posix() for p in paths]
    assert "work/s1/audio" in names
    assert "raw/s1" in names
    assert "output/s1" not in names
    assert not any(p.name in ("_packaged", "_cover") for p in paths)


def test_main_deletes_intermediate_by_default_and_keeps_packaged(tmp_path: Path) -> None:
    session_dir, packaged = _make_session_tree(tmp_path)

    rc = ARCHIVE.main(["--session", "s1", "--root", str(tmp_path)])

    assert rc == 0
    for rel in ("segments", "audio", "unmatched", "clips/_pending", "clips/_dense"):
        assert not (session_dir / "work" / "s1" / rel).exists()
    assert not (session_dir / "raw" / "s1").exists()
    assert not (session_dir / "archive").exists()
    # 交付物原地保留
    assert (packaged / "s1@0.000.mp4").exists()


def test_main_archives_intermediate_with_archive_flag_and_keeps_packaged(tmp_path: Path) -> None:
    session_dir, packaged = _make_session_tree(tmp_path)

    rc = ARCHIVE.main(["--session", "s1", "--root", str(tmp_path), "--archive"])

    assert rc == 0
    archive_dir = tmp_path / "archive" / "s1"
    assert (archive_dir / "raw" / "s1.mp4").exists()
    assert (archive_dir / "work" / "segments" / "plan.json").exists()
    assert (archive_dir / "work" / "audio" / "a.wav").exists()
    assert (archive_dir / "work" / "unmatched" / "u.mp4").exists()
    assert (archive_dir / "work" / "clips" / "_pending").is_dir()
    assert (archive_dir / "work" / "clips" / "_dense").is_dir()
    for rel in ("segments", "audio", "unmatched", "clips/_pending", "clips/_dense"):
        assert not (session_dir / "work" / "s1" / rel).exists()
    assert not (session_dir / "raw" / "s1").exists()
    # 交付物原地保留
    assert (packaged / "s1@0.000.mp4").exists()
    assert not (archive_dir / "clips" / "_packaged").exists()
