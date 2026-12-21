"""低信息帧原语单测（``src/liveclip/lowinfo.py``）—— 纯聚合 + ffmpeg metadata 文本解析。

覆盖：
- ``FrameInfo.contrast`` / ``DeadWindow.duration`` / ``DeadWindow.to_dict``
- ``LowInfoSamples``：``dark_ratio_in`` / ``flat_ratio_in``（左闭右开 + 无帧 0.0）、
  ``dead_windows_in``（连续区间、kind 判定、``min_run_seconds`` 门限、
  步长取中位数容忍抖动）、``dead_ratio_in``（墙钟占比 + 1.0 封顶）
- ``_parse``：ffmpeg ``metadata=print`` 文本 → ``FrameInfo``（缺字段帧跳过 / 空输出抛错）
- ``measure_low_info``：``fps <= 0`` 抛 ``LowInfoError``；``_ffmpeg_binary`` 环境变量覆盖

``dead_windows_in`` 被正常帧打断时 ``end = 末个 dead 帧时间 + step``（已修复并锁边界）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from liveclip import lowinfo
from liveclip.lowinfo import (
    DeadWindow,
    FrameInfo,
    LowInfoError,
    LowInfoSamples,
    _ffmpeg_binary,
    _parse,
    measure_low_info,
)

DARK = 40.0
FLAT = 10.0


def _frame(
    t: float, *, y_avg: float = 128.0, y_min: float = 20.0, y_max: float = 220.0
) -> FrameInfo:
    return FrameInfo(time=t, y_avg=y_avg, y_min=y_min, y_max=y_max)


def _dark(t: float) -> FrameInfo:
    """暗帧（YAVG < 40）但非纯色（contrast=24 ≥ 10）。"""
    return _frame(t, y_avg=16.0, y_min=16.0, y_max=40.0)


def _flat(t: float) -> FrameInfo:
    """纯色帧（contrast=0 < 10）但非暗（YAVG=128）。"""
    return _frame(t, y_avg=128.0, y_min=128.0, y_max=128.0)


def _black(t: float) -> FrameInfo:
    """既是暗帧又是纯色帧。"""
    return _frame(t, y_avg=16.0, y_min=16.0, y_max=16.0)


def _windows(
    samples: LowInfoSamples, start: float, end: float, *, min_run: float = 1.0
) -> tuple[DeadWindow, ...]:
    return samples.dead_windows_in(
        start,
        end,
        dark_threshold=DARK,
        flat_threshold=FLAT,
        min_run_seconds=min_run,
    )


# ── 值对象 ───────────────────────────────────────────────────────────────


def test_frame_info_contrast() -> None:
    assert _frame(0.0, y_min=20.0, y_max=220.0).contrast == 200.0
    assert _frame(0.0, y_min=0.0, y_max=0.0).contrast == 0.0


def test_dead_window_duration_and_to_dict() -> None:
    window = DeadWindow(start=1.23456, end=4.0, kind="dark")
    assert window.duration == pytest.approx(4.0 - 1.23456)
    assert window.to_dict() == {
        "start": 1.235,
        "end": 4.0,
        "duration": 2.765,
        "kind": "dark",
    }
    inverted = DeadWindow(start=5.0, end=4.0)
    assert inverted.duration == 0.0
    assert inverted.kind == "mixed"


def test_low_info_samples_truthiness() -> None:
    assert bool(LowInfoSamples()) is False
    assert bool(LowInfoSamples(frames=(_frame(0.0),))) is True


# ── dark_ratio_in / flat_ratio_in（左闭右开 + 无帧 0.0）──────────────────


def test_dark_and_flat_ratio_in_half_open_interval() -> None:
    samples = LowInfoSamples(frames=(_dark(0.0), _flat(1.0), _frame(2.0)))
    assert samples.dark_ratio_in(0.0, 1.0, dark_threshold=DARK) == 1.0
    assert samples.dark_ratio_in(0.0, 2.0, dark_threshold=DARK) == 0.5
    assert samples.dark_ratio_in(2.0, 3.0, dark_threshold=DARK) == 0.0
    assert samples.dark_ratio_in(3.0, 5.0, dark_threshold=DARK) == 0.0
    assert samples.flat_ratio_in(1.0, 3.0, flat_threshold=FLAT) == 0.5
    assert samples.flat_ratio_in(0.0, 1.0, flat_threshold=FLAT) == 0.0
    assert samples.flat_ratio_in(9.0, 10.0, flat_threshold=FLAT) == 0.0


# ── dead_windows_in ──────────────────────────────────────────────────────


def test_dead_windows_run_ending_at_range_end() -> None:
    samples = LowInfoSamples(frames=(_dark(0.0), _dark(1.0), _dark(2.0)))
    assert _windows(samples, 0.0, 3.0) == (DeadWindow(start=0.0, end=3.0, kind="dark"),)


def test_dead_windows_kind_classification() -> None:
    flat_run = LowInfoSamples(frames=(_flat(0.0), _flat(1.0)))
    assert _windows(flat_run, 0.0, 2.0) == (DeadWindow(start=0.0, end=2.0, kind="flat"),)

    mixed_run = LowInfoSamples(frames=(_dark(0.0), _flat(1.0)))
    assert _windows(mixed_run, 0.0, 2.0) == (DeadWindow(start=0.0, end=2.0, kind="mixed"),)

    # 既暗又纯色：run_dark == run_points 优先判 dark
    black_run = LowInfoSamples(frames=(_black(0.0), _black(1.0)))
    assert _windows(black_run, 0.0, 2.0) == (DeadWindow(start=0.0, end=2.0, kind="dark"),)


def test_dead_windows_min_run_seconds_threshold() -> None:
    samples = LowInfoSamples(frames=(_frame(0.0), _dark(1.0), _frame(2.0), _frame(3.0)))
    assert _windows(samples, 0.0, 4.0, min_run=2.0) == ()
    single = _windows(samples, 0.0, 4.0, min_run=1.0)
    assert len(single) == 1
    assert single[0].start == 1.0
    assert single[0].kind == "dark"


def test_dead_windows_empty_range_returns_empty() -> None:
    samples = LowInfoSamples(frames=(_dark(0.0), _dark(1.0)))
    assert _windows(samples, 5.0, 6.0) == ()
    assert (
        LowInfoSamples().dead_windows_in(0.0, 10.0, dark_threshold=DARK, flat_threshold=FLAT) == ()
    )


def test_dead_windows_single_frame_kept_when_min_run_zero() -> None:
    samples = LowInfoSamples(frames=(_dark(0.0),))
    assert _windows(samples, 0.0, 1.0, min_run=0.0) == (
        DeadWindow(start=0.0, end=1.0, kind="dark"),
    )


def test_dead_windows_step_uses_median_gap() -> None:
    """采样间隔不均（0 / 1.05 / 2.0）⇒ 步长取间隔中位数 1.05。"""
    samples = LowInfoSamples(frames=(_dark(0.0), _dark(1.05), _dark(2.0)))
    windows = _windows(samples, 0.0, 3.0)
    assert len(windows) == 1
    assert windows[0].start == 0.0
    assert windows[0].end == pytest.approx(3.05)
    assert windows[0].kind == "dark"


def test_dead_windows_two_runs_separated_by_normal_frame() -> None:
    samples = LowInfoSamples(
        frames=(_dark(0.0), _dark(1.0), _frame(2.0), _flat(3.0), _flat(4.0), _frame(5.0))
    )
    windows = _windows(samples, 0.0, 6.0)
    assert len(windows) == 2
    assert [(w.start, w.kind) for w in windows] == [(0.0, "dark"), (3.0, "flat")]
    assert windows[0].end <= windows[1].start
    assert windows[0].duration >= 2.0


def test_dead_windows_run_terminated_by_normal_frame_start_and_kind() -> None:
    samples = LowInfoSamples(frames=(_dark(0.0), _dark(1.0), _dark(2.0), _frame(3.0)))
    windows = _windows(samples, 0.0, 4.0)
    assert windows == (DeadWindow(start=0.0, end=3.0, kind="dark"),)


def test_dead_windows_broken_by_normal_frame_end_is_exact() -> None:
    """被正常帧打断：``end = 末个 dead 帧时间 + step`` = 2.0 + 1.0 = 3.0（不是 4.0）。"""
    dark0 = FrameInfo(time=0.0, y_avg=0.0, y_min=0.0, y_max=200.0)
    dark1 = FrameInfo(time=1.0, y_avg=0.0, y_min=0.0, y_max=200.0)
    dark2 = FrameInfo(time=2.0, y_avg=0.0, y_min=0.0, y_max=200.0)
    normal = _frame(3.0, y_avg=200.0)
    samples = LowInfoSamples(frames=(dark0, dark1, dark2, normal))
    windows = _windows(samples, 0.0, 4.0)
    assert windows == (DeadWindow(start=0.0, end=3.0, kind="dark"),)
    assert windows[0].end != 4.0


def test_dead_windows_broken_by_uneven_gap_end_is_exact() -> None:
    """间隔不均（0/1/2/10）：步长取间隔中位数 1.0 ⇒ end = 2.0 + 1.0 = 3.0（不是 11.0）。"""
    frames = (
        _dark(0.0),
        _dark(1.0),
        _dark(2.0),
        _frame(10.0, y_avg=200.0),
    )
    samples = LowInfoSamples(frames=frames)
    windows = _windows(samples, 0.0, 11.0)
    assert windows == (DeadWindow(start=0.0, end=3.0, kind="dark"),)
    assert windows[0].end != 11.0


# ── dead_ratio_in ────────────────────────────────────────────────────────


def test_dead_ratio_in_wall_clock_ratio() -> None:
    frames = tuple(_dark(float(t)) if t >= 7 else _frame(float(t)) for t in range(10))
    samples = LowInfoSamples(frames=frames)
    ratio = samples.dead_ratio_in(
        0.0, 10.0, dark_threshold=DARK, flat_threshold=FLAT, min_run_seconds=1.0
    )
    assert ratio == pytest.approx(0.3)


def test_dead_ratio_in_caps_at_one() -> None:
    samples = LowInfoSamples(frames=(_dark(0.0),))
    ratio = samples.dead_ratio_in(
        0.0, 0.5, dark_threshold=DARK, flat_threshold=FLAT, min_run_seconds=0.0
    )
    assert ratio == 1.0


def test_dead_ratio_in_non_positive_duration_returns_zero() -> None:
    samples = LowInfoSamples(frames=(_dark(0.0), _dark(1.0)))
    assert samples.dead_ratio_in(5.0, 5.0, dark_threshold=DARK, flat_threshold=FLAT) == 0.0
    assert samples.dead_ratio_in(6.0, 4.0, dark_threshold=DARK, flat_threshold=FLAT) == 0.0


def test_dead_ratio_in_min_run_filters_flash() -> None:
    samples = LowInfoSamples(frames=(_frame(0.0), _dark(1.0), _frame(2.0), _frame(3.0)))
    ratio = samples.dead_ratio_in(
        0.0, 4.0, dark_threshold=DARK, flat_threshold=FLAT, min_run_seconds=2.0
    )
    assert ratio == 0.0


# ── _parse（ffmpeg metadata=print 文本）──────────────────────────────────


def test_parse_multi_frame_metadata_text() -> None:
    text = (
        "frame:0    pts:0       pts_time:0\n"
        "lavfi.signalstats.YMIN=16\n"
        "lavfi.signalstats.YLOW=16\n"
        "lavfi.signalstats.YAVG=16.0\n"
        "lavfi.signalstats.YHIGH=16\n"
        "lavfi.signalstats.YMAX=16\n"
        "frame:1    pts:25      pts_time:1\n"
        "lavfi.signalstats.YMIN=20\n"
        "lavfi.signalstats.YLOW=30\n"
        "lavfi.signalstats.YAVG=120.5\n"
        "lavfi.signalstats.YHIGH=200\n"
        "lavfi.signalstats.YMAX=235\n"
    )
    frames = _parse(text)
    assert frames == (
        FrameInfo(time=0.0, y_avg=16.0, y_min=16.0, y_max=16.0),
        FrameInfo(time=1.0, y_avg=120.5, y_min=20.0, y_max=235.0),
    )


def test_parse_skips_incomplete_frames_and_ignores_junk() -> None:
    text = (
        "junk line before\n"
        "frame:0    pts:0       pts_time:0\n"
        "lavfi.signalstats.YMIN=16\n"
        "lavfi.signalstats.YAVG=16.0\n"
        "frame:1    pts:25      pts_time:1\n"
        "lavfi.signalstats.YMIN=20\n"
        "lavfi.signalstats.YAVG=120.5\n"
        "lavfi.signalstats.YMAX=235\n"
    )
    assert _parse(text) == (FrameInfo(time=1.0, y_avg=120.5, y_min=20.0, y_max=235.0),)


def test_parse_without_any_frame_raises() -> None:
    with pytest.raises(LowInfoError, match="没有解析到任何"):
        _parse("")
    with pytest.raises(LowInfoError, match="没有解析到任何"):
        _parse("frame:0 pts:0 pts_time:0\nlavfi.signalstats.YAVG=16.0\n")


# ── measure_low_info / _ffmpeg_binary ────────────────────────────────────


def test_measure_low_info_rejects_non_positive_fps(tmp_path: Path) -> None:
    with pytest.raises(LowInfoError, match="采样帧率必须为正"):
        measure_low_info(tmp_path / "never-read.mp4", fps=0)
    with pytest.raises(LowInfoError, match="采样帧率必须为正"):
        measure_low_info(tmp_path / "never-read.mp4", fps=-1.0)


def test_ffmpeg_binary_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIVE_CLIP_FFMPEG", "/opt/custom/ffmpeg")
    assert _ffmpeg_binary() == "/opt/custom/ffmpeg"
    monkeypatch.delenv("LIVE_CLIP_FFMPEG")
    assert lowinfo._ffmpeg_binary() != "/opt/custom/ffmpeg"
