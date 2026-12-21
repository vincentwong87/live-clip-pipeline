"""上传幂等账本测试。

对应 spec §3.4「写操作零自动重试」、§3.5 幂等键、§3.6 部分成功。

⚠️ **D-2（2026-12-09）**：「已上传过」从**硬拒绝**改为**强提醒 + 用户选择**
（spec §3.5「已上传过 → 强提醒 + 用户选择，不硬拒绝」，P-7 已关闭）。
断言已同步到新口径 —— **默认行为仍是不上传**，只是从「抛异常」
变成「停下等人决策」。**没有放宽**：强提醒必须存在、必须要求确认。
"""

from __future__ import annotations

import json
from pathlib import Path

from liveclip.upload import (
    UploadLedger,
    UploadRecord,
    UploadStatus,
    plan_upload_batch,
)


def _record(code: str, digest: str, status: UploadStatus, video_id: str = "") -> UploadRecord:
    return UploadRecord(
        style_code=code,
        source_sha256=digest,
        account="acct",
        status=status,
        platform_video_id=video_id,
    )


def test_already_uploaded_is_detected() -> None:
    """已上传过 → 判定为 True（幂等检查本身仍成立）。"""
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED, "v1"),))
    assert ledger.already_uploaded("d" * 64, "acct")


def test_upload_warning_replaces_hard_rejection() -> None:
    """⚠️ **D-2**：已上传过 → 返回**可判定结果 + 提醒文案**，不再抛异常。

    默认行为仍是不上传 —— 提醒带 ``requires_confirmation=True``。
    """
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED, "v1"),))
    warning = ledger.upload_warning("d" * 64, "acct")
    assert warning is not None
    assert warning.style_code == "A001"
    assert "已上传过" in warning.message
    assert warning.requires_confirmation is True
    assert warning.existing is not None
    assert warning.existing.platform_video_id == "v1"


def test_upload_warning_is_none_when_not_uploaded() -> None:
    """没上传过 → 无提醒，可正常上传。"""
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED),))
    assert ledger.upload_warning("e" * 64, "acct") is None


def test_already_uploaded_is_false_after_platform_deletion() -> None:
    """⚠️ **D-3**：「发过但已删」**不算已上传过** —— 用户在后台删了就是想重发。"""
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED, "v1"),))
    deleted = frozenset({"d" * 64})
    assert not ledger.already_uploaded("d" * 64, "acct", deleted_hashes=deleted)
    assert ledger.upload_warning("d" * 64, "acct", deleted_hashes=deleted) is None


def test_different_account_is_not_blocked() -> None:
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED),))
    assert not ledger.already_uploaded("d" * 64, "other_acct")


def test_failed_record_does_not_block() -> None:
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.FAILED),))
    assert not ledger.already_uploaded("d" * 64, "acct")


def test_plan_upload_batch_warns_instead_of_blocking() -> None:
    """⚠️ **D-2**：已上传过的条目进 ``warned``，**不进 ``blocked``**。"""
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED),))
    plan = plan_upload_batch(ledger, [("A001", "d" * 64), ("A002", "e" * 64)], "acct")
    assert plan.uploadable == (("A002", "e" * 64),)
    assert len(plan.warned) == 1
    assert plan.warned[0].style_code == "A001"
    assert plan.blocked == ()
    assert plan.needs_decision is True


def test_plan_upload_batch_allow_reupload_switch() -> None:
    """**用户明确选择重发**的显式开关 —— True 才跳过强提醒。"""
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED),))
    plan = plan_upload_batch(ledger, [("A001", "d" * 64)], "acct", allow_reupload=True)
    assert plan.uploadable == (("A001", "d" * 64),)
    assert plan.warned == ()


def test_plan_upload_batch_deleted_is_uploadable() -> None:
    """⚠️ **D-3**：「发过但已删」的条目**可正常上传**（不提醒、不阻断）。"""
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED),))
    plan = plan_upload_batch(
        ledger, [("A001", "d" * 64)], "acct", deleted_hashes=frozenset({"d" * 64})
    )
    assert plan.uploadable == (("A001", "d" * 64),)
    assert plan.warned == ()
    assert plan.blocked == ()


def test_plan_upload_batch_blocks_duplicate_in_batch() -> None:
    plan = plan_upload_batch(UploadLedger(), [("A001", "d" * 64), ("A001", "d" * 64)], "acct")
    assert plan.uploadable == (("A001", "d" * 64),)
    assert len(plan.blocked) == 1
    assert "原片重复" in plan.blocked[0].message


def test_with_record_replaces_same_key() -> None:
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.FAILED),))
    updated = ledger.with_record(_record("A001", "d" * 64, UploadStatus.SUCCEEDED, "v9"))
    assert len(updated.records) == 1
    assert updated.records[0].status is UploadStatus.SUCCEEDED


def test_ledger_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "uploads.json"
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED, "v1"),))
    ledger.save(path)

    again = UploadLedger.load(path)
    assert len(again.records) == 1
    assert again.succeeded()[0].platform_video_id == "v1"


def test_partial_success_is_visible() -> None:
    """部分成功时必须能准确回答「哪几条已发出」。"""
    ledger = UploadLedger(
        records=(
            _record("A001", "d" * 64, UploadStatus.SUCCEEDED, "v1"),
            _record("A002", "e" * 64, UploadStatus.FAILED),
        )
    )
    assert len(ledger.succeeded()) == 1
    assert len(ledger.failed()) == 1
    assert ledger.succeeded()[0].style_code == "A001"


def test_scheduled_at_in_to_dict() -> None:
    """ADR-042 决策 9：to_dict 必须输出 scheduled_at 键（有值透出、无值空串）。"""
    with_value = UploadRecord(
        style_code="A001",
        source_sha256="d" * 64,
        account="acct",
        status=UploadStatus.PENDING,
        scheduled_at="2026-12-17T19:30:00+08:00",
    )
    assert with_value.to_dict()["scheduled_at"] == "2026-12-17T19:30:00+08:00"

    without = _record("A001", "d" * 64, UploadStatus.PENDING)
    payload = without.to_dict()
    assert "scheduled_at" in payload
    assert payload["scheduled_at"] == ""


def test_from_dict_old_ledger_without_scheduled_at_is_empty() -> None:
    """老账本没有 scheduled_at 键 → 读成空串，不抛异常。"""
    old_payload = {
        "style_code": "A001",
        "source_sha256": "d" * 64,
        "account": "acct",
        "status": "pending",
    }
    record = UploadRecord.from_dict(old_payload)
    assert record.scheduled_at == ""


def test_from_dict_new_ledger_reads_scheduled_at() -> None:
    """新账本带 scheduled_at → 正确读回原值。"""
    payload = {
        "style_code": "A001",
        "source_sha256": "d" * 64,
        "account": "acct",
        "status": "pending",
        "scheduled_at": "2026-12-17T19:30:00+08:00",
    }
    record = UploadRecord.from_dict(payload)
    assert record.scheduled_at == "2026-12-17T19:30:00+08:00"


# ── 原子写（洞 1a）──────────────────────────────────────────────────────────


def test_ledger_save_is_atomic_no_tmp_leftover(tmp_path: Path) -> None:
    """``save`` 先写 ``.tmp`` 再 ``replace`` ⇒ 正常路径下无 ``.tmp`` 残留、JSON 可读。"""
    ledger = UploadLedger(
        records=(
            _record("A001", "d" * 64, UploadStatus.SUCCEEDED, "v1"),
            _record("A002", "e" * 64, UploadStatus.PENDING),
        )
    )
    path = tmp_path / "upload.json"
    ledger.save(path)

    assert (tmp_path / "upload.json.tmp").exists() is False
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert len(payload["records"]) == 2
    loaded = UploadLedger.load(path)
    assert len(loaded.records) == len(ledger.records) == 2
