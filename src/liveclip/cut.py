"""切片落盘：按起止时间精确切（plan §6.3）。

**主流程终点 —— 到这一步就该能出可用切片，款号字段为空。**
（plan §6.3 原话；spec §3.3 环节 2：匹配关闭或整体失败时款号为空不算失败）

三种落点（plan §6.3 / ADR-008 决策 3）：

| 情况 | 落点 |
|---|---|
| 已确认款 | ``clips/<id>/<sku>/`` |
| 待确认（只有候选、无确定款） | ``clips/<id>/_pending/<起>-<止>/`` |
| 缺口（空档期） | ``unmatched/<id>/`` |

**目录即状态机**（spec §2.4、STD-003 §1）：目录位置就是状态，不另存状态字段。

纯计算模块：只收裸 ``Path`` 与数值，不 import 其他 liveclip 模块。
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "CutError",
    "CutResult",
    "cut_clip",
    "cut_range",
]


#: hybrid seek 的前置缓冲（秒）—— 粗跳时提前多少秒喂给解码器，再 output seeking 裁掉
_SEEK_BUFFER_SECONDS = 1.0


class CutError(RuntimeError):
    """切片失败。"""


@dataclass(frozen=True, slots=True)
class CutResult:
    """一次切片的结果。

    :param path: 产出文件路径
    :param start: 起始秒
    :param end: 结束秒
    :param duration: 实际时长（秒）
    :param bytes: 文件大小
    """

    path: Path
    start: float
    end: float
    duration: float
    bytes: int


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
        raise CutError("imageio-ffmpeg 未安装，无法调用 ffmpeg；请用 `uv sync` 安装依赖") from exc
    return str(imageio_ffmpeg.get_ffmpeg_exe())


def cut_range(
    source: Path,
    dest: Path,
    *,
    start: float,
    end: float,
    reencode: bool = True,
    preset: str = "veryfast",
    crf: int = 20,
    audio_codec: str = "aac",
    timeout: float = 3600.0,
) -> CutResult:
    """按 ``[start, end)`` 精确切一段视频。

    **重编码 vs 流复制**：流复制（``-c copy``）快但切点只能落在关键帧上，
    与 ``segments/*.json`` 里的起止时间对不上 —— 环节 3 的判据要求
    「每款片段起止落在回放时间轴内」，所以默认重编码（切点精确）。
    流复制只用于已经对齐关键帧的场景。

    :param source: 源回放
    :param dest: 产出路径
    :param start: 起始秒
    :param end: 结束秒
    :param reencode: True = 重编码（切点精确）；False = 流复制（快但切点受关键帧限制）
    :raises CutError: 区间非法 / ffmpeg 执行失败
    """
    if end <= start:
        raise CutError(f"切片区间非法: [{start}, {end})")
    if not source.exists():
        raise CutError(f"源文件不存在: {source}")

    dest.parent.mkdir(parents=True, exist_ok=True)

    # ⚠️ **hybrid seek（2026-12-19 实测，prompt-03-dense-fix-and-cut-duration）**：
    # 源是 ts 拼接直播流、容器 PTS 在分片边界有台阶。纯 input seeking
    # （``-ss`` 在 ``-i`` 前）会把**视频**解码起点落到更早关键帧且不丢弃
    # 负 PTS 旧帧 ⇒ 视频时长放大（实测 [385.931, 399.779) 13.85s → 34.13s /
    # 1018 帧 vs 415），音频却正确；纯 output seeking 时长正确但要从头解码
    # （2280s 处单段 57.9s，不可接受）。
    # ⇒ 先 input seeking 粗跳到 ``start - 缓冲``，再用 output seeking ``-ss 缓冲``
    # 精裁 + ``-t`` 定时长：实测 buf=0.5/1.0/2.0 均把时长拉回期望（13.867s），
    # 耗时与 input seeking 同量级（0.44–2.3s），音频解码 md5 与 output seeking
    # 完全一致。取证见 data/spike/cut-duration/FINDINGS.md。
    lead = max(0.0, start - _SEEK_BUFFER_SECONDS)
    skip = min(_SEEK_BUFFER_SECONDS, start)
    args = [
        "-ss",
        f"{lead:.3f}",
        "-i",
        str(source),
        "-ss",
        f"{skip:.3f}",
        "-t",
        f"{end - start:.3f}",
    ]
    if reencode:
        # ⚠️ **统一 CFR 30fps + 归一化像素宽高比**（2026-12-17 真跑实锤）——
        # 源直播流是 VFR（实测单段切出来 15.14 / 21.69 / 23.69 fps，tbn 76899375），
        # 不同片段 fps/timebase 不一致时，``concat.py`` 的 concat demuxer 会按
        # 首段时间基错算后续片段偏移 ⇒ 出现巨量时间戳空洞，``fps=30`` 滤镜
        # 只能不停补重复帧：实测 17.8s+23.4s 两段被编码成 15 分钟 / 700MB+（未收敛）。
        # 在**切出来的第一现场**就统一成标准 30fps CFR（与 concat.py 的 fps=30 同款
        # 滤镜链），后续任何拼接都不会再遇到混合帧率/时基。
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
            audio_codec,
            "-b:a",
            "128k",
        ]
    else:
        args += ["-c", "copy"]
    args += ["-movflags", "+faststart", "-y", str(dest)]

    cmd = [_ffmpeg_binary(), "-hide_banner", "-nostdin", "-loglevel", "error", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise CutError(f"切片超时（{timeout}s）: [{start}, {end})") from exc
    except OSError as exc:
        raise CutError(f"无法启动 ffmpeg: {exc}") from exc

    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").splitlines()[-10:])
        raise CutError(f"切片失败（退出码 {proc.returncode}）[{start}, {end})\n{tail}")

    if not dest.exists():
        raise CutError(f"切片未产出文件: {dest}")

    return CutResult(
        path=dest,
        start=start,
        end=end,
        duration=end - start,
        bytes=dest.stat().st_size,
    )


def cut_clip(
    source: Path,
    dest_dir: Path,
    *,
    start: float,
    end: float,
    filename: str,
    **kwargs: object,
) -> CutResult:
    """切一段并放进目标目录，文件名固定。

    :param filename: 产出文件名（不含扩展名）
    """
    dest = dest_dir / f"{filename}.mp4"
    return cut_range(source, dest, start=start, end=end, **kwargs)  # type: ignore[arg-type]


def total_seconds(ranges: Sequence[tuple[float, float]]) -> float:
    """区间总时长（不合并重叠）。"""
    return sum(end - start for start, end in ranges)
