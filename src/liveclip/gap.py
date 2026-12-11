"""空档检测：信号检测器 → 组合策略 → 切分逻辑（三层，ADR-011 决策 3）。

**分层是硬要求**（ADR-011 决策 3）：

```
信号检测器          组合策略            切分逻辑
(产出空档段)   →   (多信号合并)   →   (空档两端即边界)
```

**切分逻辑是共用的，不属于任何具体策略。** 换直播场景时失效的是**信号**，
不是切分逻辑 —— 所以新增信号只需实现一个检测器函数 + 在 ``config.toml``
的 ``signals`` 列表里加一行，切分逻辑与组合策略都不用动。

**主信号 = 画面帧间运动量**（ADR-011 决策 2）：换款时人会离开镜头，
空档期画面完全静止（帧间差异 ≈ 0）；人在场讲解时即使站立不动，
呼吸与微动也使帧间差异非零。

**该假设已于 2026-12-07 在真实回放上验证**（台账 T19）：
`data/sessions/20261207/raw/20261207.mp4`（720×1440 / 3636s / 29.58fps）1fps 全场扫描 + 目视标注：

| 状态 | 帧数 | YAVG 最小 | 中位 | 最大 |
|---|---|---|---|---|
| 无人在场 | 26 | 0.103 | 0.387 | 14.370 |
| 有人在场 | 32 | 3.623 | 15.801 | 48.184 |

**单帧层面有重叠**（空档最大 14.370 vs 有人最小 3.623，来源是镜头平移造成的
高运动而非人动），**但段层面零漏检** —— 连续 ≥5s 的低运动段内，
没有一帧是「有人在场」。这正是"空档 = 连续静止 ≥5s"该有的形态。

**实现方式**：``tblend=all_mode=difference`` + ``signalstats``，
取每帧的 ``YAVG``（亮度平面平均绝对差）作为运动量。零新依赖 —— 只用 ffmpeg。

纯计算模块：只收裸 ``Path`` 与数值，不 import 其他 liveclip 模块。
"""

from __future__ import annotations

import itertools
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "Gap",
    "GapDetectionError",
    "MotionSample",
    "SignalDetector",
    "StaticFrameDetector",
    "combine_gaps",
    "detect_gaps",
    "measure_motion",
    "segments_from_gaps",
]

#: ``metadata=print`` 输出的解析模式
_YAVG_RE = re.compile(r"lavfi\.signalstats\.YAVG=([0-9.]+)")
_PTS_RE = re.compile(r"pts_time:([0-9.]+)")


class GapDetectionError(RuntimeError):
    """空档检测失败。"""


@dataclass(frozen=True, slots=True)
class MotionSample:
    """一帧的运动量采样。

    :param time: 该帧在视频里的时间（秒）
    :param motion: 帧间运动量（YAVG）。越小画面越静止
    """

    time: float
    motion: float


@dataclass(frozen=True, slots=True)
class Gap:
    """一个空档段。

    :param start: 起始秒，闭区间
    :param end: 结束秒，开区间
    :param mean_motion: 段内平均运动量
    :param max_motion: 段内最大运动量
    :param signal: 产出该段的信号名（组合后可能来自多个信号）
    """

    start: float
    end: float
    mean_motion: float
    max_motion: float
    signal: str = "static_frame"

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict[str, object]:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "duration": round(self.duration, 3),
            "mean_motion": round(self.mean_motion, 6),
            "max_motion": round(self.max_motion, 6),
            "signal": self.signal,
        }


# ══════════════════════════════════════════════════════════════════════════
# 第 1 层：信号检测器 —— 产出候选空档段
# ══════════════════════════════════════════════════════════════════════════


class SignalDetector:
    """信号检测器基类。

    **新增信号只需继承本类并实现 :meth:`detect`**，再把类名注册进
    ``SIGNAL_REGISTRY``，并在 ``config.toml`` 的 ``signals`` 列表里加一行。
    组合策略与切分逻辑**完全不用改**。
    """

    #: 信号名（进 config.toml 的 ``signals`` 列表）
    name: str = ""

    def detect(
        self,
        video: Path,
        *,
        motion_threshold: float,
        min_gap_seconds: float,
        fps: float = 1.0,
    ) -> tuple[Gap, ...]:
        """检出候选空档段。"""
        raise NotImplementedError


class StaticFrameDetector(SignalDetector):
    """画面静止检测器（``static_frame``）—— 当前唯一实现的信号。

    判据：相邻两帧的亮度平均绝对差（YAVG）低于 ``motion_threshold``，
    且**连续静止时长 ≥ ``min_gap_seconds``** 才算一个空档段。

    **为什么用连续时长而不是单帧**：单帧层面静止与"人几乎不动但还在画面里"
    存在重叠（实测有人在场最小 3.623、空档最大 14.370，后者来自镜头平移）；
    但**连续 ≥5s 静止**在实测中零漏检。连续性就是这个信号的有效性来源。
    """

    name = "static_frame"

    def detect(
        self,
        video: Path,
        *,
        motion_threshold: float,
        min_gap_seconds: float,
        fps: float = 1.0,
    ) -> tuple[Gap, ...]:
        samples = measure_motion(video, fps=fps)
        if len(samples) < 2:
            raise GapDetectionError(f"运动量采样不足（{len(samples)} 帧），无法检测空档")
        return gaps_from_samples(
            samples,
            motion_threshold=motion_threshold,
            min_gap_seconds=min_gap_seconds,
            signal=self.name,
        )


#: 信号注册表 —— 新增信号在这里加一行
SIGNAL_REGISTRY: dict[str, type[SignalDetector]] = {
    StaticFrameDetector.name: StaticFrameDetector,
}


def gaps_from_samples(
    samples: Sequence[MotionSample],
    *,
    motion_threshold: float,
    min_gap_seconds: float,
    signal: str = "static_frame",
) -> tuple[Gap, ...]:
    """从运动量采样序列里找出连续静止段。

    **纯函数** —— 不碰 ffmpeg，便于直接单测（STD-002 纯函数层）。

    :param samples: 运动量采样，按时间升序
    :param motion_threshold: 运动量阈值，**低于**此值视为静止
    :param min_gap_seconds: 连续静止至少多久才算一个空档
    :param signal: 信号名，写进结果
    """
    if motion_threshold < 0:
        raise GapDetectionError(f"运动量阈值不能为负：{motion_threshold}")
    if min_gap_seconds <= 0:
        raise GapDetectionError(f"空档最短时长必须为正：{min_gap_seconds}")

    gaps: list[Gap] = []
    run: list[MotionSample] = []

    def close() -> None:
        if len(run) < 2:
            run.clear()
            return
        start = run[0].time
        end = run[-1].time
        motions = [s.motion for s in run]
        # 采样点代表 [t, t+1/fps) 的区间，段的结束取最后一点加一个采样间隔
        step = run[1].time - run[0].time if len(run) > 1 else 1.0
        end = run[-1].time + step
        if end - start >= min_gap_seconds:
            gaps.append(
                Gap(
                    start=start,
                    end=end,
                    mean_motion=sum(motions) / len(motions),
                    max_motion=max(motions),
                    signal=signal,
                )
            )
        run.clear()

    for sample in samples:
        if sample.motion < motion_threshold:
            run.append(sample)
        else:
            close()
    close()

    return tuple(gaps)


def measure_motion(video: Path, *, fps: float = 1.0) -> tuple[MotionSample, ...]:
    """测量整场视频的帧间运动量。

    走 ffmpeg 的 ``tblend=all_mode=difference`` + ``signalstats``：
    ``tblend`` 把相邻两帧做差分，``signalstats`` 给出差分帧的亮度统计，
    ``YAVG`` 即平均绝对差。

    :param video: 回放文件
    :param fps: 采样帧率。1.0 = 每秒一帧。**太密会显著变慢**
    :raises GapDetectionError: ffmpeg 执行失败或输出无法解析
    """
    if fps <= 0:
        raise GapDetectionError(f"采样帧率必须为正：{fps}")

    ffmpeg = _ffmpeg_binary()
    args = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(video),
        "-vf",
        f"fps={fps},scale=96:-2,tblend=all_mode=difference,signalstats,metadata=print:file=-",
        "-an",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=3600, check=False)
    except subprocess.TimeoutExpired as exc:
        raise GapDetectionError("ffmpeg 运动量测量超时") from exc
    except OSError as exc:
        raise GapDetectionError(f"无法启动 ffmpeg: {exc}") from exc

    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").splitlines()[-10:])
        raise GapDetectionError(f"ffmpeg 运动量测量失败（退出码 {proc.returncode}）\n{tail}")

    return _parse_motion_output(proc.stdout or "")


def _parse_motion_output(text: str) -> tuple[MotionSample, ...]:
    """解析 ``metadata=print`` 的输出。

    格式是每帧一块：``frame:N pts:P pts_time:T`` 后跟若干 ``lavfi.signalstats.*``。
    """
    samples: list[MotionSample] = []
    current_time: float | None = None
    for line in text.splitlines():
        pts_match = _PTS_RE.search(line)
        if pts_match:
            current_time = float(pts_match.group(1))
            continue
        yavg_match = _YAVG_RE.search(line)
        if yavg_match and current_time is not None:
            samples.append(MotionSample(time=current_time, motion=float(yavg_match.group(1))))
            current_time = None
    if not samples:
        raise GapDetectionError("ffmpeg 输出里没有解析到任何运动量采样")
    return tuple(samples)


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
        raise GapDetectionError(
            "imageio-ffmpeg 未安装，无法调用 ffmpeg；请用 `uv sync` 安装依赖"
        ) from exc
    return str(imageio_ffmpeg.get_ffmpeg_exe())


# ══════════════════════════════════════════════════════════════════════════
# 第 2 层：组合策略 —— 多个信号如何合并
# ══════════════════════════════════════════════════════════════════════════


def combine_gaps(
    per_signal: Mapping[str, Sequence[Gap]],
    *,
    combine: str = "all",
    min_gap_seconds: float = 5.0,
) -> tuple[Gap, ...]:
    """把多个信号检出的空档段合并。

    :param per_signal: ``{信号名: 该信号检出的空档段}``
    :param combine: ``all`` = 交集（宁漏勿错）/ ``any`` = 并集（宁多勿漏）
    :param min_gap_seconds: 合并后仍需达到的最短时长
    :raises GapDetectionError: 未知的组合方式
    """
    if combine not in ("all", "any"):
        raise GapDetectionError(f"未知的组合方式：{combine!r}（只支持 all / any）")

    all_gaps = [g for gaps in per_signal.values() for g in gaps]
    if not all_gaps:
        return ()
    if len(per_signal) == 1:
        # 单信号时 all 与 any 等价
        return tuple(sorted(all_gaps, key=lambda g: g.start))

    if combine == "any":
        merged = _merge_overlapping(all_gaps)
        return tuple(g for g in merged if g.duration >= min_gap_seconds)

    # all = 交集：被所有信号都覆盖的时间段才算空档
    intersection = _intersect(list(per_signal.values()))
    return tuple(g for g in intersection if g.duration >= min_gap_seconds)


def _merge_overlapping(gaps: Sequence[Gap]) -> list[Gap]:
    """把重叠/相邻的段合并成一段。"""
    ordered = sorted(gaps, key=lambda g: g.start)
    merged: list[Gap] = []
    for gap in ordered:
        if merged and gap.start <= merged[-1].end:
            last = merged[-1]
            merged[-1] = Gap(
                start=last.start,
                end=max(last.end, gap.end),
                mean_motion=min(last.mean_motion, gap.mean_motion),
                max_motion=max(last.max_motion, gap.max_motion),
                signal=last.signal,
            )
        else:
            merged.append(gap)
    return merged


def _intersect(groups: Sequence[Sequence[Gap]]) -> list[Gap]:
    """求多个信号段集合的交集（按时间轴切片）。

    交集 = **被每个集合都覆盖**的时间段。实现方式是扫描所有段的端点，
    把时间轴切成小段，逐段判断是否被每个集合覆盖 —— 这样才能得到
    真正的交集区间（而不是"某个段被完全覆盖"）。
    """
    if not groups:
        return []

    # 收集所有端点，把时间轴切成候选小段
    edges: set[float] = set()
    for group in groups:
        for gap in group:
            edges.add(gap.start)
            edges.add(gap.end)
    if not edges:
        return []

    ordered = sorted(edges)
    out: list[Gap] = []
    for lo, hi in itertools.pairwise(ordered):
        if hi - lo <= 0:
            continue
        if not all(_covered(lo, hi, group) for group in groups):
            continue
        covering = [g for group in groups for g in group if g.start <= lo and g.end >= hi]
        out.append(
            Gap(
                start=lo,
                end=hi,
                mean_motion=min((g.mean_motion for g in covering), default=0.0),
                max_motion=max((g.max_motion for g in covering), default=0.0),
                signal="+".join(sorted({g.signal for g in covering})),
            )
        )

    # 相邻小段合并回完整区间
    return _merge_overlapping(out)


def _covered(lo: float, hi: float, group: Sequence[Gap]) -> bool:
    """``[lo, hi)`` 是否被 ``group`` 完全覆盖。"""
    cursor = lo
    for gap in sorted(group, key=lambda g: g.start):
        if gap.start > cursor:
            return False
        cursor = max(cursor, gap.end)
        if cursor >= hi:
            return True
    return cursor >= hi


# ══════════════════════════════════════════════════════════════════════════
# 第 3 层：切分逻辑 —— 共用，不属于任何具体策略
# ══════════════════════════════════════════════════════════════════════════


def detect_gaps(
    video: Path,
    *,
    motion_threshold: float,
    min_gap_seconds: float,
    combine: str = "all",
    signals: Sequence[str] = ("static_frame",),
    fps: float = 1.0,
) -> tuple[Gap, ...]:
    """端到端：跑信号 → 组合 → 出空档段。

    :param video: 回放文件
    :param motion_threshold: 运动量阈值
    :param min_gap_seconds: 空档最短时长
    :param combine: 组合方式
    :param signals: 启用的信号名
    :param fps: 运动量采样帧率
    :raises GapDetectionError: 未知信号名 / 未知组合方式 / ffmpeg 失败
    """
    unknown = [s for s in signals if s not in SIGNAL_REGISTRY]
    if unknown:
        raise GapDetectionError(
            f"未知信号：{', '.join(unknown)}（可用：{', '.join(sorted(SIGNAL_REGISTRY))}）"
        )
    if not signals:
        raise GapDetectionError("至少要启用一个信号")

    per_signal: dict[str, tuple[Gap, ...]] = {}
    for name in signals:
        detector = SIGNAL_REGISTRY[name]()
        per_signal[name] = detector.detect(
            video,
            motion_threshold=motion_threshold,
            min_gap_seconds=min_gap_seconds,
            fps=fps,
        )
    return combine_gaps(per_signal, combine=combine, min_gap_seconds=min_gap_seconds)


def segments_from_gaps(
    gaps: Sequence[Gap],
    *,
    total_duration: float,
    min_style_seconds: float = 300.0,
) -> tuple[tuple[float, float], ...]:
    """由空档段推出款区间（边界 = 空档两端）。

    空档段**本身不属于任何款**，故款区间是空档之间的部分。

    **假阳性缓解**（ADR-011 代价表）：相邻片段**均**短于 ``min_style_seconds``
    时合并 —— 喝水 / 回弹幕的离开时长与换款时长无法区分，
    合并可避免切出一堆碎片。

    :param gaps: 空档段
    :param total_duration: 回放总时长（秒）
    :param min_style_seconds: 单款时长下界（低于此值记警告）
    :return: 款区间列表（起, 止）
    :raises GapDetectionError: 回放时长非法
    """
    if total_duration <= 0:
        raise GapDetectionError(f"回放时长非法：{total_duration}")

    ordered = tuple(sorted(gaps, key=lambda g: g.start))
    bounds: list[tuple[float, float]] = []
    cursor = 0.0
    for gap in ordered:
        if gap.start > cursor:
            bounds.append((cursor, gap.start))
        cursor = max(cursor, gap.end)
    if cursor < total_duration:
        bounds.append((cursor, total_duration))

    merged: list[tuple[float, float]] = []
    for start, end in bounds:
        prev_short = merged and (merged[-1][1] - merged[-1][0]) < min_style_seconds
        if merged and prev_short and (end - start) < min_style_seconds:
            merged[-1] = (merged[-1][0], end)
            continue
        merged.append((start, end))

    return tuple(merged)


#: 便于注入的信号检测器类型别名（测试用假实现）
DetectorFactory = Callable[[], SignalDetector]
