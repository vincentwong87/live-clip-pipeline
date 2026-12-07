"""上传幂等账本测试。

对应 spec §3.4「写操作零自动重试」、§3.5 幂等键、§3.6 部分成功。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from liveclip.upload import (
    UploadBlocked,
    UploadLedger,
    UploadRecord,
    UploadStatus,
    plan_upload_batch,
)


def _record(code: str, digest: str, status: UploadStatus, video_id: str = "") -> UploadRecord:
    return UploadRecord(
        style_code=code,
        clip_sha256=digest,
        account="acct",
        status=status,
        platform_video_id=video_id,
    )


def test_already_uploaded_blocks() -> None:
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED, "v1"),))
    assert ledger.already_uploaded("A001", "d" * 64, "acct")
    with pytest.raises(UploadBlocked, match="已上传过"):
        ledger.assert_not_uploaded("A001", "d" * 64, "acct")


def test_different_account_is_not_blocked() -> None:
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED),))
    assert not ledger.already_uploaded("A001", "d" * 64, "other_acct")


def test_failed_record_does_not_block() -> None:
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.FAILED),))
    assert not ledger.already_uploaded("A001", "d" * 64, "acct")


def test_plan_upload_batch_filters_succeeded() -> None:
    ledger = UploadLedger(records=(_record("A001", "d" * 64, UploadStatus.SUCCEEDED),))
    uploadable, blocked = plan_upload_batch(
        ledger, [("A001", "d" * 64), ("A002", "e" * 64)], "acct"
    )
    assert uploadable == [("A002", "e" * 64)]
    assert len(blocked) == 1


def test_plan_upload_batch_blocks_duplicate_in_batch() -> None:
    uploadable, blocked = plan_upload_batch(
        UploadLedger(), [("A001", "d" * 64), ("A001", "d" * 64)], "acct"
    )
    assert uploadable == [("A001", "d" * 64)]
    assert len(blocked) == 1
    assert "款号重复" in blocked[0].message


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
