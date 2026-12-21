"""发布结果写账本（`run_publish._record`）的定时字段透传（ADR-042 决策 9）
+ 账本损坏拒发（`run_publish._load_ledger`，洞 1b）。

⚠️ 定时发布时 `result.scheduled_at` 必须落进账本，否则 `reconcile_upload`
会把「预约中」误标成 succeeded。

⚠️ 账本存在但读不出来 ⇒ `_load_ledger` 抛 `PublishError` 拒发（绝不静默返回空账本，
否则「已发过」的记录全丢、幂等失效、重复发布）；文件不存在 = 空账本（首次运行）。

`run_publish._record` / `_load_ledger` 位于 `scripts/`（无 `__init__.py`），按本项目
既有测试约定用 importlib 按文件路径加载（见 `test_memguard.py` / `test_orchestration.py`）。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from liveclip.publish import PublishError, PublishResult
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
_load_ledger = _MOD._load_ledger


def _valid_record() -> dict[str, Any]:
    return {
        "style_code": "A001",
        "source_sha256": "d" * 64,
        "account": "acct",
        "status": "succeeded",
        "platform_video_id": "v1",
    }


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


# ── _load_ledger：损坏拒发（洞 1b）──────────────────────────────────────────


def test_load_ledger_missing_returns_empty(tmp_path: Path) -> None:
    ledger = _load_ledger(tmp_path / "missing.json")
    assert len(ledger.records) == 0


def test_load_ledger_corrupt_json_raises(tmp_path: Path) -> None:
    path = tmp_path / "upload.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(PublishError):
        _load_ledger(path)


def test_load_ledger_root_not_object_raises(tmp_path: Path) -> None:
    path = tmp_path / "upload.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(PublishError):
        _load_ledger(path)


def test_load_ledger_record_missing_field_raises(tmp_path: Path) -> None:
    path = tmp_path / "upload.json"
    path.write_text(json.dumps({"records": [{"status": "succeeded"}]}), encoding="utf-8")
    with pytest.raises(PublishError):
        _load_ledger(path)


def test_load_ledger_unknown_status_raises(tmp_path: Path) -> None:
    path = tmp_path / "upload.json"
    record = {**_valid_record(), "status": "whaaat"}
    path.write_text(json.dumps({"records": [record]}), encoding="utf-8")
    with pytest.raises(PublishError):
        _load_ledger(path)


def test_load_ledger_valid_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "upload.json"
    path.write_text(json.dumps({"records": [_valid_record()]}), encoding="utf-8")
    ledger = _load_ledger(path)
    assert len(ledger.records) == 1
    record = ledger.records[0]
    assert record.style_code == "A001"
    assert record.source_sha256 == "d" * 64
    assert record.account == "acct"
    assert record.status.value == "succeeded"
    assert record.platform_video_id == "v1"
