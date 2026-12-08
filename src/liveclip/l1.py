"""L1 视听代理指标 —— **只落原值，不算加权分**。

ADR-002 决策 1：

| 层 | 何时算 | 指标 | 依赖 |
|---|---|---|---|
| L1 视听代理 | Step 1 | 片段时长、语音活跃占比、镜头切换密度、匹配置信度 | 全部 ffmpeg / 已有匹配结果，零新依赖 |
| L2 内容 | Step 2 | 语速、关键词命中、有效信息密度、首句钩子 | 转写结果 |

**L1 指标原值落盘，权重不进原值文件** —— 改权重时只需重算，不必重跑转写与匹配。
事实与判断分离。

**Step 1 只落 L1，不产出综合分，不做任何基于分数的取舍**（ADR-002 决策 1）。

「镜头切换密度」在直播固定机位下**天然接近 0** —— ADR-011 实测
``select='gt(scene,θ)'`` 阈值 0.3 检出 0 个切换点。因此本模块把它落为原值，
但**不作为判定依据**，只作为报告里的背景信息。

纯计算模块：不写文件、不调模型。
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "L1Error",
    "L1Metrics",
    "audio_active_ratio",
    "collect_l1_metrics",
    "shot_change_density",
]


class L1Error(RuntimeError):
    """L1 指标采集失败。"""


def _ffmpeg_binary() -> str:
    """定位 ffmpeg 二进制。

    **刻意不 import ``liveclip.ffmpeg``** —— plan §3.1 规定原语层
    「纯计算 / IO，无状态，**零互相 import**」。原语层直接依赖第三方库
    （同 ``probe.py`` 依赖 PyAV 的做法）。
    """
    import os

    override = os.environ.get("LIVE_CLIP_FFMPEG")
    if override:
        return override
    try:
        import imageio_ffmpeg
    except ImportError as exc:  # pragma: no cover - 依赖缺失属于环境错误
        raise L1Error("imageio-ffmpeg 未安装，无法调用 ffmpeg；请用 `uv sync` 安装依赖") from exc
    return str(imageio_ffmpeg.get_ffmpeg_exe())


def _run_ffmpeg(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """执行一条 ffmpeg 命令，失败不抛（调用方按 stderr 内容判断）。"""
    cmd = [_ffmpeg_binary(), "-hide_banner", "-nostdin", *args]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=900, check=False)
    except subprocess.TimeoutExpired as exc:
        raise L1Error("ffmpeg 执行超时") from exc
    except OSError as exc:
        raise L1Error(f"无法启动 ffmpeg: {exc}") from exc


@dataclass(frozen=True, slots=True)
class L1Metrics:
    """一个片段的 L1 原值。

    :param duration_seconds: 片段时长
    :param audio_active_ratio: 语音活跃占比（0–1）。无音轨时为 None
    :param shot_change_density: 镜头切换密度（次/分钟）。直播固定机位下接近 0
    :param mean_motion: 段内平均帧间运动量（0–1，归一化）
    :param max_motion: 段内最大帧间运动量
    """

    duration_seconds: float
    audio_active_ratio: float | None
    shot_change_density: float | None
    mean_motion: float
    max_motion: float

    def to_dict(self) -> dict[str, object]:
        """可 JSON 序列化的原值。**不含任何加权分**（ADR-002 决策 1）。"""
        return {
            "duration_seconds": round(self.duration_seconds, 3),
            "audio_active_ratio": (
                round(self.audio_active_ratio, 4) if self.audio_active_ratio is not None else None
            ),
            "shot_change_density": (
                round(self.shot_change_density, 4) if self.shot_change_density is not None else None
            ),
            "mean_motion": round(self.mean_motion, 6),
            "max_motion": round(self.max_motion, 6),
        }


def audio_active_ratio(path: Path, *, start: float, end: float) -> float | None:
    """语音活跃占比 —— 用 ``silencedetect`` 统计非静音时长。

    返回 0–1。无音轨返回 ``None``（不是 0 —— 0 表示"确认全程静音"，
    两者含义不同）。

    **阈值 ``-32dB`` 固定在代码里**：它是 ffmpeg 的静音检测参数，不是业务判据。
    业务判据（"多少算话多"）在 Step 2 的闸门里，由 config 外置。

    :raises L1Error: ffmpeg 执行失败
    """
    duration = max(end - start, 0.0)
    if duration <= 0:
        return None

    try:
        proc = _run_ffmpeg(
            [
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{duration:.3f}",
                "-i",
                str(path),
                "-af",
                "silencedetect=noise=-32dB:d=0.35",
                "-f",
                "null",
                "-",
            ]
        )
    except Exception as exc:
        raise L1Error(f"静音检测失败 {path}: {exc}") from exc

    stderr = proc.stderr or ""
    if "Stream #0:0: Audio" not in stderr and "Audio:" not in stderr:
        return None

    silent = 0.0
    for line in stderr.splitlines():
        if "silence_duration:" in line:
            try:
                silent += float(line.split("silence_duration:")[1].strip())
            except (IndexError, ValueError):
                continue
    ratio = 1.0 - min(silent, duration) / duration
    return max(0.0, min(1.0, ratio))


def shot_change_density(path: Path, *, start: float, end: float) -> float | None:
    """镜头切换密度（次/分钟）。

    用 ``select='gt(scene,0.3)'`` 统计场景切换点 —— **阈值 0.3 是 ffmpeg 场景检测的
    常规默认值**，不是业务阈值。

    直播固定机位下这个值天然接近 0（ADR-011 实测：前 5 分钟 0 个切换点）。
    落盘它是为了背景信息，**不作判定依据**。

    :raises L1Error: ffmpeg 执行失败
    """
    duration = max(end - start, 0.0)
    if duration <= 0:
        return None

    try:
        proc = _run_ffmpeg(
            [
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{duration:.3f}",
                "-i",
                str(path),
                "-vf",
                "select='gt(scene,0.3)',metadata=print:file=-",
                "-an",
                "-f",
                "null",
                "-",
            ]
        )
    except Exception as exc:
        raise L1Error(f"场景检测失败 {path}: {exc}") from exc

    count = (proc.stdout or "").count("lavfi.scene_score")
    return count / (duration / 60.0)


def collect_l1_metrics(
    path: Path,
    *,
    start: float,
    end: float,
    motions: Sequence[float] = (),
) -> L1Metrics:
    """采集一个片段的 L1 原值。

    :param path: 回放文件
    :param start: 片段起始秒
    :param end: 片段结束秒
    :param motions: 该片段内的帧间运动量序列（来自 ``gap.py``）
    """
    duration = max(end - start, 0.0)

    if motions:
        mean_motion = sum(motions) / len(motions)
        max_motion = max(motions)
    else:
        mean_motion = 0.0
        max_motion = 0.0

    return L1Metrics(
        duration_seconds=duration,
        audio_active_ratio=audio_active_ratio(path, start=start, end=end),
        shot_change_density=shot_change_density(path, start=start, end=end),
        mean_motion=mean_motion,
        max_motion=max_motion,
    )
