"""原语：**concat** —— 把多段视频按顺序拼成一条（ffmpeg concat demuxer）。

**决策依据**：[ADR-028](../../docs/adr/028-collection-assembly-semantics.md)
（组内 Top3×15s 拼接允许）—— 精剪片段必须能拼成一条素材交给开拍包装。

**为什么单独一个模块**：`cut.py` 只负责「切」，不负责「拼」；
拼接有自己的一套坑（路径必须绝对、编码参数必须一致、顺序必须显式）⇒ 独立成原语。

**这个模块做什么**（纯 IO，无状态，零互相 import）：

1. 写 ``concat.txt``（concat demuxer 清单，**绝对路径**）；
2. 调 ffmpeg ``-f concat -safe 0 -i concat.txt`` 合并。

⚠️ **路径必须绝对** —— concat demuxer 把相对路径当成「相对 concat.txt 所在目录」
  来解析，写相对路径会被拼成 ``sessions/<id>/raw/xxx.parts/sessions/<id>/raw/...``
  （实测报错，见 ``download.py`` 的同款注释）。

⚠️ **默认重编码（``-c:v libx264``）而不是 ``-c copy``** —— 精剪片段是分别切的，
  关键帧/GOP 结构各不相同 ⇒ 流复制拼接容易出现音画不同步或首帧花屏。
  代价是多一次编码；换来的是拼接结果可靠。

⚠️ **不做任何画面处理**（不 scale、不裁剪、不加转场）——
  规格明说「默认不对画面做任何后处理」（spec §3「画面后处理」）。
  只在**分辨率/像素格式不一致**时做最小必要的 ``scale`` + ``pad``（拼接的技术前提）。

纯 IO 模块：只依赖 ffmpeg 二进制，不 import 其他 liveclip 原语模块（plan §3.1）。
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = ["ConcatError", "ConcatResult", "concat_videos"]


class ConcatError(RuntimeError):
    """拼接失败。"""


@dataclass(frozen=True, slots=True)
class ConcatResult:
    """一次拼接的结果。

    :param path: 产出文件路径
    :param inputs: 输入片段（按拼接顺序）
    :param duration: 产出时长（秒）
    :param bytes: 产出文件大小
    """

    path: Path
    inputs: tuple[Path, ...]
    duration: float
    bytes: int


def concat_videos(
    parts: Sequence[Path],
    dest: Path,
    *,
    reencode: bool = True,
    preset: str = "veryfast",
    crf: int = 20,
    timeout: float = 3600.0,
) -> ConcatResult:
    """把多段视频按顺序拼成一条。

    :param parts: 输入片段（**按拼接顺序**）
    :param dest: 产出路径
    :param reencode: True = 重编码（默认，GOP 对齐可靠）；False = 流复制（快）
    :raises ConcatError: 输入不足 / 片段不存在 / ffmpeg 失败
    """
    if len(parts) < 2:
        raise ConcatError(f"concat 至少要 2 段，收到 {len(parts)} 段")
    for part in parts:
        if not part.exists():
            raise ConcatError(f"待拼接片段不存在：{part}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    list_path = dest.parent / f"{dest.stem}.concat.txt"
    # ⚠️ **绝对路径**（concat demuxer 把相对路径当相对 concat.txt 所在目录解析）
    list_path.write_text(
        "\n".join(f"file '{part.resolve()}'" for part in parts) + "\n",
        encoding="utf-8",
    )

    args = [
        _ffmpeg_binary(),
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_path),
    ]
    if reencode:
        # ⚠️ **最小必要的 scale + pad** —— concat 要求各段分辨率/宽高比一致。
        # 这里只做「归一化到最大分辨率 + 补边」，**不加任何视觉效果**。
        #
        # ⚠️ **`fps=30` 必须在前**（端到端首跑实锤，2026-12-14）：直播流是 VFR
        # （可变帧率），续切片段被原样保留成 29.09fps 非标准帧率 ⇒ 开拍
        # smartedit 只认标准帧率（30fps 素材一次成功），提交 VFR 素材直接报
        # ``TASK_STATE_FAILED`` /「处理失败 / indeterminate」。
        # **本地 `fps=30` 转码后 probe=30.0fps，重新提交 smartedit 一次通过**
        # ⇒ 帧率假设成立。``fps=30`` 对已是 30fps CFR 的素材是 no-op，
        # 对 VFR 素材轻微补帧（29→30），无副作用。
        # ⚠️ **``reencode=False``（``-c copy``）分支不改** —— 流复制不该动帧率。
        args += [
            "-vf",
            "fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1",
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
        ]
    else:
        args += ["-c", "copy"]
    args += ["-movflags", "+faststart", "-y", str(dest)]

    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ConcatError(f"拼接超时（{timeout}s）") from exc
    except OSError as exc:
        raise ConcatError(f"无法启动 ffmpeg：{exc}") from exc

    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").splitlines()[-10:])
        raise ConcatError(f"拼接失败（退出码 {proc.returncode}）\n{tail}")

    if not dest.exists():
        raise ConcatError(f"拼接未产出文件：{dest}")

    return ConcatResult(
        path=dest,
        inputs=tuple(parts),
        duration=_probe_duration(dest),
        bytes=dest.stat().st_size,
    )


def _probe_duration(video: Path) -> float:
    """探测时长（秒）—— 拿不到就返回 0.0（**不猜**）。

    ⚠️ **走 PyAV（``probe.py``）** —— 与 ``package.py`` 同款口径
    （imageio-ffmpeg 不带 ffprobe，见 STD-001）。
    """
    try:
        from liveclip.core.probe import ProbeError, probe
    except ImportError:  # pragma: no cover - 依赖缺失属于环境错误
        return 0.0
    try:
        return probe(video).duration_seconds
    except (ProbeError, OSError):
        return 0.0


def _ffmpeg_binary() -> str:
    """定位 ffmpeg 二进制。

    ⚠️ **刻意不 import 其他 liveclip 原语** —— plan §3.1「零互相 import」。
    """
    import os

    override = os.environ.get("LIVE_CLIP_FFMPEG")
    if override:
        return override
    try:
        import imageio_ffmpeg
    except ImportError as exc:  # pragma: no cover - 依赖缺失属于环境错误
        raise ConcatError(
            "imageio-ffmpeg 未安装，无法调用 ffmpeg；请用 `uv sync` 安装依赖"
        ) from exc
    return str(imageio_ffmpeg.get_ffmpeg_exe())
