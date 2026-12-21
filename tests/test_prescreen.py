"""A-1 预筛：分辨率判据 P4（2.1 B-1）+ 纯函数 + 配置透传。

- 纯函数：``_main_resolution_of``（时长加权众数）/ ``_resolution_in``（段内跨度加权最大）
- 内核：``prescreen()`` 回调全 mock（不碰真媒体），覆盖 P4 正常淘汰 +
  判据顺序 + 四个「跳过」分支（开关关 / 无回调 / 主流不可得 / 段内无样本）+ 留痕
- 配置：``_to_core_config`` 的 ``reject_low_resolution`` 透传
"""

from __future__ import annotations

import pytest

from liveclip.core.config import PrescreenConfig as StepPrescreenConfig
from liveclip.prescreen import (
    Decision,
    LowInfoView,
    PrescreenConfig,
    PrescreenReport,
    PrescreenResult,
    RejectCode,
    ResolutionOf,
    ResolutionView,
    SegmentView,
    prescreen,
)
from liveclip.resolution import ResolutionSamples
from liveclip.steps.prescreen import (
    _main_resolution_of,
    _resolution_in,
    _to_core_config,
)

MAIN = (960, 1920)


def _segment(duration: float = 30.0, *, start: float = 0.0) -> SegmentView:
    end = start + duration
    return SegmentView(index=1, start=start, end=end, label=f"{start:.0f}-{end:.0f}")


def _fixed_resolution(view: ResolutionView) -> ResolutionOf:
    return lambda _segment: view


def _run_report(
    segment: SegmentView,
    *,
    resolution_of: ResolutionOf | None,
    main_resolution: tuple[int, int] | None,
    config: PrescreenConfig | None = None,
) -> PrescreenReport:
    return prescreen(
        [segment],
        static_ratio_of=lambda _segment: 0.0,
        low_info_of=lambda _segment: LowInfoView(),
        style_boundaries=(),
        resolution_of=resolution_of,
        main_resolution=main_resolution,
        config=config,
        source="test",
    )


def _run_one(
    segment: SegmentView,
    *,
    resolution_of: ResolutionOf | None,
    main_resolution: tuple[int, int] | None,
    config: PrescreenConfig | None = None,
) -> PrescreenResult:
    report = _run_report(
        segment,
        resolution_of=resolution_of,
        main_resolution=main_resolution,
        config=config,
    )
    assert len(report.results) == 1
    return report.results[0]


# ── 纯函数：_main_resolution_of ──────────────────────────────────────────


def test_main_resolution_span_weighted_mode() -> None:
    """(960,1920) 权重 10+10=20 > (320,640) 权重 10 ⇒ 返回 (960,1920)。"""
    samples = ResolutionSamples(
        times=(0.0, 10.0, 20.0),
        widths=(960, 320, 960),
        heights=(1920, 640, 1920),
    )
    assert _main_resolution_of(samples, 30.0) == (960, 1920)


@pytest.mark.parametrize(
    "samples",
    [
        ResolutionSamples(times=(5.0,), widths=(320,), heights=(240,)),
        ResolutionSamples(),
    ],
    ids=["single-keyframe", "empty"],
)
def test_main_resolution_needs_at_least_two_keyframes(
    samples: ResolutionSamples,
) -> None:
    """关键帧数 < 2 ⇒ None（P4 判据整体跳过）。"""
    assert _main_resolution_of(samples, 30.0) is None


# ── 纯函数：_resolution_in ───────────────────────────────────────────────


def test_resolution_in_uses_span_weighted_max_within_segment() -> None:
    """段 [5,26) 只覆盖 t=10 / t=20 两个关键帧：960x1920 跨 10s 胜过 320x640 跨 6s。"""
    samples = ResolutionSamples(
        times=(0.0, 2.0, 10.0, 20.0),
        widths=(320, 960, 960, 320),
        heights=(640, 1920, 1920, 640),
    )
    view = _resolution_in(samples, 5.0, 26.0)
    assert view == ResolutionView(width=960, height=1920, available=True)


def test_resolution_in_no_keyframe_in_segment_is_unavailable() -> None:
    """段内无关键帧 → available=False（不误杀）。"""
    samples = ResolutionSamples(
        times=(0.0, 10.0),
        widths=(320, 320),
        heights=(240, 240),
    )
    view = _resolution_in(samples, 100.0, 120.0)
    assert view == ResolutionView(available=False)


# ── 内核 P4 判定 ─────────────────────────────────────────────────────────


def test_judge_order_duration_before_resolution() -> None:
    """既短又低分辨率 → 先命中时长 P_TOO_SHORT（不是 P4）。"""
    result = _run_one(
        _segment(10.0),
        resolution_of=_fixed_resolution(ResolutionView(width=960, height=1280, available=True)),
        main_resolution=MAIN,
    )
    assert result.decision == Decision.REJECTED
    assert result.reasons == (RejectCode.P_TOO_SHORT,)
    assert RejectCode.P_LOW_RESOLUTION not in result.reasons


def test_judge_rejects_low_resolution_as_p4() -> None:
    """height < 主流高度 → 淘汰，reasons == ('P4',)，reason_text 正确。"""
    result = _run_one(
        _segment(30.0),
        resolution_of=_fixed_resolution(ResolutionView(width=960, height=1280, available=True)),
        main_resolution=MAIN,
    )
    assert result.decision == Decision.REJECTED
    assert result.reasons == ("P4",)
    assert result.reason_text() == "分辨率低于主流"


def test_judge_height_only_not_width() -> None:
    """只比 height：width 更小但 height 相同不淘汰；width 更大但 height 更低仍淘汰。"""
    width_smaller = _run_one(
        _segment(120.0),
        resolution_of=_fixed_resolution(ResolutionView(width=320, height=1920, available=True)),
        main_resolution=MAIN,
    )
    assert width_smaller.decision == Decision.KEPT

    width_larger = _run_one(
        _segment(30.0),
        resolution_of=_fixed_resolution(ResolutionView(width=1920, height=640, available=True)),
        main_resolution=MAIN,
    )
    assert width_larger.decision == Decision.REJECTED
    assert width_larger.reasons == ("P4",)


def test_judge_switch_off_skips_p4() -> None:
    """reject_low_resolution=False → 低分辨率也不淘汰。"""
    result = _run_one(
        _segment(120.0),
        resolution_of=_fixed_resolution(ResolutionView(width=960, height=1280, available=True)),
        main_resolution=MAIN,
        config=PrescreenConfig(reject_low_resolution=False),
    )
    assert result.decision == Decision.KEPT


def test_judge_no_resolution_callback_skips() -> None:
    """resolution_of=None → 跳过 P4（不报错、不淘汰）。"""
    result = _run_one(
        _segment(120.0),
        resolution_of=None,
        main_resolution=MAIN,
    )
    assert result.decision == Decision.KEPT


def test_judge_missing_main_resolution_skips() -> None:
    """main_resolution=None → 跳过 P4。"""
    result = _run_one(
        _segment(120.0),
        resolution_of=_fixed_resolution(ResolutionView(width=960, height=1280, available=True)),
        main_resolution=None,
    )
    assert result.decision == Decision.KEPT


def test_judge_unavailable_segment_resolution_skips() -> None:
    """段内无样本（available=False）→ 跳过 P4。"""
    result = _run_one(
        _segment(120.0),
        resolution_of=_fixed_resolution(ResolutionView(available=False)),
        main_resolution=MAIN,
    )
    assert result.decision == Decision.KEPT


def test_judge_traces_resolution_signals_and_thresholds() -> None:
    """淘汰/保留的 signals 含 width/height；thresholds 含 main_width/main_height。"""
    rejected_report = _run_report(
        _segment(30.0),
        resolution_of=_fixed_resolution(ResolutionView(width=960, height=1280, available=True)),
        main_resolution=MAIN,
    )
    rejected = rejected_report.results[0]
    assert rejected.signals["width"] == 960.0
    assert rejected.signals["height"] == 1280.0
    assert rejected_report.thresholds["main_width"] == 960.0
    assert rejected_report.thresholds["main_height"] == 1920.0

    kept_report = _run_report(
        _segment(120.0),
        resolution_of=_fixed_resolution(ResolutionView(width=960, height=1920, available=True)),
        main_resolution=MAIN,
    )
    kept = kept_report.results[0]
    assert kept.decision == Decision.KEPT
    assert kept.signals["width"] == 960.0
    assert kept.signals["height"] == 1920.0

    no_main_report = _run_report(
        _segment(120.0),
        resolution_of=_fixed_resolution(ResolutionView(width=960, height=1920, available=True)),
        main_resolution=None,
    )
    assert "main_width" not in no_main_report.thresholds
    assert "main_height" not in no_main_report.thresholds


# ── 配置透传 ─────────────────────────────────────────────────────────────


def test_to_core_config_passes_reject_low_resolution() -> None:
    """reject_low_resolution 从步骤配置透传到核心配置（默认 True）。"""
    assert _to_core_config(StepPrescreenConfig()).reject_low_resolution is True
    assert (
        _to_core_config(StepPrescreenConfig(reject_low_resolution=False)).reject_low_resolution
        is False
    )
