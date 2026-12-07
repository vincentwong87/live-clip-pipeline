"""媒体探测：时长、分辨率、音轨。

红线（spec §4.2 第 5 条）：用 PyAV 做媒体探测。理由：imageio-ffmpeg 不带 ffprobe，
PyAV 是官方文档指定的二选一方案之一，且只做探测不做剪辑（PyAV 不含 libass，
无法烧录字幕 —— 那是 spec §4.3 排除 PyAV 做剪辑的原因）。

节目标准依赖这里的三个字段：
- 环节 1：文件可完整解码 + 时长与平台显示一致（≤2s）
- 环节 3：无音轨 = 硬失败
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

__all__ = ["MediaInfo", "ProbeError", "probe"]


class ProbeError(RuntimeError):
    """媒体无法解码或缺少必要元数据。"""


@dataclass(frozen=True, slots=True)
class MediaInfo:
    """一次探测的结果。

    :param duration_seconds: 媒体时长（秒，float）
    :param width: 视频宽（px），无视频轨时为 0
    :param height: 视频高（px），无视频轨时为 0
    :param has_video: 是否存在视频轨
    :param has_audio: 是否存在音频轨
    :param fps: 平均帧率，无法确定时为 0.0
    :param video_codec: 视频编码名，无视频轨时为空串
    :param audio_codec: 音频编码名，无音频轨时为空串
    """

    duration_seconds: float
    width: int
    height: int
    has_video: bool
    has_audio: bool
    fps: float
    video_codec: str
    audio_codec: str

    @property
    def resolution(self) -> str:
        """形如 ``1920x1080``；无视频轨时返回空串。"""
        if not self.has_video:
            return ""
        return f"{self.width}x{self.height}"

    def to_dict(self) -> dict[str, object]:
        """可 JSON 序列化的字典，用于写进运行报告。"""
        return {
            "duration_seconds": round(self.duration_seconds, 3),
            "width": self.width,
            "height": self.height,
            "resolution": self.resolution,
            "has_video": self.has_video,
            "has_audio": self.has_audio,
            "fps": round(self.fps, 3),
            "video_codec": self.video_codec,
            "audio_codec": self.audio_codec,
        }


def probe(path: Path) -> MediaInfo:
    """探测媒体文件。

    :raises ProbeError: 文件不存在 / 无法打开 / 无法解码。
    """
    if not path.exists():
        raise ProbeError(f"文件不存在: {path}")

    try:
        import av
    except ImportError as exc:  # pragma: no cover - 依赖缺失属于环境错误
        raise ProbeError("PyAV 未安装，无法探测媒体；请用 `uv sync` 安装依赖") from exc

    try:
        with av.open(str(path)) as container:
            duration = _duration_seconds(container)
            video_stream = next(
                (s for s in container.streams if s.type == "video"),
                None,
            )
            audio_stream = next(
                (s for s in container.streams if s.type == "audio"),
                None,
            )
            width = int(getattr(video_stream, "width", 0) or 0) if video_stream else 0
            height = int(getattr(video_stream, "height", 0) or 0) if video_stream else 0
            fps = _average_fps(video_stream)
            video_codec = _codec_name(video_stream)
            audio_codec = _codec_name(audio_stream)
    except ProbeError:
        raise
    except Exception as exc:  # av 的异常类型随版本变动，统一收敛
        raise ProbeError(f"无法解码媒体 {path}: {exc}") from exc

    if duration <= 0:
        raise ProbeError(f"无法确定媒体时长（可能不是有效视频）: {path}")

    return MediaInfo(
        duration_seconds=duration,
        width=width,
        height=height,
        has_video=video_stream is not None,
        has_audio=audio_stream is not None,
        fps=fps,
        video_codec=video_codec,
        audio_codec=audio_codec,
    )


def _duration_seconds(container: object) -> float:
    """取容器时长，优先用 container.duration，其次回落到解码。"""
    raw = getattr(container, "duration", None)
    if raw:
        try:
            # PyAV 的 duration 单位是微秒
            return float(raw) / 1_000_000
        except (TypeError, ValueError):
            pass

    stream = next(
        (s for s in getattr(container, "streams", []) if getattr(s, "type", "") == "video"),
        None,
    )
    if (
        stream is not None
        and getattr(stream, "duration", None)
        and getattr(stream, "time_base", None)
    ):
        return float(stream.duration * stream.time_base)

    # 最后手段：完整解码一遍读帧
    return _decoded_duration(container)


def _decoded_duration(container: object) -> float:
    total = 0.0
    for packet in container.demux():  # type: ignore[attr-defined]
        for frame in packet.decode():
            total = max(total, float(frame.time or 0.0))
    return total


def _average_fps(stream: object | None) -> float:
    if stream is None:
        return 0.0
    rate = getattr(stream, "average_rate", None)
    if rate is None:
        return 0.0
    try:
        return float(rate)
    except (TypeError, ValueError):
        return 0.0


def _codec_name(stream: object | None) -> str:
    if stream is None:
        return ""
    name = getattr(stream, "codec_context", None)
    raw = getattr(name, "name", None) if name is not None else None
    return str(raw or "")
