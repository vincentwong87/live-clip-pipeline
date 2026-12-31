"""封面定帧 1s：把封面卡**前置**到成片开头，原片整体后移。

逻辑来自已验证样片：``docs/research/evidence/064-kaipai-cover-gui-automation/freeze_frame.sh``
（产物 ``out_freezeframe/freeze_1s_run2.mp4``，用户认可）。本模块 = 那份脚本的 src 版，
**滤镜链不重写**，只是把 shell 脚本的变量搬成函数参数 + 常量。

与 :mod:`liveclip.burn`（ADR-014「封面烧首帧＝替换原片前 N 秒」）的区别：

- ``burn_cover``：**替换** —— 成片时长不变，前 1s 封面卡 + 原片开头的声音；
- 本模块：**前置** —— 成片 **+1s**：先是封面卡（3:4 封面上下用模糊背景延展成 9:16），
  然后原片从 0s 完整播（原音频整体后移 1s，定帧段默认静音）。

**风格全在下面这组常量里 —— 要改风格就改一个数字 / 一个分支**，不建配置层、不建策略类。
"""

from __future__ import annotations

import shutil
from pathlib import Path

from liveclip.core.ffmpeg import FfmpegError, run_ffmpeg

__all__ = [
    "FREEZE_AUDIO",
    "FREEZE_BLUR",
    "FREEZE_FIT",
    "FREEZE_PAD_COLOR",
    "FREEZE_SECONDS",
    "FreezeError",
    "freeze_frame_head",
]


# ── 定帧风格（改这里）────────────────────────────────────────────────
#: 定帧秒数：封面卡在成片开头停多久。``0`` = 关闭定帧（原片直出，等价不做这一步）
FREEZE_SECONDS = 1.0

#: 3:4 封面 → 9:16 画幅的摆法：
#:   ``"blur_pad"`` 上下用同一张封面的模糊放大图延展（默认，已跑通样片）
#:   ``"pad"``      上下留纯色内边距（颜色 = FREEZE_PAD_COLOR）
FREEZE_FIT = "blur_pad"
#: ``FREEZE_FIT="pad"`` 时的上下底色（ffmpeg 颜色名，如 ``"black"`` / ``"0x1a1a1a"``）
FREEZE_PAD_COLOR = "black"
#: ``FREEZE_FIT="blur_pad"`` 时背景模糊半径（boxblur luma_radius，越大越糊）
FREEZE_BLUR = 25

#: 定帧那 1s 的音频：
#:   ``"silence"`` 静音 —— 原音频整体后移 1s（默认，已跑通样片）
#:   其它值 = 音频文件路径 —— 定帧那 1s 垫这段 BGM（循环截 1s，原音频其后照常）
FREEZE_AUDIO = "silence"


class FreezeError(RuntimeError):
    """封面定帧失败。"""


def freeze_frame_head(
    raw: Path,
    cover: Path,
    out: Path,
    *,
    seconds: float = FREEZE_SECONDS,
    fit: str = FREEZE_FIT,
    pad_color: str = FREEZE_PAD_COLOR,
    blur: int = FREEZE_BLUR,
    audio: str = FREEZE_AUDIO,
    width: int = 1080,
    height: int = 1920,
    fps: int = 30,
    preset: str = "veryfast",
    crf: int = 20,
) -> Path:
    """在成片开头前置 ``seconds`` 秒封面定帧（封面 3:4 → 9:16 blur pad），返回 ``out``。

    :param raw: 原片（**只读，绝不覆盖** —— ``out`` 与它同路径直接报错）
    :param cover: 封面图（3:4 或任意比例；按 ``fit`` 方式摆进 9:16 画幅）
    :param out: 输出路径
    :param seconds: 定帧秒数。**``0`` 即关闭**（等价：原片原样拷到 ``out``）
    :param fit: ``"blur_pad"``（默认）| ``"pad"``（纯色内边距）
    :param pad_color: ``fit="pad"`` 的底色
    :param blur: ``fit="blur_pad"`` 的背景模糊半径
    :param audio: ``"silence"``（默认）| 音频文件路径（定帧段垫它）
    :raises FreezeError: 输入缺失 / ``fit`` 或 ``audio`` 不合法 / ffmpeg 失败 / 无产物
    """
    if not raw.exists():
        raise FreezeError(f"原片不存在：{raw}")
    if not cover.exists():
        raise FreezeError(f"封面图不存在：{cover}")
    if out.exists() and out.resolve() == raw.resolve():
        raise FreezeError(f"拒绝覆盖原片：{raw}")

    out.parent.mkdir(parents=True, exist_ok=True)

    # ── 关闭：seconds = 0 ⇒ 原片直出（不覆盖原片）──────────────────────
    if seconds <= 0:
        shutil.copyfile(raw, out)
        return out

    if fit not in ("blur_pad", "pad"):
        raise FreezeError(f"不认识的 fit={fit!r}（可选 blur_pad / pad）")

    delay_ms = round(seconds * 1000)
    bgm: Path | None = None
    if audio != "silence":
        bgm = Path(audio)
        if not bgm.exists():
            raise FreezeError(f"定帧段 BGM 不存在：{bgm}")

    # ── 滤镜链（照 freeze_frame.sh，只把数字换成变量）──────────────────
    # [0:v] = 封面（-loop 1 静态图 → seconds 秒视频）；[1:v] = 原片
    if fit == "blur_pad":
        bg = (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur={blur}:3,format=yuv420p[bg];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"format=yuv420p[fg];"
        )
    else:  # pad：上下纯色内边距
        bg = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"format=yuv420p[fg];"
            f"color=c={pad_color}:s={width}x{height}:r={fps}[bg];"
        )
    video = (
        f"{bg}"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setpts=PTS-STARTPTS,fps={fps},setsar=1[v0];"
        f"[1:v]scale={width}:{height},setsar=1,setpts=PTS-STARTPTS,fps={fps},"
        f"format=yuv420p[v1];"
        f"[v0][v1]concat=n=2:v=1:a=0[vout]"
    )

    if bgm is None:
        # 定帧段静音：原音频整体后移 seconds 秒（adelay=毫秒:all=1）
        audio_graph = f"[1:a]aresample=async=1,adelay={delay_ms}:all=1[aud]"
        bgm_input: list[str] = []
    else:
        # 定帧段垫 BGM：BGM 循环取前 seconds 秒 + 原音频（后移 seconds）混在一起
        audio_graph = (
            f"[2:a]atrim=duration={seconds},asetpts=PTS-STARTPTS,"
            f"aformat=sample_rates=44100:channel_layouts=stereo[bgm];"
            f"[1:a]aresample=async=1,aformat=sample_rates=44100:channel_layouts=stereo,"
            f"adelay={delay_ms}:all=1,volume=1[orig];"
            f"[bgm][orig]amix=inputs=2:duration=longest:normalize=0[aud]"
        )
        bgm_input = ["-stream_loop", "-1", "-i", str(bgm)]

    filter_complex = f"{video};{audio_graph}"

    args: list[str] = [
        "-y",
        "-loop",
        "1",
        "-framerate",
        str(fps),
        "-t",
        str(seconds),
        "-i",
        str(cover),
        "-i",
        str(raw),
        *bgm_input,
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
        "-map",
        "[aud]",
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
        "-movflags",
        "+faststart",
        "-shortest",
        str(out),
    ]

    try:
        run_ffmpeg(args, timeout=3600.0)
    except FfmpegError as exc:
        raise FreezeError(f"封面定帧失败：{exc}") from exc

    if not out.exists():
        raise FreezeError(f"封面定帧未产出文件：{out}")
    return out
