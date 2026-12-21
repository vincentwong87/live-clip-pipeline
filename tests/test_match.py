"""match 步骤单测（``src/liveclip/steps/match.py``）—— 硬过滤 + 去重 + manual 档解析 + 校验分支。

覆盖：
- ``_parse_ledger_ts``：``Z`` 后缀换算 ``+08:00`` / naive 按 ``+08:00`` 解释 / 空串与脏格式 → ``None``
- ``_load_recent_published_skus``：SUCCEEDED / SUBMITTED_UNVERIFIED / PENDING 预约窗口 /
  FAILED / 脏时间戳 / 账本缺失或损坏 / ``days <= 0`` 关闭过滤
- ``_filter_recent_published``：只淘汰 ``confirmed``；``out_of_library`` /
  ``needs_confirm`` / ``manual_pending`` 一律放行
- ``_build_dedup``：7 天过滤 + 同款去重留高分 + **``keep_top_n`` 截断覆盖
  confirmed ∪ out_of_library** + ``needs_confirm`` / ``manual_pending`` 不进候选
- ``parse_labels`` / ``_parse_label_value``：``--apply-labels`` 的 JSON 标注解析
  （字符串/对象两种值形态、``group`` 前缀键、各类非法输入抛 ``HardFailure``）
- ``_to_manual_record`` / ``_write_pending_list``：manual 档记录结构与待标注清单
- ``run`` 校验分支（非法 mode / embedding 未实现 / labels 非 manual / 缺打分产物 /
  空组 warn）与 manual 段1 / 段2 端到端（不碰 LLM、不碰媒体）
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from liveclip.core.config import MatchConfig
from liveclip.core.errors import HardFailure
from liveclip.core.report import ReportWriter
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


# ── parse_labels（--apply-labels 解析）───────────────────────────────────


def test_parse_labels_accepts_numeric_and_group_keys() -> None:
    raw = json.dumps(
        {
            "42": "101-25B31",
            "group7": "102-KK01",
            "GROUP9": "103-ZZ99",
            " 12 ": "104-AA00",
        },
        ensure_ascii=False,
    )
    labels = match.parse_labels(raw)
    assert labels == {
        42: match.LabelInput(sku="101-25B31", cover_sec=None),
        7: match.LabelInput(sku="102-KK01", cover_sec=None),
        9: match.LabelInput(sku="103-ZZ99", cover_sec=None),
        12: match.LabelInput(sku="104-AA00", cover_sec=None),
    }


def test_parse_labels_object_form_with_cover_sec() -> None:
    raw = json.dumps(
        {
            "group1": {"sku": " 101-25B31 ", "cover_sec": 25.0},
            "group2": {"sku": "102-KK01", "cover_sec": 12},
            "group3": {"sku": "103-ZZ99", "cover_sec": 0},
            "group4": {"sku": "104-AA00"},
        },
        ensure_ascii=False,
    )
    labels = match.parse_labels(raw)
    assert labels[1] == match.LabelInput(sku="101-25B31", cover_sec=25.0)
    assert labels[2] == match.LabelInput(sku="102-KK01", cover_sec=12.0)
    assert labels[3] == match.LabelInput(sku="103-ZZ99", cover_sec=0.0)
    assert labels[4] == match.LabelInput(sku="104-AA00", cover_sec=None)


def test_parse_labels_empty_object_returns_empty() -> None:
    assert match.parse_labels("{}") == {}


def test_parse_labels_invalid_json_raises() -> None:
    with pytest.raises(HardFailure, match="不是合法 JSON"):
        match.parse_labels("not json")


@pytest.mark.parametrize("raw", ["[1, 2]", '"101-25B31"', "42", "null"])
def test_parse_labels_non_object_json_raises(raw: str) -> None:
    with pytest.raises(HardFailure, match="必须是 JSON 对象"):
        match.parse_labels(raw)


@pytest.mark.parametrize("key", ["abc", "groupabc"])
def test_parse_labels_rejects_bad_group_key(key: str) -> None:
    with pytest.raises(HardFailure, match="不是合法组号"):
        match.parse_labels(json.dumps({key: "S1"}))


@pytest.mark.parametrize("value", [5, None, "", "   ", [1], True])
def test_parse_labels_rejects_invalid_value_shapes(value: object) -> None:
    with pytest.raises(HardFailure):
        match.parse_labels(json.dumps({"1": value}, ensure_ascii=False))


@pytest.mark.parametrize(
    "value", [{}, {"sku": ""}, {"sku": "   "}, {"sku": 123}, {"cover_sec": 25.0}]
)
def test_parse_labels_rejects_object_without_valid_sku(value: dict[str, object]) -> None:
    with pytest.raises(HardFailure, match="缺 sku 字段"):
        match.parse_labels(json.dumps({"1": value}, ensure_ascii=False))


@pytest.mark.parametrize("bad_cover", ["25", True, False, [1], {"x": 1}])
def test_parse_labels_rejects_non_numeric_cover_sec(bad_cover: object) -> None:
    raw = json.dumps({"1": {"sku": "S1", "cover_sec": bad_cover}}, ensure_ascii=False)
    with pytest.raises(HardFailure, match="cover_sec 必须是数字秒数"):
        match.parse_labels(raw)


def test_parse_labels_rejects_negative_cover_sec() -> None:
    raw = json.dumps({"1": {"sku": "S1", "cover_sec": -0.5}})
    with pytest.raises(HardFailure, match="不能为负"):
        match.parse_labels(raw)


# ── _to_manual_record ────────────────────────────────────────────────────


def test_to_manual_record_with_sku_is_confirmed() -> None:
    group: dict[str, Any] = {"group_id": 3, "final_score": 88.5}
    record = match._to_manual_record(group, "101-25B31", cover_sec=25.0)
    assert record["group_id"] == 3
    assert record["final_score"] == 88.5
    assert record["assignment"] == {"status": "confirmed", "sku": "101-25B31"}
    assert record["confidence"] == "人工标注"
    assert record["reason"] == "人工标注款号（manual 档，零 LLM）"
    assert record["video_description"] == ""
    assert record["selected_frames"] == []
    assert record["cover_frame"] is None
    assert record["cover_sec"] == 25.0
    assert record["cover_desc"] == ""
    assert record["no_match"] is False
    assert record["retried"] is False
    assert record["usage"] is None


def test_to_manual_record_without_sku_is_manual_pending() -> None:
    record = match._to_manual_record({"group_id": 5, "final_score": 40.0}, "")
    assert record["assignment"] == {"status": "manual_pending", "sku": ""}
    assert record["confidence"] == ""
    assert "待补" in str(record["reason"])
    assert record["cover_sec"] is None
    assert record["cover_frame"] is None
    assert record["no_match"] is False


def test_to_manual_record_coerces_group_id_and_missing_score() -> None:
    record = match._to_manual_record({"group_id": "7"}, "X1")
    assert record["group_id"] == 7
    assert record["final_score"] is None
    assert record["cover_sec"] is None


# ── _write_pending_list ──────────────────────────────────────────────────


def test_write_pending_list_without_video_writes_empty_frames(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    recut_dir = ws.recut
    recut_dir.mkdir(parents=True, exist_ok=True)
    report = ReportWriter(run_id="t", stage="match")
    out = match._write_pending_list(
        ws,
        [{"group_id": 1, "final_score": 80.0}],
        recut_dir,
        report,
        frame_count=6,
    )
    assert out == recut_dir / match.MANUAL_PENDING_REL
    items = json.loads(out.read_text(encoding="utf-8"))
    assert items == [{"group_id": 1, "final_score": 80.0, "frames": []}]


def test_write_pending_list_samples_frames_for_existing_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    recut_dir = ws.recut
    recut_dir.mkdir(parents=True, exist_ok=True)
    (recut_dir / "group01_素材.mp4").write_bytes(b"")
    (recut_dir / "group2_素材.mp4").write_bytes(b"")
    calls: list[tuple[str, int, int]] = []

    def fake_sample(_ws: Workspace, video: Path, group_id: int, *, count: int) -> list[Path]:
        calls.append((video.name, group_id, count))
        return [Path(f"/frames/g{group_id}.jpg")]

    monkeypatch.setattr(match, "_sample_candidate_frames", fake_sample)
    report = ReportWriter(run_id="t", stage="match")
    groups: list[dict[str, Any]] = [
        {"group_id": 1, "final_score": 90.0},
        {"group_id": 2},
        {"group_id": 3, "final_score": 10.0},
    ]
    out = match._write_pending_list(ws, groups, recut_dir, report, frame_count=4)
    items = json.loads(out.read_text(encoding="utf-8"))
    assert calls == [("group01_素材.mp4", 1, 4), ("group2_素材.mp4", 2, 4)]
    assert items == [
        {"group_id": 1, "final_score": 90.0, "frames": ["/frames/g1.jpg"]},
        {"group_id": 2, "final_score": None, "frames": ["/frames/g2.jpg"]},
        {"group_id": 3, "final_score": 10.0, "frames": []},
    ]


# ── run() 校验分支 ───────────────────────────────────────────────────────


def _report() -> ReportWriter:
    return ReportWriter(run_id="t", stage="match")


def _write_scoring(ws: Workspace, scores: list[dict[str, Any]]) -> None:
    path = ws.recut / match.SCORING_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"scores": scores}, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("mode", ["off", "bogus"])
def test_run_rejects_invalid_mode(tmp_path: Path, mode: str) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    with pytest.raises(HardFailure, match="非法"):
        match.run(ws, MatchConfig(mode=mode), _report())


def test_run_rejects_embedding_mode(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    with pytest.raises(HardFailure, match="尚未实现"):
        match.run(ws, MatchConfig(mode="embedding"), _report())


def test_run_rejects_labels_outside_manual_mode(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    with pytest.raises(HardFailure, match="只对 manual 档有效"):
        match.run(
            ws,
            MatchConfig(mode="llm"),
            _report(),
            labels={1: match.LabelInput(sku="X1")},
        )


def test_run_requires_scoring_artifact(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    with pytest.raises(HardFailure, match="缺少打分产物"):
        match.run(ws, MatchConfig(mode="llm"), _report())


def test_run_warns_when_all_groups_hard_eliminated(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    _write_scoring(ws, [{"group_id": 1, "final_score": 90.0, "verdict": "❌ 故障"}])
    outcome = match.run(ws, MatchConfig(mode="llm"), _report())
    assert outcome.status == "warn"
    assert outcome.exit_code == 0
    assert "没有可匹配的组" in outcome.message


# ── run() manual 段1 / 段2（零 LLM、无媒体）─────────────────────────────


def test_run_manual_stage1_writes_pending_list_and_match_result(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    _write_scoring(ws, [{"group_id": 1, "final_score": 88.0, "verdict": ""}])
    outcome = match.run(ws, MatchConfig(mode="manual"), _report())
    assert outcome.status == "warn"
    assert outcome.exit_code == 0
    assert "已标注 0，待人工标注 1" in outcome.message
    recut = ws.recut
    result_path = recut / match.MATCH_REL
    pending_path = recut / match.MANUAL_PENDING_REL
    assert result_path.exists()
    assert pending_path.exists()
    assert set(outcome.artifacts) == {result_path, pending_path}
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["params"]["mode"] == "manual"
    assert payload["params"]["labels_source"] == "pending"
    assert payload["groups"][0]["assignment"] == {"status": "manual_pending", "sku": ""}
    assert payload["dedup"]["kept"] == []
    items = json.loads(pending_path.read_text(encoding="utf-8"))
    assert items == [{"group_id": 1, "final_score": 88.0, "frames": []}]


def test_run_manual_stage2_applies_labels_and_skips_pending_list(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    _write_scoring(
        ws,
        [
            {"group_id": 1, "final_score": 88.0, "verdict": ""},
            {"group_id": 2, "final_score": 70.0, "verdict": ""},
        ],
    )
    labels = {1: match.LabelInput(sku="101-25B31", cover_sec=25.0)}
    outcome = match.run(ws, MatchConfig(mode="manual"), _report(), labels=labels)
    assert outcome.status == "warn"
    assert outcome.exit_code == 0
    assert "已标注 1，待人工标注 1" in outcome.message
    recut = ws.recut
    result_path = recut / match.MATCH_REL
    assert not (recut / match.MANUAL_PENDING_REL).exists()
    assert outcome.artifacts == (result_path,)
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["params"]["labels_source"] == "interactive"
    groups = {row["group_id"]: row for row in payload["groups"]}
    assert groups[1]["assignment"] == {"status": "confirmed", "sku": "101-25B31"}
    assert groups[1]["cover_sec"] == 25.0
    assert groups[1]["confidence"] == "人工标注"
    assert groups[2]["assignment"] == {"status": "manual_pending", "sku": ""}
    assert payload["dedup"]["kept"] == [1]
    assert payload["dedup"]["dropped"] == []
