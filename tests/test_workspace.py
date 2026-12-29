"""`Workspace` 路径派生（ADR-003 决策 3 / ADR-020）。"""

from __future__ import annotations

from pathlib import Path

from liveclip.core.workspace import Workspace


def test_global_assets_and_archive_paths(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    assert ws.assets == tmp_path / "assets"
    assert ws.archive == tmp_path / "archive"


def test_existing_session_and_global_paths_regression(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    assert ws.raw == tmp_path / "raw" / "s1"
    assert ws.work_dir == tmp_path / "work" / "s1"
    assert ws.segments == tmp_path / "work" / "s1" / "segments"
    assert ws.recut == tmp_path / "work" / "s1" / "recut"
    assert ws.output == tmp_path / "output" / "s1"
    assert ws.ledger == tmp_path / "ledger"
