"""发布结果写账本（`run_publish._record`）的定时字段透传（ADR-042 决策 9）。

⚠️ 定时发布时 `result.scheduled_at` 必须落进账本，否则 `reconcile_upload`
会把「预约中」误标成 succeeded。

`run_publish._record` 位于 `scripts/`（无 `__init__.py`），按本项目既有测试约定
用 importlib 按文件路径加载（见 `test_memguard.py` / `test_orchestration.py`）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from liveclip.publish import PublishResult
from liveclip.upload import UploadLedger

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_run_publish() -> Any:
    path = REPO_ROOT / "scripts" / "run_publish.py"
    spec = importlib.util.spec_from_file_location("liveclip_test_script_run_publish", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_MOD = _load_run_publish()
_record = _MOD._record


def test_record_preserves_scheduled_at(tmp_path: Path) -> None:
    """定时发布结果写账本 → 读回 scheduled_at 不被丢。"""
    path = tmp_path / "uploads.json"
    result = PublishResult(
        style_code="A001",
        status="succeeded",
        scheduled_at="2026-12-17T19:30:00+08:00",
    )
    _record(UploadLedger(), path, result, "acct")

    loaded = UploadLedger.load(path)
    assert len(loaded.records) == 1
    assert loaded.records[0].scheduled_at == "2026-12-17T19:30:00+08:00"


def test_record_empty_scheduled_at_stays_empty(tmp_path: Path) -> None:
    """立即发布（scheduled_at 为空）→ 读回空串，不崩。"""
    path = tmp_path / "uploads.json"
    result = PublishResult(style_code="A002", status="succeeded")
    _record(UploadLedger(), path, result, "acct")

    loaded = UploadLedger.load(path)
    assert len(loaded.records) == 1
    assert loaded.records[0].scheduled_at == ""
