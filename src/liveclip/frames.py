"""帧预筛：清晰度 + 稳定性 + 时间分散（ADR-009 决策 1）。

**为什么这是必需前置而不是优化项**（ADR-009 实测证据）：

| 帧选择 | 结果 |
|---|---|
| 最好 6 帧 | ✅ 匹配正确，置信度高 |
| 最差 6 帧 | ❌ ``finish_reason: length``，**content 返回空** |

最差那 6 帧全是主播手持黑色布料、商品主体完全没展示。模型在 8000 tokens 的
推理里反复猜「是 DR 吗？是有拉链的黑色外套吗？」，耗尽预算也没给出答案。
⇒ **坏帧不是「准确率下降」，是「调用直接失败」**。

**打分方案**（零新依赖，纯 ffmpeg）：

| 维度 | 指标 | 挡住什么 |
|---|---|---|
| 清晰度 | Laplacian 方差（3×3 核） | 运动模糊 |
| 稳定性 | 与前后帧的平均绝对差（取反） | 手持晃动、镜头运动 |
| 时间分散 | 最小间隔约束（≥ 总时长/12） | 6 帧挤在同一秒，丧失覆盖 |

``q = 0.5 × 归一化清晰度 + 0.5 × 归一化稳定性``，按 ``q`` 降序取，
同时施加时间分散约束（贪心跳过与已选帧过近的帧）。

**零新依赖怎么算 Laplacian 方差**：用 ffmpeg 的 ``edgedetect`` + ``signalstats``
拿边缘密度作为清晰度代理，比自己实现卷积更省事，且不引 numpy/Pillow。
**已知代价**：边缘密度不等于 Laplacian 方差，对纯色背景的误判风险更高 ——
但直播画面有花材与布纹，边缘丰富，代理可用。

纯计算模块：只收裸 ``Path`` 与数值，不 import 其他 liveclip 模块。
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "FrameQuality",
    "FrameSelector",
    "QualityError",
    "measure_frame_quality",
    "select_frames",
]


class QualityError(RuntimeError):
    """帧质量测量失败。"""


@dataclass(frozen=True, slots=True)
class FrameQuality:
    """一帧的质量原值。

    :param sec: 帧在视频里的时间（秒）
    :param sharpness: 清晰度原值（边缘密度代理）
    :param stability: 稳定性原值（与前后帧的平均绝对差，**越小越稳**）
    :param q: 综合分 = 0.5×归一化清晰度 + 0.5×归一化稳定性
    """

    sec: float
    sharpness: float
    stability: float
    q: float


@dataclass(frozen=True, slots=True)
class FrameSelector:
    """帧预筛参数。

    :param top_n: 取几帧（ADR-009：当前 6）
    :param clarity_weight: 清晰度权重
    :param stability_weight: 稳定性权重
    :param min_gap_ratio: 时间分散约束 —— 最小间隔 ≥ 总时长 × 该比例
        （ADR-009：总时长/12）
    :param sample_step: 抽帧采样间隔（秒）
    """

    top_n: int = 6
    clarity_weight: float = 0.5
    stability_weight: float = 0.5
    min_gap_ratio: float = 1.0 / 12.0
    sample_step: float = 0.5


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
        raise QualityError(
            "imageio-ffmpeg 未安装，无法调用 ffmpeg；请用 `uv sync` 安装依赖"
        ) from exc
    return str(imageio_ffmpeg.get_ffmpeg_exe())


def _run(args: Sequence[str], timeout: float = 3600.0) -> subprocess.CompletedProcess[str]:
    cmd = [_ffmpeg_binary(), "-hide_banner", "-nostdin", "-loglevel", "error", *args]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise QualityError("ffmpeg 超时") from exc
    except OSError as exc:
        raise QualityError(f"无法启动 ffmpeg: {exc}") from exc


def measure_frame_quality(
    video: Path,
    *,
    start: float,
    end: float,
    sample_step: float = 0.5,
) -> tuple[FrameQuality, ...]:
    """测量一段视频内各帧的清晰度与稳定性。

    **清晰度**：`edgedetect` + `signalstats` 的亮度平均 —— 边缘越多画面越锐利。
    **稳定性**：与前后帧的平均绝对差（用 ``tblend=difference`` 一次算出）——
    越小说明画面越静（手持晃动、镜头运动会把它推高）。

    :param video: 视频文件
    :param start: 起始秒
    :param end: 结束秒
    :param sample_step: 采样间隔（秒）
    :raises QualityError: ffmpeg 失败或输出无法解析
    """
    duration = end - start
    if duration <= 0:
        raise QualityError(f"区间非法：[{start}, {end})")

    # ── 清晰度：逐帧边缘密度 ────────────────────────────────────────────
    sharp_args = [
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(video),
        "-vf",
        (
            f"fps=1/{sample_step},scale=320:-2,edgedetect=low=0.1:high=0.4,"
            "signalstats,metadata=print:file=-"
        ),
        "-an",
        "-f",
        "null",
        "-",
    ]
    proc = _run(sharp_args)
    if proc.returncode != 0:
        raise QualityError(f"清晰度测量失败（退出码 {proc.returncode}）")

    sharp_series = _parse_series(proc.stdout or "", "YAVG")

    # ── 稳定性：相邻帧差 ────────────────────────────────────────────────
    stab_args = [
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(video),
        "-vf",
        f"fps=1/{sample_step},scale=320:-2,tblend=all_mode=difference,signalstats,metadata=print:file=-",
        "-an",
        "-f",
        "null",
        "-",
    ]
    proc2 = _run(stab_args)
    if proc2.returncode != 0:
        raise QualityError(f"稳定性测量失败（退出码 {proc2.returncode}）")
    stab_series = _parse_series(proc2.stdout or "", "YAVG")

    if not sharp_series:
        raise QualityError(f"清晰度测量无输出：[{start}, {end})")

    count = min(len(sharp_series), len(stab_series)) if stab_series else len(sharp_series)

    sharp_max = max(sharp_series) or 1.0
    stab_max = max(stab_series) or 1.0

    out: list[FrameQuality] = []
    for index in range(count):
        sharp_n = sharp_series[index] / sharp_max
        stab_n = 1.0 - (stab_series[index] / stab_max) if stab_series else 0.0
        out.append(
            FrameQuality(
                sec=start + index * sample_step,
                sharpness=sharp_series[index],
                stability=stab_series[index] if stab_series else 0.0,
                q=0.5 * sharp_n + 0.5 * stab_n,
            )
        )
    return tuple(out)


def _parse_series(text: str, key: str) -> list[float]:
    """解析 ``metadata=print`` 输出里的某个 signalstats 字段序列。"""
    import re

    pattern = re.compile(rf"lavfi\.signalstats\.{key}=([0-9.]+)")
    return [float(m) for m in pattern.findall(text)]


def select_frames(
    qualities: Sequence[FrameQuality],
    *,
    top_n: int = 6,
    clarity_weight: float = 0.5,
    stability_weight: float = 0.5,
    min_gap_ratio: float = 1.0 / 12.0,
) -> tuple[FrameQuality, ...]:
    """按 ``q`` 降序取 Top-N，并施加时间分散约束。

    **时间分散**：贪心跳过与已选帧过近的帧（间隔 < 总时长 × ``min_gap_ratio``），
    避免 6 帧全挤在同一秒、丧失覆盖。

    **纯函数** —— 不碰 ffmpeg，便于直接单测。
    """
    if not qualities:
        return ()

    total_span = qualities[-1].sec - qualities[0].sec
    min_gap = total_span * min_gap_ratio

    sharp_max = max(q.sharpness for q in qualities) or 1.0
    stab_max = max(q.stability for q in qualities) or 1.0

    scored = sorted(
        qualities,
        key=lambda q: (
            -(
                clarity_weight * (q.sharpness / sharp_max)
                + stability_weight * (1.0 - q.stability / stab_max)
            )
        ),
    )

    picked: list[FrameQuality] = []
    for candidate in scored:
        if all(abs(candidate.sec - chosen.sec) >= min_gap for chosen in picked):
            picked.append(candidate)
        if len(picked) >= top_n:
            break

    # 不足 top_n 时放宽时间约束补齐（宁可覆盖不足也不要空结果）
    if len(picked) < top_n:
        chosen_secs = {q.sec for q in picked}
        for candidate in scored:
            if candidate.sec in chosen_secs:
                continue
            picked.append(candidate)
            chosen_secs.add(candidate.sec)
            if len(picked) >= top_n:
                break

    return tuple(sorted(picked, key=lambda q: q.sec))
