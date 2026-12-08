"""ffmpeg 二进制定位与调用。

红线（spec §4.2 第 5 条）：视频处理统一用 `imageio-ffmpeg` 提供的二进制，
不依赖系统 ffmpeg。理由：免 sudo、`uv.lock` 锁版本、含 libass（字幕烧录必需）、
CI runner 无需预装。

短板：imageio-ffmpeg 不带 ffprobe，媒体探测走 PyAV（见 `probe.py`）。
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

__all__ = [
    "FfmpegError",
    "ffmpeg_binary",
    "ffmpeg_version",
    "run_ffmpeg",
]


class FfmpegError(RuntimeError):
    """ffmpeg 执行失败。

    注意：调用方按 spec §3.2 分级处理 —— 只读环节的网络/环境类错误最多重试 1 次，
    「不可解释失败」立即停不猜。本异常不携带重试语义，由调用方决定。
    """


@lru_cache(maxsize=1)
def ffmpeg_binary() -> str:
    """返回 imageio-ffmpeg 自带 ffmpeg 的绝对路径。

    先看环境变量 ``LIVE_CLIP_FFMPEG``：CI 里可以显式覆盖（例如用 runner 预装版本），
    但默认路径永远是 imageio-ffmpeg。
    """
    override = shutil.which("LIVE_CLIP_FFMPEG") or _env_path("LIVE_CLIP_FFMPEG")
    if override:
        return override

    try:
        import imageio_ffmpeg
    except ImportError as exc:  # pragma: no cover - 依赖缺失属于环境错误
        raise FfmpegError(
            "imageio-ffmpeg 未安装，无法定位 ffmpeg 二进制；请用 `uv sync` 安装依赖"
        ) from exc

    return str(imageio_ffmpeg.get_ffmpeg_exe())


def _env_path(name: str) -> str | None:
    import os

    value = os.environ.get(name)
    return value if value else None


@lru_cache(maxsize=1)
def ffmpeg_version() -> str:
    """返回 ffmpeg 版本首行，用于运行报告与 CI 日志。

    探测失败不抛异常：版本只作记录用途，不该让流水线因「查不到版本号」而停摆。
    """
    try:
        proc = subprocess.run(
            [ffmpeg_binary(), "-version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    first = (proc.stdout or proc.stderr or "").splitlines()
    return first[0].strip() if first else "unknown"


def run_ffmpeg(
    args: Sequence[str],
    *,
    timeout: float = 3600.0,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """执行一条 ffmpeg 命令。

    :param args: ffmpeg 参数（不含可执行文件本身）
    :param timeout: 超时秒数。超长视频处理必须设上限，避免挂死占满 CI runner。
    :param check: 为 True 时非零退出码抛 :class:`FfmpegError`。
    """
    cmd = [ffmpeg_binary(), "-hide_banner", "-nostdin", *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise FfmpegError(f"ffmpeg 执行超时（{timeout}s）: {' '.join(args[:6])}...") from exc
    except OSError as exc:
        raise FfmpegError(f"无法启动 ffmpeg: {exc}") from exc

    if check and proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").splitlines()[-15:])
        raise FfmpegError(f"ffmpeg 退出码 {proc.returncode}\n{tail}")
    return proc


def probe_with_ffmpeg(path: Path) -> dict[str, str]:
    """用 ``ffmpeg -i`` 解析媒体基本信息（降级路径）。

    主路径是 PyAV（``probe.py``）；此函数用于 PyAV 不可用时兜底，
    刻意**不做**容器格式推断，只回传 ffmpeg 明文输出里可确认的字段。
    """
    proc = run_ffmpeg(["-i", str(path)], check=False)
    return {"raw": (proc.stderr or "").strip()}
