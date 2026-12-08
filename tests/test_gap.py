"""空档检测测试（环节 2 的核心）。

对应 ADR-011 决策 1–3：
- 决策 1：款边界 = 空档期两端，空档期本身不属于任何款
- 决策 2：主信号 = 帧间运动量
- 决策 3：分层（信号 → 组合 → 切分），信号可插拔

**测试分层**（STD-002 §3）：本文件全部是**纯函数层** ——
不碰 ffmpeg、不碰真实视频。ffmpeg 编码类用例在 ``test_cut.py``。
外部依赖层（真实回放）不进 CI。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from liveclip.gap import (
    Gap,
    GapDetectionError,
    MotionSample,
    SignalDetector,
    StaticFrameDetector,
    combine_gaps,
    detect_gaps,
    gaps_from_samples,
    segments_from_gaps,
)


def _samples(pairs: list[tuple[float, float]]) -> list[MotionSample]:
    """由 (时间, 运动量) 列表造采样序列。"""
    return [MotionSample(time=t, motion=m) for t, m in pairs]


def _static_run(start: float, count: int, motion: float = 0.2) -> list[tuple[float, float]]:
    """一段连续静止的采样（每秒一帧）。"""
    return [(start + i, motion) for i in range(count)]


def _moving_run(start: float, count: int, motion: float = 10.0) -> list[tuple[float, float]]:
    """一段连续有运动的采样。"""
    return [(start + i, motion) for i in range(count)]


# ── 正常路径 ──────────────────────────────────────────────────────────────


def test_detects_single_gap() -> None:
    """人在场 10s → 空档 6s → 人在场 10s。"""
    pairs = _moving_run(0, 10) + _static_run(10, 6) + _moving_run(16, 10)
    gaps = gaps_from_samples(
        _samples(pairs), motion_threshold=2.0, min_gap_seconds=5.0
    )
    assert len(gaps) == 1
    assert gaps[0].duration == 6.0
    assert gaps[0].start == 10.0
    assert gaps[0].end == 16.0


def test_gap_motion_stats_recorded() -> None:
    pairs = _static_run(0, 6, motion=0.3)
    gaps = gaps_from_samples(_samples(pairs), motion_threshold=2.0, min_gap_seconds=5.0)
    assert len(gaps) == 1
    assert gaps[0].mean_motion == pytest.approx(0.3)
    assert gaps[0].max_motion == pytest.approx(0.3)
    assert gaps[0].signal == "static_frame"


def test_multiple_gaps() -> None:
    pairs = (
        _moving_run(0, 10)
        + _static_run(10, 6)
        + _moving_run(16, 10)
        + _static_run(26, 8)
        + _moving_run(34, 10)
    )
    gaps = gaps_from_samples(_samples(pairs), motion_threshold=2.0, min_gap_seconds=5.0)
    assert len(gaps) == 2
    assert [g.duration for g in gaps] == [6.0, 8.0]


# ── min_gap_seconds 过滤 ─────────────────────────────────────────────────


def test_min_gap_filters_short_static_run() -> None:
    """静止 3s < min_gap 5s → 不算空档。"""
    pairs = _moving_run(0, 10) + _static_run(10, 3) + _moving_run(13, 10)
    gaps = gaps_from_samples(_samples(pairs), motion_threshold=2.0, min_gap_seconds=5.0)
    assert gaps == ()


def test_min_gap_boundary_exact() -> None:
    """静止恰好 5s → 算空档（>= 而非 >）。"""
    pairs = _moving_run(0, 10) + _static_run(10, 5) + _moving_run(15, 10)
    gaps = gaps_from_samples(_samples(pairs), motion_threshold=2.0, min_gap_seconds=5.0)
    assert len(gaps) == 1
    assert gaps[0].duration == 5.0


def test_min_gap_larger_filters_more() -> None:
    pairs = _moving_run(0, 10) + _static_run(10, 6) + _moving_run(16, 10)
    assert gaps_from_samples(
        _samples(pairs), motion_threshold=2.0, min_gap_seconds=5.0
    )
    assert (
        gaps_from_samples(_samples(pairs), motion_threshold=2.0, min_gap_seconds=8.0)
        == ()
    )


# ── 运动量阈值 ───────────────────────────────────────────────────────────


def test_motion_threshold_filters_static() -> None:
    """运动量 1.5 < 阈值 2.0 → 算静止。"""
    pairs = _moving_run(0, 10) + _static_run(10, 6, motion=1.5) + _moving_run(16, 10)
    gaps = gaps_from_samples(_samples(pairs), motion_threshold=2.0, min_gap_seconds=5.0)
    assert len(gaps) == 1


def test_motion_threshold_filters_moving() -> None:
    """运动量 2.5 >= 阈值 2.0 → 不算静止。"""
    pairs = _moving_run(0, 10) + _static_run(10, 6, motion=2.5) + _moving_run(16, 10)
    gaps = gaps_from_samples(_samples(pairs), motion_threshold=2.0, min_gap_seconds=5.0)
    assert gaps == ()


def test_negative_threshold_rejected() -> None:
    with pytest.raises(GapDetectionError, match="不能为负"):
        gaps_from_samples(_samples([(0, 0.1)]), motion_threshold=-1.0, min_gap_seconds=5.0)


def test_non_positive_min_gap_rejected() -> None:
    with pytest.raises(GapDetectionError, match="必须为正"):
        gaps_from_samples(_samples([(0, 0.1)]), motion_threshold=2.0, min_gap_seconds=0.0)


# ── 切分逻辑（共用，不属于任何具体策略）────────────────────────────────


def test_segments_from_gaps_boundaries_are_gap_edges() -> None:
    """边界 = 空档两端；空档本身不属于任何款。"""
    gaps = (Gap(start=10.0, end=16.0, mean_motion=0.2, max_motion=0.3),)
    segments = segments_from_gaps(gaps, total_duration=30.0, min_style_seconds=1.0)
    assert segments == ((0.0, 10.0), (16.0, 30.0))


def test_segments_from_gaps_without_gap_is_whole_video() -> None:
    segments = segments_from_gaps((), total_duration=100.0, min_style_seconds=1.0)
    assert segments == ((0.0, 100.0),)


def test_adjacent_short_segments_are_merged() -> None:
    """相邻片段均过短 → 合并（ADR-011 代价表：假阳性缓解）。"""
    gaps = (
        Gap(start=10.0, end=16.0, mean_motion=0.2, max_motion=0.3),
        Gap(start=20.0, end=26.0, mean_motion=0.2, max_motion=0.3),
    )
    # min_style_seconds=300 → 中间那段 4s 与两侧都过短 → 合并
    segments = segments_from_gaps(gaps, total_duration=40.0, min_style_seconds=300.0)
    assert segments == ((0.0, 40.0),)


def test_long_segment_not_merged_with_neighbor() -> None:
    """一侧够长 → 不合并。"""
    gaps = (Gap(start=20.0, end=26.0, mean_motion=0.2, max_motion=0.3),)
    segments = segments_from_gaps(gaps, total_duration=40.0, min_style_seconds=300.0)
    # 首段 20s 过短，与后段 14s（也过短）合并 → 一整段
    assert segments == ((0.0, 40.0),)


def test_segments_rejects_invalid_duration() -> None:
    with pytest.raises(GapDetectionError, match="时长非法"):
        segments_from_gaps((), total_duration=0.0, min_style_seconds=300.0)


# ── 组合策略（combine=all / any）────────────────────────────────────────


def test_combine_all_intersection() -> None:
    """all = 交集：被两个信号都覆盖的时段才算。"""
    per_signal = {
        "static_frame": (Gap(start=10.0, end=20.0, mean_motion=0.2, max_motion=0.3),),
        "other": (Gap(start=15.0, end=25.0, mean_motion=0.2, max_motion=0.3),),
    }
    combined = combine_gaps(per_signal, combine="all", min_gap_seconds=5.0)
    assert len(combined) == 1
    assert combined[0].start == 15.0
    assert combined[0].end == 20.0


def test_combine_any_union() -> None:
    """any = 并集：任一信号覆盖即算。"""
    per_signal = {
        "static_frame": (Gap(start=10.0, end=20.0, mean_motion=0.2, max_motion=0.3),),
        "other": (Gap(start=15.0, end=25.0, mean_motion=0.2, max_motion=0.3),),
    }
    combined = combine_gaps(per_signal, combine="any", min_gap_seconds=5.0)
    assert len(combined) == 1
    assert combined[0].start == 10.0
    assert combined[0].end == 25.0


def test_combine_all_empty_when_no_overlap() -> None:
    """两信号不重叠 → all 得空。"""
    per_signal = {
        "static_frame": (Gap(start=10.0, end=15.0, mean_motion=0.2, max_motion=0.3),),
        "other": (Gap(start=30.0, end=35.0, mean_motion=0.2, max_motion=0.3),),
    }
    assert combine_gaps(per_signal, combine="all", min_gap_seconds=5.0) == ()


def test_combine_single_signal_all_equals_any() -> None:
    """单信号时 all 与 any 等价。"""
    per_signal = {
        "static_frame": (Gap(start=10.0, end=20.0, mean_motion=0.2, max_motion=0.3),),
    }
    all_result = combine_gaps(per_signal, combine="all", min_gap_seconds=5.0)
    any_result = combine_gaps(per_signal, combine="any", min_gap_seconds=5.0)
    assert all_result == any_result


def test_combine_rejects_unknown_mode() -> None:
    with pytest.raises(GapDetectionError, match="未知的组合方式"):
        combine_gaps({"static_frame": ()}, combine="either", min_gap_seconds=5.0)


def test_combine_empty_signals_returns_empty() -> None:
    assert combine_gaps({}, combine="all", min_gap_seconds=5.0) == ()


# ── 信号可插拔（ADR-011 决策 3 的插拔点）────────────────────────────────


def test_detect_gaps_rejects_unknown_signal() -> None:
    with pytest.raises(GapDetectionError, match="未知信号"):
        detect_gaps(
            Path("/nonexistent.mp4"),
            motion_threshold=2.0,
            min_gap_seconds=5.0,
            signals=("no_such_signal",),
        )


def test_detect_gaps_requires_at_least_one_signal() -> None:
    with pytest.raises(GapDetectionError, match="至少要启用一个信号"):
        detect_gaps(
            Path("/nonexistent.mp4"),
            motion_threshold=2.0,
            min_gap_seconds=5.0,
            signals=(),
        )


def test_static_frame_detector_is_registered() -> None:
    from liveclip.gap import SIGNAL_REGISTRY

    assert "static_frame" in SIGNAL_REGISTRY
    assert SIGNAL_REGISTRY["static_frame"] is StaticFrameDetector


def test_custom_signal_can_be_added_without_touching_split_logic() -> None:
    """新信号只需实现检测器；切分逻辑（segments_from_gaps）完全不用改。"""

    class AlwaysGapDetector(SignalDetector):
        name = "always_gap"

        def detect(
            self,
            video: Path,
            *,
            motion_threshold: float,
            min_gap_seconds: float,
            fps: float = 1.0,
        ) -> tuple[Gap, ...]:
            return (Gap(start=10.0, end=20.0, mean_motion=0.0, max_motion=0.0),)

    from liveclip.gap import SIGNAL_REGISTRY

    SIGNAL_REGISTRY["always_gap"] = AlwaysGapDetector
    try:
        gaps = detect_gaps(
            Path("/nonexistent.mp4"),
            motion_threshold=2.0,
            min_gap_seconds=5.0,
            signals=("always_gap",),
        )
        assert len(gaps) == 1
        # 切分逻辑与信号无关
        segments = segments_from_gaps(gaps, total_duration=30.0, min_style_seconds=1.0)
        assert segments == ((0.0, 10.0), (20.0, 30.0))
    finally:
        del SIGNAL_REGISTRY["always_gap"]
