"""P0 上传幂等判重边界（ADR-015 决策 5：幂等键 = ``(source_sha256, account)``）。

补齐两块最容易被漏、错了代价最大的边界：

- **款号不是幂等键** —— 同 ``source_sha256`` 不同款号，判已上传（不判成两条）
- **「发过但已删」≠「发过」**（D-3）—— 平台侧删除回填后，可正常重传
- **``SUBMITTED_UNVERIFIED`` 必须参与拦截**（ADR-015 决策 6）—— 回读未确认 ≠ 没发过

纯内存数据构造，不碰外部依赖。
"""

from __future__ import annotations

from liveclip.upload import (
    UploadLedger,
    UploadRecord,
    UploadStatus,
    plan_upload_batch,
)

SHA = "d" * 64


def _rec(code: str, status: UploadStatus, video_id: str = "") -> UploadRecord:
    return UploadRecord(
        style_code=code,
        source_sha256=SHA,
        account="acct",
        status=status,
        platform_video_id=video_id,
    )


def test_same_sha_different_style_code_is_not_two_uploads() -> None:
    """款号不同但 sha 相同 → 判已上传，**不判成两条**（款号是元数据）。"""
    ledger = UploadLedger(records=(_rec("A001", UploadStatus.SUCCEEDED, "v1"),))

    # already_uploaded 只看 (sha, account)，不看款号
    assert ledger.already_uploaded(SHA, "acct") is True

    # 换一款号、同一 sha → 进 warned（已上传），不进 uploadable —— 不产生第二条上传
    plan = plan_upload_batch(ledger, [("A002", SHA)], "acct")
    assert plan.uploadable == ()
    assert len(plan.warned) == 1
    # 提醒展示的是账本里旧记录的款号（元数据），不是本次传入的 A002
    assert plan.warned[0].style_code == "A001"
    assert plan.warned[0].existing is not None
    assert plan.warned[0].existing.style_code == "A001"


def test_deleted_after_success_is_reuploadable() -> None:
    """「发过但已删」≠「发过」（D-3）—— 删除账本含该 sha → 可正常重传。"""
    ledger = UploadLedger(records=(_rec("A001", UploadStatus.SUCCEEDED, "v1"),))
    deleted = frozenset({SHA})

    assert ledger.already_uploaded(SHA, "acct", deleted_hashes=deleted) is False
    plan = plan_upload_batch(ledger, [("A001", SHA)], "acct", deleted_hashes=deleted)
    assert plan.uploadable == (("A001", SHA),)
    assert plan.warned == ()
    assert plan.blocked == ()


def test_failed_record_does_not_block() -> None:
    """FAILED 记录不阻塞后续上传。"""
    ledger = UploadLedger(records=(_rec("A001", UploadStatus.FAILED),))
    assert ledger.already_uploaded(SHA, "acct") is False
    plan = plan_upload_batch(ledger, [("A001", SHA)], "acct")
    assert plan.uploadable == (("A001", SHA),)


def test_pending_record_does_not_block() -> None:
    """PENDING 记录不阻塞（还没发出去）。"""
    ledger = UploadLedger(records=(_rec("A001", UploadStatus.PENDING),))
    assert ledger.already_uploaded(SHA, "acct") is False


def test_submitted_unverified_blocks_upload() -> None:
    """``SUBMITTED_UNVERIFIED``（回读未确认）**必须参与拦截**（ADR-015 决策 6）。

    ⚠️ 这是最危险的半发布状态：可能已点发布但回读失败，重跑会**重发已发出的视频**。
    它不属于「失败记录不阻塞」的范畴。
    """
    ledger = UploadLedger(records=(_rec("A001", UploadStatus.SUBMITTED_UNVERIFIED),))

    assert ledger.already_uploaded(SHA, "acct") is True

    warning = ledger.upload_warning(SHA, "acct")
    assert warning is not None
    assert "可能已发布" in warning.message
    assert warning.requires_confirmation is True
