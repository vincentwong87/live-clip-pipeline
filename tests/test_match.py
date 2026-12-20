"""match 步骤单测（``src/liveclip/steps/match.py``）—— 7 天发过款硬过滤 + 同款去重 + keep_top_n。

覆盖：
- ``_parse_ledger_ts``：``Z`` 后缀换算 ``+08:00`` / naive 按 ``+08:00`` 解释 / 空串与脏格式 → ``None``
- ``_load_recent_published_skus``：SUCCEEDED / SUBMITTED_UNVERIFIED / PENDING 预约窗口 /
  FAILED / 脏时间戳 / 账本缺失或损坏 / ``days <= 0`` 关闭过滤
- ``_filter_recent_published``：只淘汰 ``confirmed``；``out_of_library`` /
  ``needs_confirm`` / ``manual_pending`` 一律放行
- ``_build_dedup``：7 天过滤 + 同款去重留高分 + **``keep_top_n`` 截断覆盖
  confirmed ∪ out_of_library** + ``needs_confirm`` / ``manual_pending`` 不进候选
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from liveclip.core.config import MatchConfig
from liveclip.core.workspace import Workspace
from liveclip.steps import match
from liveclip.upload import UploadLedger, UploadRecord, UploadStatus

TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=TZ)


def _iso(when: datetime) -> str:
    return when.isoformat()


def _record(
    sku: str,
    status: UploadStatus,
    *,
    updated_at: str = "",
    scheduled_at: str = "",
    seq: int = 0,
) -> UploadRecord:
    return UploadRecord(
        style_code=sku,
        source_sha256=f"sha-{sku}-{status.value}-{seq}",
        account="acct-a",
        status=status,
        scheduled_at=scheduled_at,
        updated_at=updated_at,
    )


def _row(group_id: int, status: str, *, sku: str = "", score: float = 0.0) -> dict[str, Any]:
    return {
        "group_id": group_id,
        "assignment": {"status": status, "sku": sku},
        "final_score": score,
    }


def _save_ledger(ws: Workspace, records: tuple[UploadRecord, ...]) -> None:
    UploadLedger(records=records).save(ws.ledger / match.UPLOAD_LEDGER_NAME)


# ── _parse_ledger_ts ─────────────────────────────────────────────────────


def test_parse_ledger_ts_z_suffix_converts_to_business_tz() -> None:
    ts = match._parse_ledger_ts("2026-12-20T04:00:00Z")
    assert ts is not None
    assert ts == datetime(2026, 12, 20, 12, 0, 0, tzinfo=TZ)
    assert ts.utcoffset() == timedelta(hours=8)


def test_parse_ledger_ts_naive_interpreted_as_business_tz() -> None:
    ts = match._parse_ledger_ts("2026-12-20T09:30:00")
    assert ts is not None
    assert ts == datetime(2026, 12, 20, 9, 30, 0, tzinfo=TZ)
    assert ts.utcoffset() == timedelta(hours=8)


def test_parse_ledger_ts_empty_or_garbage_returns_none() -> None:
    assert match._parse_ledger_ts("") is None
    assert match._parse_ledger_ts("   ") is None
    assert match._parse_ledger_ts("garbage") is None
    assert match._parse_ledger_ts("2026-13-40T99:99:99") is None


# ── _load_recent_published_skus ──────────────────────────────────────────


def test_load_recent_published_skus_succeeded_inside_window_hits() -> None:
    ledger = UploadLedger(
        records=(
            _record(
                "A100", UploadStatus.SUCCEEDED, updated_at=_iso(NOW - timedelta(days=1)), seq=1
            ),
            _record("A200", UploadStatus.SUCCEEDED, updated_at=_iso(NOW), seq=2),
            _record(
                "A300",
                UploadStatus.SUCCEEDED,
                updated_at=_iso(NOW - timedelta(days=7)),
                seq=3,
            ),
        )
    )
    recent = match._load_recent_published_skus(ledger, NOW, 7)
    assert set(recent) == {"A100", "A200", "A300"}
    assert all("7 天内已发" in reason for reason in recent.values())
    assert "succeeded" in recent["A100"]


def test_load_recent_published_skus_older_or_future_succeeded_misses() -> None:
    ledger = UploadLedger(
        records=(
            _record(
                "OLD_EDGE",
                UploadStatus.SUCCEEDED,
                updated_at=_iso(NOW - timedelta(days=7, seconds=1)),
                seq=1,
            ),
            _record("OLD", UploadStatus.SUCCEEDED, updated_at=_iso(NOW - timedelta(days=8)), seq=2),
            _record(
                "FUTURE",
                UploadStatus.SUCCEEDED,
                updated_at=_iso(NOW + timedelta(seconds=1)),
                seq=3,
            ),
        )
    )
    assert match._load_recent_published_skus(ledger, NOW, 7) == {}


def test_load_recent_published_skus_submitted_unverified_recent_hits() -> None:
    ledger = UploadLedger(
        records=(
            _record(
                "U100",
                UploadStatus.SUBMITTED_UNVERIFIED,
                updated_at=_iso(NOW - timedelta(days=2)),
                seq=1,
            ),
        )
    )
    recent = match._load_recent_published_skus(ledger, NOW, 7)
    assert set(recent) == {"U100"}
    assert "7 天内已发" in recent["U100"]
    assert "submitted_unverified" in recent["U100"]


def test_load_recent_published_skus_pending_scheduled_inside_window_hits() -> None:
    ledger = UploadLedger(
        records=(
            _record("P1", UploadStatus.PENDING, scheduled_at=_iso(NOW), seq=1),
            _record("P2", UploadStatus.PENDING, scheduled_at=_iso(NOW + timedelta(days=3)), seq=2),
            _record("P3", UploadStatus.PENDING, scheduled_at=_iso(NOW + timedelta(days=7)), seq=3),
        )
    )
    recent = match._load_recent_published_skus(ledger, NOW, 7)
    assert set(recent) == {"P1", "P2", "P3"}
    assert "预约中" in recent["P2"]
    assert "scheduled_at=" in recent["P2"]


def test_load_recent_published_skus_pending_outside_window_misses() -> None:
    ledger = UploadLedger(
        records=(
            _record(
                "FUTURE",
                UploadStatus.PENDING,
                scheduled_at=_iso(NOW + timedelta(days=7, seconds=1)),
                seq=1,
            ),
            _record(
                "EXPIRED",
                UploadStatus.PENDING,
                scheduled_at=_iso(NOW - timedelta(seconds=1)),
                seq=2,
            ),
            _record("UNSET", UploadStatus.PENDING, scheduled_at="", seq=3),
        )
    )
    assert match._load_recent_published_skus(ledger, NOW, 7) == {}


def test_load_recent_published_skus_ignores_failed() -> None:
    ledger = UploadLedger(
        records=(
            _record(
                "F100",
                UploadStatus.FAILED,
                updated_at=_iso(NOW - timedelta(days=1)),
                scheduled_at=_iso(NOW + timedelta(days=1)),
                seq=1,
            ),
        )
    )
    assert match._load_recent_published_skus(ledger, NOW, 7) == {}


def test_load_recent_published_skus_skips_dirty_timestamps_without_failing_batch() -> None:
    ledger = UploadLedger(
        records=(
            _record("BAD1", UploadStatus.SUCCEEDED, updated_at="garbage", seq=1),
            _record("BAD2", UploadStatus.SUCCEEDED, updated_at="", seq=2),
            _record("BAD3", UploadStatus.PENDING, scheduled_at="not-a-time", seq=3),
            _record(
                "GOOD", UploadStatus.SUCCEEDED, updated_at=_iso(NOW - timedelta(days=1)), seq=4
            ),
        )
    )
    recent = match._load_recent_published_skus(ledger, NOW, 7)
    assert set(recent) == {"GOOD"}


def test_load_recent_published_skus_accepts_ledger_path(tmp_path: Path) -> None:
    path = tmp_path / "upload.json"
    ledger = UploadLedger(
        records=(
            _record(
                "A100", UploadStatus.SUCCEEDED, updated_at=_iso(NOW - timedelta(days=1)), seq=1
            ),
        )
    )
    ledger.save(path)
    recent = match._load_recent_published_skus(path, NOW, 7)
    assert set(recent) == {"A100"}


def test_load_recent_published_skus_missing_or_corrupt_ledger_returns_empty(
    tmp_path: Path,
) -> None:
    assert match._load_recent_published_skus(tmp_path / "missing.json", NOW, 7) == {}
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    assert match._load_recent_published_skus(corrupt, NOW, 7) == {}
    bad_shape = tmp_path / "bad_shape.json"
    bad_shape.write_text(json.dumps({"records": [{"style_code": "X"}]}), encoding="utf-8")
    assert match._load_recent_published_skus(bad_shape, NOW, 7) == {}


def test_load_recent_published_skus_non_positive_days_disables_filter() -> None:
    ledger = UploadLedger(
        records=(_record("A100", UploadStatus.SUCCEEDED, updated_at=_iso(NOW), seq=1),)
    )
    assert match._load_recent_published_skus(ledger, NOW, 0) == {}
    assert match._load_recent_published_skus(ledger, NOW, -1) == {}


# ── _filter_recent_published ─────────────────────────────────────────────


def test_filter_recent_published_only_drops_confirmed_matching_sku() -> None:
    recent = {"A100": "7 天内已发（succeeded，updated_at=2026-12-19T12:00:00+08:00）"}
    results: list[dict[str, Any]] = [
        _row(1, "confirmed", sku="A100", score=90.0),
        _row(2, "confirmed", sku="B200", score=80.0),
        _row(3, "out_of_library", sku="A100", score=70.0),
        _row(4, "needs_confirm", sku="A100", score=60.0),
        _row(5, "manual_pending", sku="A100", score=50.0),
        _row(6, "confirmed", sku="", score=40.0),
    ]
    dropped = match._filter_recent_published(results, recent)
    assert dropped == [{"group_id": 1, "sku": "A100", "reason": recent["A100"]}]


def test_filter_recent_published_empty_recent_returns_empty() -> None:
    results = [_row(1, "confirmed", sku="A100", score=90.0)]
    assert match._filter_recent_published(results, {}) == []


# ── _build_dedup ─────────────────────────────────────────────────────────


def test_build_dedup_drops_recent_published_confirmed(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    fresh = _iso(datetime.now(TZ))
    _save_ledger(ws, (_record("A100", UploadStatus.SUCCEEDED, updated_at=fresh, seq=1),))
    results = [
        _row(1, "confirmed", sku="A100", score=90.0),
        _row(2, "confirmed", sku="A200", score=80.0),
        _row(3, "out_of_library", sku="待确认", score=70.0),
    ]
    dedup = match._build_dedup(ws, MatchConfig(recent_publish_days=7, keep_top_n=7), results)
    assert dedup["kept"] == [2, 3]
    dropped = dedup["dropped"]
    assert [row["group_id"] for row in dropped] == [1]
    assert dropped[0]["sku"] == "A100"
    assert "7 天内已发" in dropped[0]["reason"]


def test_build_dedup_keeps_highest_score_per_sku(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    results = [
        _row(1, "confirmed", sku="A100", score=60.0),
        _row(2, "confirmed", sku="A100", score=90.0),
        _row(3, "confirmed", sku="A100", score=75.0),
        _row(4, "confirmed", sku="B200", score=50.0),
        _row(5, "out_of_library", sku="待确认", score=10.0),
    ]
    dedup = match._build_dedup(ws, MatchConfig(recent_publish_days=7, keep_top_n=7), results)
    assert dedup["kept"] == [2, 4, 5]
    dropped = dedup["dropped"]
    assert {row["group_id"]: row["kept_group_id"] for row in dropped} == {1: 2, 3: 2}
    for row in dropped:
        assert row["sku"] == "A100"
        assert "同款重复" in row["reason"]


def test_build_dedup_keep_top_n_covers_confirmed_and_out_of_library(tmp_path: Path) -> None:
    """核心修复：keep_top_n 截断候选 = confirmed 去重保留 ∪ out_of_library。"""
    ws = Workspace(root=tmp_path, session_id="s1")
    results = [
        _row(1, "confirmed", sku="A100", score=50.0),
        _row(2, "confirmed", sku="B200", score=90.0),
        _row(3, "out_of_library", sku="待确认", score=80.0),
        _row(4, "out_of_library", sku="待确认", score=70.0),
        _row(5, "confirmed", sku="C300", score=60.0),
        _row(6, "out_of_library", sku="待确认", score=40.0),
    ]
    dedup = match._build_dedup(ws, MatchConfig(recent_publish_days=7, keep_top_n=3), results)
    assert dedup["kept"] == [2, 3, 4]
    dropped = dedup["dropped"]
    assert {row["group_id"] for row in dropped} == {1, 5, 6}
    for row in dropped:
        assert row["reason"] == "超出出片上限（keep_top_n=3）"
    by_id = {row["group_id"]: row for row in dropped}
    # 库外组 g06 不在 dedup_by_sku 的 kept 里，但同样受 keep_top_n 上限约束
    assert by_id[6]["sku"] == "待确认"
    assert by_id[5]["sku"] == "C300"


def test_build_dedup_needs_confirm_and_manual_pending_are_not_candidates(
    tmp_path: Path,
) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    results = [
        _row(1, "confirmed", sku="A100", score=90.0),
        _row(2, "out_of_library", sku="待确认", score=80.0),
        _row(3, "needs_confirm", sku="A100", score=100.0),
        _row(4, "manual_pending", sku="A100", score=99.0),
    ]
    dedup = match._build_dedup(ws, MatchConfig(recent_publish_days=7, keep_top_n=1), results)
    assert dedup["kept"] == [1]
    assert {row["group_id"] for row in dedup["dropped"]} == {2}


def test_build_dedup_recent_filter_disabled_when_days_zero(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    fresh = _iso(datetime.now(TZ))
    _save_ledger(ws, (_record("A100", UploadStatus.SUCCEEDED, updated_at=fresh, seq=1),))
    results = [_row(1, "confirmed", sku="A100", score=90.0)]
    dedup = match._build_dedup(ws, MatchConfig(recent_publish_days=0, keep_top_n=7), results)
    assert dedup["kept"] == [1]
    assert dedup["dropped"] == []
