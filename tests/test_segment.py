"""按款切分（环节 2）的校验规则测试。

对应 spec §3.3 环节 2 的判据与 §3.2 的失败分级。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from liveclip.segment import (
    MAX_STYLE_SECONDS,
    MIN_STYLE_SECONDS,
    SegmentError,
    SegmentPlanBuilder,
    StyleSegment,
    load_ledger,
    save_ledger,
    segments_from_rows,
)


def _seg(code: str, start: float, end: float, title: str = "") -> StyleSegment:
    return StyleSegment(style_code=code, start=start, end=end, title=title)


def test_build_ok() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=3600)
    plan = builder.build([_seg("A001", 0, 600), _seg("A002", 600, 1200)])

    assert plan.style_codes == ("A001", "A002")
    assert plan.ledger.covered_seconds() == 1200.0
    assert plan.warnings == ()
    # 尾部未覆盖段应进 unmatched（判据：缺口全部进 unmatched/）
    assert plan.unmatched == ((1200.0, 3600.0),)


def test_empty_ledger_is_hard_failure() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=3600)
    with pytest.raises(SegmentError, match="款清单为空"):
        builder.build([])


def test_duplicate_style_code_is_hard_failure() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=3600)
    with pytest.raises(SegmentError, match="款号重复"):
        builder.build([_seg("A001", 0, 600), _seg("A001", 700, 900)])


def test_out_of_bounds_is_hard_failure() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=600)
    with pytest.raises(SegmentError, match="超出回放时长"):
        builder.build([_seg("A001", 0, 700)])


def test_negative_start_is_hard_failure() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=600)
    with pytest.raises(SegmentError, match="起始时间为负"):
        builder.build([_seg("A001", -1, 600)])


def test_inverted_interval_is_hard_failure() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=600)
    with pytest.raises(SegmentError, match="区间非法"):
        builder.build([_seg("A001", 300, 100)])


def test_overlapping_intervals_is_hard_failure() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=600)
    with pytest.raises(SegmentError, match="重叠"):
        builder.build([_seg("A001", 0, 400), _seg("A002", 300, 600)])


def test_short_style_produces_warning() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=3600)
    plan = builder.build([_seg("A001", 0, MIN_STYLE_SECONDS - 30)])
    assert len(plan.warnings) == 1
    assert "偏离预期" in plan.warnings[0]


def test_long_style_produces_warning() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=3600)
    plan = builder.build([_seg("A001", 0, MAX_STYLE_SECONDS + 60)])
    assert len(plan.warnings) == 1


def test_gaps_become_unmatched() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=1000)
    plan = builder.build([_seg("A001", 100, 400)])
    assert plan.unmatched == ((0.0, 100.0), (400.0, 1000.0))


def test_covered_seconds() -> None:
    builder = SegmentPlanBuilder(replay_id="r1", total_duration=1000)
    plan = builder.build([_seg("A001", 0, 300), _seg("A002", 300, 500)])
    assert plan.ledger.covered_seconds() == 500.0


def test_ledger_roundtrip(tmp_path: Path) -> None:
    ledger_payload = {
        "replay_id": "r9",
        "total_duration": 3600.0,
        "segments": [{"style_code": "A001", "start": 0, "end": 600, "title": "真丝衬衫"}],
    }
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(ledger_payload, ensure_ascii=False), encoding="utf-8")

    ledger = load_ledger(path)
    assert ledger.replay_id == "r9"
    assert ledger.segments[0].title == "真丝衬衫"

    out = tmp_path / "out.json"
    save_ledger(ledger, out)
    again = load_ledger(out)
    assert again.to_dict() == ledger.to_dict()


def test_load_ledger_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SegmentError, match="不存在"):
        load_ledger(tmp_path / "nope.json")


def test_segments_from_rows_requires_fields() -> None:
    with pytest.raises(SegmentError, match="缺少必需字段"):
        segments_from_rows([{"style_code": "A001"}])
