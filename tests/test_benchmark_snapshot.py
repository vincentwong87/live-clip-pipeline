"""``liveclip.benchmark.snapshot`` + ``scripts/benchmark.py snapshot`` 子命令单测（ADR-055）。

快照自包含：把评测依赖的生产产物复制进 ``<version>/snapshot/<sid>/``。

覆盖：
- 7 个评测输入 json + copy.json 全量复制、内容一致、计数准确
- ``skip_video=True`` 不复制 mp4；``skip_video=False`` 复制 ``trimmed/**/*.mp4``（含 ``_negative/`` 反例）
- copy.json 探测顺序：``recut/match/`` → ``recut/`` → ``sessions/segments/``
- 源文件缺失 graceful 跳过（计入 ``missing``、不报错）；空 recut / 目录不存在不崩溃
- 重复执行幂等
- CLI 接线：``snapshot`` 子命令注册 / ``--help`` / ``--skip-video`` 参数 / 跑通临时 data 根 /
  未知版本返回 ``EXIT_FAILED``

全部只用 ``tmp_path``，不碰 ``data/benchmark/`` 真实数据。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from liveclip.benchmark.manifest import add_version
from liveclip.benchmark.snapshot import snapshot_session
from liveclip.core.errors import EXIT_FAILED, EXIT_OK

REPO_ROOT = Path(__file__).resolve().parents[1]
SID = "s1"

#: 评测依赖的 7 个 json（recut 下相对路径，快照内相对路径同）
_JSON_RELS: tuple[str, ...] = (
    "scoring/quality_score.json",
    "scoring/unmatched_words.json",
    "scoring/group_descriptions.json",
    "scoring/group_transcripts.json",
    "match/match_result.json",
    "trimmed/trim_report.json",
    "quality_checklist.json",
)


def _load_benchmark_cli() -> Any:
    path = REPO_ROOT / "scripts" / "benchmark.py"
    spec = importlib.util.spec_from_file_location("liveclip_test_script_benchmark", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CLI = _load_benchmark_cli()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_production(root: Path) -> tuple[Path, Path]:
    """构造生产产物树：``recut/<sid>/`` 的 7 json + copy.json + 2 个成片 mp4 + ``sessions/<sid>/``。"""
    recut = root / "recut" / SID
    session = root / "sessions" / SID
    for rel in _JSON_RELS:
        _write(recut / rel, json.dumps({"rel": rel}, ensure_ascii=False))
    _write(session / "segments" / "copy.json", json.dumps([{"src": "session"}], ensure_ascii=False))
    _write(recut / "trimmed" / "group01_精剪.mp4", "fake-mp4-bytes-group01")
    _write(recut / "trimmed" / "_negative" / "neg01.mp4", "fake-mp4-bytes-negative")
    return recut, session


# ── snapshot_session ─────────────────────────────────────────────────────


def test_snapshot_copies_all_input_json_and_copy_json(tmp_path: Path) -> None:
    root = tmp_path / "data"
    recut, session = _make_production(root)
    version_dir = root / "benchmark" / "v1"

    result = snapshot_session(
        version_dir, SID, recut_dir=recut, session_dir=session, skip_video=True
    )

    assert result == {"json": 8, "video": 0, "missing": 0}
    snap = version_dir / "snapshot" / SID
    for rel in _JSON_RELS:
        dst = snap / rel
        assert dst.is_file()
        assert dst.read_text(encoding="utf-8") == (recut / rel).read_text(encoding="utf-8")
    copy_dst = snap / "copy.json"
    assert copy_dst.is_file()
    assert copy_dst.read_text(encoding="utf-8") == (session / "segments" / "copy.json").read_text(
        encoding="utf-8"
    )


def test_snapshot_skip_video_true_skips_mp4(tmp_path: Path) -> None:
    root = tmp_path / "data"
    recut, session = _make_production(root)
    version_dir = root / "benchmark" / "v1"

    result = snapshot_session(
        version_dir, SID, recut_dir=recut, session_dir=session, skip_video=True
    )

    assert result["video"] == 0
    assert result["json"] == 8
    snap = version_dir / "snapshot" / SID
    assert list(snap.rglob("*.mp4")) == []


def test_snapshot_copies_trimmed_videos_including_negative(tmp_path: Path) -> None:
    root = tmp_path / "data"
    recut, session = _make_production(root)
    version_dir = root / "benchmark" / "v1"

    result = snapshot_session(
        version_dir, SID, recut_dir=recut, session_dir=session, skip_video=False
    )

    assert result == {"json": 8, "video": 2, "missing": 0}
    snap = version_dir / "snapshot" / SID
    pos = snap / "trimmed" / "group01_精剪.mp4"
    neg = snap / "trimmed" / "_negative" / "neg01.mp4"
    assert pos.read_bytes() == (recut / "trimmed" / "group01_精剪.mp4").read_bytes()
    assert neg.read_bytes() == (recut / "trimmed" / "_negative" / "neg01.mp4").read_bytes()


def test_snapshot_copy_json_probe_order(tmp_path: Path) -> None:
    """copy.json 依次探测 ``match/`` → ``recut/`` → ``sessions/segments/``。"""
    root = tmp_path / "data"
    recut, session = _make_production(root)
    _write(recut / "copy.json", json.dumps([{"src": "recut"}]))
    _write(recut / "match" / "copy.json", json.dumps([{"src": "match"}]))
    version_dir = root / "benchmark" / "v1"
    snap_copy = version_dir / "snapshot" / SID / "copy.json"

    snapshot_session(version_dir, SID, recut_dir=recut, session_dir=session, skip_video=True)
    assert json.loads(snap_copy.read_text(encoding="utf-8"))[0]["src"] == "match"

    (recut / "match" / "copy.json").unlink()
    snapshot_session(version_dir, SID, recut_dir=recut, session_dir=session, skip_video=True)
    assert json.loads(snap_copy.read_text(encoding="utf-8"))[0]["src"] == "recut"

    (recut / "copy.json").unlink()
    snapshot_session(version_dir, SID, recut_dir=recut, session_dir=session, skip_video=True)
    assert json.loads(snap_copy.read_text(encoding="utf-8"))[0]["src"] == "session"


def test_snapshot_missing_sources_skipped_and_counted(tmp_path: Path) -> None:
    """缺 copy.json 与多数 json → 不报错，其余照常复制，缺失数如实计入。"""
    root = tmp_path / "data"
    recut = root / "recut" / SID
    session = root / "sessions" / SID
    _write(recut / "scoring" / "quality_score.json", '{"scores": []}')
    version_dir = root / "benchmark" / "v1"

    result = snapshot_session(
        version_dir, SID, recut_dir=recut, session_dir=session, skip_video=True
    )

    assert result == {"json": 1, "video": 0, "missing": 6}
    snap = version_dir / "snapshot" / SID
    assert (snap / "scoring" / "quality_score.json").is_file()
    assert not (snap / "copy.json").exists()
    for rel in _JSON_RELS[1:]:
        assert not (snap / rel).exists()


def test_snapshot_empty_or_missing_recut_does_not_crash(tmp_path: Path) -> None:
    """recut / sessions 目录都不存在 → 不崩溃，产出空快照目录，missing 计满 7。"""
    root = tmp_path / "data"
    recut = root / "recut" / SID
    session = root / "sessions" / SID
    version_dir = root / "benchmark" / "v1"

    result = snapshot_session(
        version_dir, SID, recut_dir=recut, session_dir=session, skip_video=False
    )

    assert result == {"json": 0, "video": 0, "missing": 7}
    assert (version_dir / "snapshot" / SID).is_dir()


def test_snapshot_is_idempotent_on_rerun(tmp_path: Path) -> None:
    root = tmp_path / "data"
    recut, session = _make_production(root)
    version_dir = root / "benchmark" / "v1"

    first = snapshot_session(
        version_dir, SID, recut_dir=recut, session_dir=session, skip_video=False
    )
    second = snapshot_session(
        version_dir, SID, recut_dir=recut, session_dir=session, skip_video=False
    )

    assert first == second == {"json": 8, "video": 2, "missing": 0}


# ── scripts/benchmark.py snapshot 子命令接线 ─────────────────────────────


def test_cli_snapshot_help_lists_options(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        CLI.main(["snapshot", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "--skip-video" in out
    assert "--version" in out


def test_cli_parser_registers_snapshot_args() -> None:
    parser = CLI.build_parser()
    args = parser.parse_args(["snapshot", "--root", "/tmp/x", "--version", "v1", "--skip-video"])
    assert args.command == "snapshot"
    assert str(args.root) == "/tmp/x"
    assert args.version == "v1"
    assert args.skip_video is True

    default = parser.parse_args(["snapshot", "--version", "v2"])
    assert default.root == Path("data")
    assert default.skip_video is False


def test_cli_snapshot_subcommand_runs_against_tmp_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "data"
    _make_production(root)
    assert add_version(root, [SID], "snapshot smoke") == "v1"

    code = CLI.main(["snapshot", "--root", str(root), "--version", "v1", "--skip-video"])

    assert code == EXIT_OK
    out = capsys.readouterr().out
    assert "已快照 s1" in out
    assert "json 8 个 / 视频 0 个 / 源缺失 0 个" in out
    snap = root / "benchmark" / "v1" / "snapshot" / SID
    for rel in _JSON_RELS:
        assert (snap / rel).is_file()
    assert list(snap.rglob("*.mp4")) == []


def test_cli_snapshot_unknown_version_returns_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "data"

    code = CLI.main(["snapshot", "--root", str(root), "--version", "v9"])

    assert code == EXIT_FAILED
    assert "manifest 里没有版本 v9" in capsys.readouterr().err
