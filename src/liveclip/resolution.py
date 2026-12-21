"""分辨率采样原语：逐关键帧测源视频的分辨率（ADR-024 / 2.1 B-1）。

**为什么需要它**：直播回放是 HLS ABR —— 网络波动会让源 mp4 内部分辨率跳变
（实测 2026-12-17 场次 ``7719888801599179541``：960×1920 ↔ 640×1280 ↔ 432×864
↔ 320×640）。``cut_range`` 只做偶数化、**不统一分辨率** ⇒ 低分辨率切片进开拍
smartedit 会被拉变形（smartedit 对非标准输入输出乱跳）。

**判据方向（02 定）**：不拉伸（拉伸效果差）—— 改为**预筛阶段剔除低分辨率片段**。
本模块只给**原值**（每个关键帧的 ``time / width / height``），
「主流分辨率 / 段分辨率 / 是否淘汰」是业务判据，属于
:mod:`liveclip.prescreen` 与 ``config.toml`` 的事（STD-004 §2）。

纯 IO 模块（照 :mod:`liveclip.lowinfo` 风格）：只收裸 ``Path``，
不 import 其他 liveclip 模块，零模型调用、零付费。

**采样方式**：PyAV（``import av``，同 :mod:`liveclip.core.probe`）打开源 mp4，
逐**关键帧**（``packet.is_keyframe``）解出第一帧，记录 ``(time, width, height)``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "ResolutionError",
    "ResolutionSamples",
    "measure_resolution",
]


class ResolutionError(RuntimeError):
    """分辨率采样失败（文件无法打开 / 无视频轨 / 解码失败）。"""


@dataclass(frozen=True, slots=True)
class ResolutionSamples:
    """全场分辨率采样序列（**逐关键帧**，按时间升序）。

    :param times: 各关键帧的时间（秒）
    :param widths: 各关键帧解出第一帧的宽（px）
    :param heights: 各关键帧解出第一帧的高（px）

    ⚠️ 三个序列**等长**、一一对应。
    """

    times: tuple[float, ...] = field(default_factory=tuple)
    widths: tuple[int, ...] = field(default_factory=tuple)
    heights: tuple[int, ...] = field(default_factory=tuple)

    def __bool__(self) -> bool:
        return bool(self.times)

    def __len__(self) -> int:
        return len(self.times)


def measure_resolution(source: Path) -> ResolutionSamples:
    """逐关键帧测量源视频的分辨率。

    只解**关键帧**（``packet.is_keyframe``）的第一帧 —— 关键帧是完整帧，
    其宽高就是该时间点的画面分辨率；非关键帧（P/B 帧）不参与采样。

    :param source: 回放文件
    :raises ResolutionError: 文件不存在 / PyAV 未安装 / 无视频轨 / 解码失败
    """
    if not source.exists():
        raise ResolutionError(f"文件不存在: {source}")

    try:
        import av
    except ImportError as exc:  # pragma: no cover - 依赖缺失属于环境错误
        raise ResolutionError("PyAV 未安装，无法采样分辨率；请用 `uv sync` 安装依赖") from exc

    times: list[float] = []
    widths: list[int] = []
    heights: list[int] = []

    try:
        with av.open(str(source)) as container:
            stream = next(
                (s for s in container.streams if getattr(s, "type", "") == "video"),
                None,
            )
            if stream is None:
                raise ResolutionError(f"没有视频轨，无法采样分辨率：{source}")
            time_base = float(getattr(stream, "time_base", 0) or 0) or 1.0
            for packet in container.demux(stream):
                if not getattr(packet, "size", 0) or not getattr(packet, "is_keyframe", False):
                    continue
                frames = list(packet.decode())
                if not frames:
                    continue
                frame = frames[0]
                pts = getattr(packet, "pts", None)
                if pts is not None:
                    moment = float(pts) * time_base
                else:
                    moment = float(getattr(frame, "time", 0.0) or 0.0)
                times.append(moment)
                widths.append(int(getattr(frame, "width", 0) or 0))
                heights.append(int(getattr(frame, "height", 0) or 0))
    except ResolutionError:
        raise
    except Exception as exc:  # av 的异常类型随版本变动，统一收敛
        raise ResolutionError(f"无法解码媒体 {source}: {exc}") from exc

    if not times:
        raise ResolutionError(f"未能从视频中解出任何关键帧：{source}")

    # 按时间升序（demux 正常已升序，容错个别乱序）
    ordered = sorted(zip(times, widths, heights, strict=True), key=lambda row: row[0])
    return ResolutionSamples(
        times=tuple(row[0] for row in ordered),
        widths=tuple(row[1] for row in ordered),
        heights=tuple(row[2] for row in ordered),
    )
