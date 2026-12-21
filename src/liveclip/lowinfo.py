"""低信息帧原语：黑场 / 纯色帧的占比测量（ADR-024 决策 3 的客观代理）。

**为什么需要它**：ADR-024 决策 1 的四信号里，「空镜」降级为「静止 + 低信息」。
「静止」由运动量原语（:class:`liveclip.preselect.MotionSamples`）给出，
但**运动量与低信息是正交的两个轴**：

- 白屏 / 黑屏**带噪点**时，帧间差分会把它算成「有运动」⇒ 静止判定失效 ⇒ 漏杀；
- 反过来，纯色但**完全不动**的帧，静止判定能抓到，但「低信息」语义更准。

⇒ 本模块单独兜住「亮度极低」与「对比度极低」两类，**与运动量互不替代**。

**怎么测**：ffmpeg 的 ``signalstats`` 滤镜给出每帧的 YMIN / YAVG / YMAX：

| 判据 | 含义 | 实测依据 |
|---|---|---|
| ``YAVG < dark_threshold`` | 画面**整体暗**（黑场 / 暗场） | 纯黑帧实测 YAVG=16 |
| ``YMAX - YMIN < flat_threshold`` | 画面**没有明暗层次**（纯色 / 纯色+微噪点） | 纯色帧实测 YMAX=YMIN |

⚠️ **本模块只给原值，不做判定** —— 阈值是业务判据，属于
:mod:`liveclip.prescreen` 与 ``config.toml`` 的事（STD-004 §2）。
本模块的职责只有两个：**测量**与**聚合**。

纯计算模块：只收裸对象与数值，不 import 其他 liveclip 模块（plan §3.1）。
"""

from __future__ import annotations

import itertools
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "DeadWindow",
    "FrameInfo",
    "LowInfoError",
    "LowInfoSamples",
    "measure_low_info",
]


class LowInfoError(RuntimeError):
    """低信息测量失败（ffmpeg 执行失败或输出无法解析）。"""


@dataclass(frozen=True, slots=True)
class FrameInfo:
    """一帧的亮度原值。

    :param time: 帧在视频里的时间（秒）
    :param y_avg: 平均亮度（``YAVG``，0–255）
    :param y_min: 最小亮度（``YMIN``）
    :param y_max: 最大亮度（``YMAX``）
    """

    time: float
    y_avg: float
    y_min: float
    y_max: float

    @property
    def contrast(self) -> float:
        """明暗层次 = ``YMAX - YMIN``。越小越「纯色」。"""
        return self.y_max - self.y_min


@dataclass(frozen=True, slots=True)
class DeadWindow:
    """一段**连续的低信息画面**。

    :param start: 起始秒
    :param end: 结束秒
    :param kind: ``"dark"`` / ``"flat"`` / ``"mixed"`` —— 该窗口的主导形态
    """

    start: float
    end: float
    kind: str = "mixed"

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def to_dict(self) -> dict[str, object]:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "duration": round(self.duration, 3),
            "kind": self.kind,
        }


@dataclass(frozen=True, slots=True)
class LowInfoSamples:
    """全场低信息采样序列。

    :param frames: 各采样帧的原值，按时间升序
    """

    frames: tuple[FrameInfo, ...] = field(default_factory=tuple)

    def __bool__(self) -> bool:
        return bool(self.frames)

    def dark_ratio_in(
        self,
        start: float,
        end: float,
        *,
        dark_threshold: float,
    ) -> float:
        """``[start, end)`` 内「暗帧」占比（0–1）。

        暗帧 = ``YAVG < dark_threshold``。

        ⚠️ **按采样点计，不按墙钟时长计** —— 与
        :meth:`liveclip.preselect.MotionSamples.static_seconds_in` 同一约定：
        采样步长由调用方决定，这里数的是「落在区间内的暗采样点数占比」。
        """
        picked = self._in(start, end)
        if not picked:
            return 0.0
        dark = sum(1 for f in picked if f.y_avg < dark_threshold)
        return dark / len(picked)

    def flat_ratio_in(
        self,
        start: float,
        end: float,
        *,
        flat_threshold: float,
    ) -> float:
        """``[start, end)`` 内「纯色帧」占比（0–1）。

        纯色帧 = ``YMAX - YMIN < flat_threshold``。
        """
        picked = self._in(start, end)
        if not picked:
            return 0.0
        flat = sum(1 for f in picked if f.contrast < flat_threshold)
        return flat / len(picked)

    def dead_windows_in(
        self,
        start: float,
        end: float,
        *,
        dark_threshold: float,
        flat_threshold: float,
        min_run_seconds: float = 1.0,
    ) -> tuple[DeadWindow, ...]:
        """``[start, end)`` 内的**连续低信息区间**。

        「低信息」= 暗帧 **或** 纯色帧（取并集 —— 一帧可以两者都是）。

        ⚠️ **为什么算「连续区间」而不只是数采样点**：判据是「整段废掉」，
        而「1 帧黑闪」与「40s 连续黑屏」在采样点计数上都可能只差几个点，
        但对下游的意义天差地别。**连续区间能同时给出「占比」与「位置」** ——
        位置是「误杀可发现」的关键（人工要看到**哪里**废了）。

        :param min_run_seconds: 连续时长的下界（秒）。短于此的孤立黑闪不算。
        """
        picked = self._in(start, end)
        if not picked:
            return ()

        step = self._step(picked)
        windows: list[DeadWindow] = []
        run_start: float | None = None
        # 最后一个 dead 帧的 time —— 窗口右端统一按 `run_last_time + step` 算。
        # ⚠️ 不能传打断帧的 time（那已是末个 dead 帧 + step，再加一个 step 会多算一段）。
        run_last_time: float | None = None
        run_points = 0
        run_dark = 0
        run_flat = 0

        def close() -> None:
            nonlocal run_start, run_last_time, run_points, run_dark, run_flat
            if run_start is None or run_last_time is None:
                return
            if run_points * step >= min_run_seconds:
                if run_dark == run_points:
                    kind = "dark"
                elif run_flat == run_points:
                    kind = "flat"
                else:
                    kind = "mixed"
                windows.append(DeadWindow(start=run_start, end=run_last_time + step, kind=kind))
            run_start = None
            run_last_time = None
            run_points = 0
            run_dark = 0
            run_flat = 0

        for frame in picked:
            is_dark = frame.y_avg < dark_threshold
            is_flat = frame.contrast < flat_threshold
            if is_dark or is_flat:
                if run_start is None:
                    run_start = frame.time
                run_last_time = frame.time
                run_points += 1
                run_dark += 1 if is_dark else 0
                run_flat += 1 if is_flat else 0
            else:
                close()
        close()

        return tuple(windows)

    def dead_ratio_in(
        self,
        start: float,
        end: float,
        *,
        dark_threshold: float,
        flat_threshold: float,
        min_run_seconds: float = 1.0,
    ) -> float:
        """``[start, end)`` 内「连续低信息画面」的时长占比（0–1）。

        ⚠️ **按连续区间的墙钟时长算**，不是按采样点计数 ——
        与 :meth:`liveclip.preselect.MotionSamples.static_seconds_in` 同一约定。
        """
        duration = max(end - start, 0.0)
        if duration <= 0:
            return 0.0
        windows = self.dead_windows_in(
            start,
            end,
            dark_threshold=dark_threshold,
            flat_threshold=flat_threshold,
            min_run_seconds=min_run_seconds,
        )
        dead = sum(min(w.duration, duration) for w in windows)
        return min(1.0, dead / duration)

    def _step(self, picked: Sequence[FrameInfo]) -> float:
        """采样步长（相邻点间隔的中位数，容忍个别抖动）。"""
        if len(picked) < 2:
            return 1.0
        gaps = sorted(b.time - a.time for a, b in itertools.pairwise(picked))
        return gaps[len(gaps) // 2] or 1.0

    def _in(self, start: float, end: float) -> list[FrameInfo]:
        return [f for f in self.frames if start <= f.time < end]


_PTS_RE = re.compile(r"pts_time:([0-9.]+)")
_YAVG_RE = re.compile(r"lavfi\.signalstats\.YAVG=([0-9.]+)")
_YMIN_RE = re.compile(r"lavfi\.signalstats\.YMIN=([0-9.]+)")
_YMAX_RE = re.compile(r"lavfi\.signalstats\.YMAX=([0-9.]+)")


def measure_low_info(
    video: Path,
    *,
    fps: float = 1.0,
    scale_width: int = 320,
    timeout: float = 3600.0,
) -> LowInfoSamples:
    """测量整场视频的低信息采样。

    走 ffmpeg 的 ``signalstats``：一次扫描拿到全部帧的亮度统计。

    ⚠️ **降采样到 ``scale_width``** —— ``signalstats`` 的统计量在原分辨率下
    与缩放后不一致（缩放会做插值 averaging，影响 YMIN/YMAX 的极值）。
    固定宽度 ⇒ 不同视频可比。

    :param video: 回放文件
    :param fps: 采样帧率。1.0 = 每秒一帧
    :param scale_width: 缩放后的宽度（高度按比例）
    :param timeout: ffmpeg 超时秒数
    :raises LowInfoError: ffmpeg 执行失败或输出无法解析
    """
    if fps <= 0:
        raise LowInfoError(f"采样帧率必须为正：{fps}")

    args = [
        _ffmpeg_binary(),
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(video),
        "-vf",
        f"fps={fps},scale={scale_width}:-2,signalstats,metadata=print:file=-",
        "-an",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise LowInfoError("ffmpeg 低信息测量超时") from exc
    except OSError as exc:
        raise LowInfoError(f"无法启动 ffmpeg: {exc}") from exc

    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").splitlines()[-10:])
        raise LowInfoError(f"ffmpeg 低信息测量失败（退出码 {proc.returncode}）\n{tail}")

    return LowInfoSamples(frames=_parse(proc.stdout or ""))


def _parse(text: str) -> tuple[FrameInfo, ...]:
    """解析 ``metadata=print`` 输出。

    格式是每帧一块：``frame:N pts:P pts_time:T`` 后跟若干 ``signalstats.*``。
    """
    frames: list[FrameInfo] = []
    current_time: float | None = None
    y_avg: float | None = None
    y_min: float | None = None
    y_max: float | None = None

    def flush() -> None:
        nonlocal current_time, y_avg, y_min, y_max
        if current_time is not None and None not in (y_avg, y_min, y_max):
            frames.append(
                FrameInfo(
                    time=current_time,
                    y_avg=float(y_avg),  # type: ignore[arg-type]
                    y_min=float(y_min),  # type: ignore[arg-type]
                    y_max=float(y_max),  # type: ignore[arg-type]
                )
            )
        current_time = None
        y_avg = y_min = y_max = None

    for line in text.splitlines():
        pts_match = _PTS_RE.search(line)
        if pts_match:
            flush()
            current_time = float(pts_match.group(1))
            continue
        if current_time is None:
            continue
        for pattern, setter in (
            (_YAVG_RE, "avg"),
            (_YMIN_RE, "min"),
            (_YMAX_RE, "max"),
        ):
            match = pattern.search(line)
            if match:
                value = float(match.group(1))
                if setter == "avg":
                    y_avg = value
                elif setter == "min":
                    y_min = value
                else:
                    y_max = value
                break

    flush()

    if not frames:
        raise LowInfoError("ffmpeg 输出里没有解析到任何低信息采样")
    return tuple(frames)


def _ffmpeg_binary() -> str:
    """定位 ffmpeg 二进制。

    **刻意不 import ``liveclip.ffmpeg``** —— plan §3.1 规定原语层
    「纯计算 / IO，无状态，**零互相 import**」。
    """
    import os

    override = os.environ.get("LIVE_CLIP_FFMPEG")
    if override:
        return override
    try:
        import imageio_ffmpeg
    except ImportError as exc:  # pragma: no cover - 依赖缺失属于环境错误
        raise LowInfoError(
            "imageio-ffmpeg 未安装，无法调用 ffmpeg；请用 `uv sync` 安装依赖"
        ) from exc
    return str(imageio_ffmpeg.get_ffmpeg_exe())
