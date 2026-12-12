"""原语：**静音去气口** + **句边界吸附** + **话题单元硬切拼接**。

**决策依据**：
[ADR-035](../../../docs/adr/035-subclip-splitting-and-dense-verdict.md)（成片形态 =
话题单元 × 硬切拼接 + 时长闸门）；
[RES-025](../../../docs/research/025-s20-dense-topic-unit.md)（dense 切细到「话题单元」）；
[RES-023](../../../docs/research/023-trim15-ab-comparison.md)（15s 精剪位置对比）。

**这个模块做什么**（纯 IO + 纯计算，零互相 import 其它原语）：

1. **句边界吸附**（:func:`snap_bounds`）—— 把 dense 区间吸附到 ASR 句边界，
   **不在句中间切**，但**不越过后一单元的起点**。
2. **静音去气口**（:func:`detect_silences` + :func:`plan_silence_cuts`）——
   用 ffmpeg ``silencedetect`` 标出静音区间，**只剪「句间」长停顿**
   （超过阈值），压到 ``keep_s``；**句内停顿不剪**（避免剪掉字间/口吃）。
3. **话题单元硬切拼接**（:func:`assemble_unit` + :func:`assemble_group`）——
   单元内按序把「保留片段」拼起来，**单元之间的 gap 直接跳过**（= 切痕来源）。

⚠️ **「句间/句内」的判据口径（重要，实测有坑）**：
ASR 的「句」是**语义块**（实测 5–16s），**不是声学边界** ⇒
「ASR 句间的长停顿」几乎为 0，绝大多数 >0.5s 的静音都判为「句内」。
但那**恰恰是真气口**（``silencedetect`` 已保证低于 ``noise_db``）。
⇒ **本模块默认按「静音长度」判是否剪**（「句间/句内」只作**留痕**，不作硬判据），
参数 ``only_sentence_gaps=False`` 是默认值 —— 设 True 时才严格只剪 ASR 句间。

⚠️ **边界吸附的容差（0.05s，必须有）**：
ASR 句边界**带小数**（如 ``581.37`` / ``587.31``），而 dense 区间是
**四舍五入的整数**（如 ``581.4``）⇒ 不带容差时 ``e=581.4`` 会落进句
``[581.37, 587.31]`` **内部 0.03s** ⇒ 被判「句内」⇒ 向外吸到 ``587.31``，
**吞掉下一话题单元的引入语**。⇒ 「终点距某句句首 < ``snap_tolerance``」
按**句间**处理。

⚠️ **终点吸附的两条不同规则，要区分**：
- 「e 落在**句间**空隙」⇒ 取**前一句句尾**（不越界）；
- 「e 落在**句内**」⇒ 取**该句句尾**（向外扩，**不句中间切**）——
  代价是可能多带进来几句（实测单元③ 多 5.6s）。
  ⚠️ 生产 :func:`liveclip.subclip.snap_to_sentence_boundaries` 的 ``_snap_end``
  是**前者**（只取句尾 ≤ t 的最大句尾，**不向外扩**）—— 两条规则用途不同。

**零 LLM、零豆**：全部是本地 ffmpeg。
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from liveclip.core.ffmpeg import ffmpeg_binary

__all__ = [
    "SilenceParams",
    "SilenceSpan",
    "SnapBounds",
    "TrimResult",
    "assemble_group",
    "assemble_unit",
    "detect_silences",
    "plan_silence_cuts",
    "snap_bounds",
]


@dataclass(frozen=True, slots=True)
class SilenceSpan:
    """一段静音（**相对所在单元起点**的秒数）。

    :param start: 静音起点（相对）
    :param end: 静音终点（相对）
    :param sentence_gap: 该段是否落在 **ASR 句间**（仅留痕，不作默认判据）
    """

    start: float
    end: float
    sentence_gap: bool = False

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass(frozen=True, slots=True)
class SnapBounds:
    """句边界吸附的结果。

    :param start: 吸附后起点（全场绝对秒）
    :param end: 吸附后终点（全场绝对秒）
    :param start_snapped: 起点是否被改过
    :param end_snapped: 终点是否被改过
    :param expanded: 终点是否**向外扩**（e 落在句内 ⇒ 吸到句尾）
    """

    start: float
    end: float
    start_snapped: bool = False
    end_snapped: bool = False
    expanded: bool = False

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass(frozen=True, slots=True)
class SilenceParams:
    """静音去气口的参数（**全部走 config.toml，不硬编码**）。

    :param noise_db: ``silencedetect`` 的噪声阈值（dB，越大越敏感）
    :param min_silence_dur: ``silencedetect`` 自身判定的最短静音时长（秒）
    :param cut_threshold: **超过**这个长度的静音才剪（秒）
    :param keep: 剪完后保留多长（秒）—— 保留静音**尾部**这一段
    :param only_sentence_gaps: True 时**只剪 ASR 句间**的静音（默认 False）
    :param snap_tolerance: 句边界比较容差（秒）—— ASR 边界带小数，必须有
    """

    noise_db: float = -25.0
    min_silence_dur: float = 0.3
    cut_threshold: float = 0.5
    keep: float = 0.15
    only_sentence_gaps: bool = False
    snap_tolerance: float = 0.05


@dataclass(frozen=True, slots=True)
class TrimResult:
    """一次「话题单元 × 硬切拼接 + 去气口」的产出。

    :param path: 产出文件
    :param unit_count: 拼了几个话题单元
    :param part_count: 拼了几个保留片段（单元内切分后的）
    :param input_duration: 输入时长合计（秒）
    :param output_duration: 输出时长（秒）
    :param saved: 省掉的时长（秒）= 输入 − 输出
    :param silences: 检出的静音段（留痕）
    :param cuts: 实际剪掉的静音段（留痕）
    :param bytes: 产出文件大小
    """

    path: Path
    unit_count: int
    part_count: int
    input_duration: float
    output_duration: float
    saved: float
    silences: tuple[SilenceSpan, ...] = ()
    cuts: tuple[SilenceSpan, ...] = ()
    bytes: int = 0

    @property
    def saved_ratio(self) -> float:
        """省掉的比例（0–1）。"""
        if self.input_duration <= 0:
            return 0.0
        return self.saved / self.input_duration


# ── 句边界（最小依赖：只要 start/end）───────────────────────────────


@dataclass(frozen=True, slots=True)
class _Sentence:
    start: float
    end: float


def _as_sentences(sentences: Sequence[object]) -> list[_Sentence]:
    """把各种句边界对象转成内部形态（只取 start/end）。

    接受 :class:`liveclip.subclip.SentenceSpan` 或任何有 ``start``/``end``
    属性的对象 ⇒ **不 import** 别的原语模块（plan §3.1）。
    """
    out: list[_Sentence] = []
    for s in sentences:
        start = getattr(s, "start", None)
        end = getattr(s, "end", None)
        if start is None or end is None:
            raise TypeError(f"句边界对象缺 start/end：{s!r}")
        out.append(_Sentence(start=float(start), end=float(end)))
    out.sort(key=lambda s: (s.start, s.end))
    return out


# ── ① 句边界吸附 ───────────────────────────────────────────────────


def snap_bounds(
    sentences: Sequence[object],
    start: float,
    end: float,
    *,
    lower_bound: float | None = None,
    upper_bound: float | None = None,
    tolerance: float = 0.05,
) -> SnapBounds:
    """把 ``[start, end]`` 吸附到 ASR 句边界。

    **规则**：

    - **起点**：落在句内 ⇒ 向后取该句**句首**；落在句间 ⇒ 取**下一句句首**；
      早于 ``lower_bound`` 时夹到 ``lower_bound``。
    - **终点**：落在句间（含「距下一句句首 < ``tolerance``」）⇒ 取**前一句句尾**；
      **严格落在句内** ⇒ 向外取该句**句尾**（**不在句中间切**）；
      晚于 ``upper_bound`` 时夹到 ``upper_bound``。

    :param lower_bound: 起点下界（**前一单元的终点**）—— 防止倒退
    :param upper_bound: 终点上界（**后一单元的起点**）—— 防止越界吞下一话题
    :param tolerance: 句边界比较容差（秒）—— **ASR 边界带小数，必须 ≥0.05**
    """
    sents = _as_sentences(sentences)
    tol = max(0.0, tolerance)

    # ── 起点 ──
    snapped_start = start
    start_snapped = False
    for s in sents:
        if s.start - tol <= start <= s.end + tol:
            snapped_start = s.start
            start_snapped = True
            break
        if s.start > start + tol:
            snapped_start = s.start
            start_snapped = True
            break
    if lower_bound is not None and snapped_start < lower_bound:
        snapped_start = lower_bound

    # ── 终点 ──
    prev_end: float | None = None
    inner_end: float | None = None
    for s in sents:
        if s.end <= end + tol:
            prev_end = s.end
        elif s.start + tol < end < s.end - tol:
            inner_end = s.end
            break
    if inner_end is not None:
        snapped_end = inner_end
        expanded = True
    elif prev_end is not None:
        snapped_end = prev_end
        expanded = False
    else:
        snapped_end = end
        expanded = False
    if upper_bound is not None and snapped_end > upper_bound:
        snapped_end = upper_bound
        expanded = expanded and snapped_end == inner_end

    return SnapBounds(
        start=snapped_start,
        end=snapped_end,
        start_snapped=start_snapped,
        end_snapped=snapped_end != end,
        expanded=expanded,
    )


# ── ② 静音检测 + 去气口计划 ────────────────────────────────────────


def detect_silences(
    source: Path,
    start: float,
    end: float,
    params: SilenceParams,
    *,
    sentences: Sequence[object] = (),
    timeout: float = 600.0,
) -> tuple[SilenceSpan, ...]:
    """用 ffmpeg ``silencedetect`` 标出区间内的静音段。

    ⚠️ **ffmpeg 的 ``silence_start`` / ``silence_end`` 分两行输出**
    （end 行带 ``| silence_duration:``）⇒ **不能**用单条正则同时匹配，
    必须分两步 ``findall`` 再配对 —— 用单条正则会**静默检出 0 段**
    （探针实测踩过）。

    :param start: 区间起点（全场绝对秒）
    :param end: 区间终点（全场绝对秒）
    :param sentences: ASR 句边界 —— 用来标 ``sentence_gap``（**仅留痕**）
    :return: 静音段（**相对 start**）
    """
    if end <= start:
        return ()
    dur = end - start
    cmd = [
        ffmpeg_binary(),
        "-hide_banner",
        "-nostdin",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{dur:.3f}",
        "-i",
        str(source),
        "-af",
        f"silencedetect=noise={params.noise_db}dB:d={params.min_silence_dur}",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"silencedetect 超时（{timeout}s）：[{start:.3f}, {end:.3f})") from exc
    except OSError as exc:
        raise OSError(f"无法启动 ffmpeg：{exc}") from exc

    blob = proc.stderr or ""
    starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[\d.]+)", blob)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*(-?[\d.]+)", blob)]
    sents = _as_sentences(sentences)
    out: list[SilenceSpan] = []
    for s, e in zip(starts, ends, strict=False):
        if e < 0:
            e = dur
        rel_s = max(0.0, s)
        rel_e = min(dur, e)
        out.append(
            SilenceSpan(
                start=rel_s,
                end=rel_e,
                sentence_gap=_is_sentence_gap(rel_s, rel_e, sents, start),
            )
        )
    return tuple(out)


def _is_sentence_gap(
    rel_start: float,
    rel_end: float,
    sentences: Sequence[_Sentence],
    offset: float,
) -> bool:
    """该静音段是否落在 **ASR 句间**（两句之间的空隙）。

    ⚠️ ASR 句是**语义块**（实测 5–16s）⇒ 这个判据很粗，
    **只作留痕**，默认不作剪不剪的依据（见模块 docstring）。
    """
    a = rel_start + offset
    b = rel_end + offset
    for i in range(len(sentences) - 1):
        s1, s2 = sentences[i], sentences[i + 1]
        if s1.end <= a and b <= s2.start:
            return True
    return False


def plan_silence_cuts(
    silences: Sequence[SilenceSpan],
    params: SilenceParams,
) -> tuple[SilenceSpan, ...]:
    """选出**要剪**的静音段。

    判据：时长 **> ``cut_threshold``** ⇒ 剪（压到 ``keep``）。
    ``only_sentence_gaps=True`` 时**只剪 ASR 句间**的。

    :return: 要剪的静音段（保持时间序）
    """
    out: list[SilenceSpan] = []
    for s in silences:
        if s.duration <= params.cut_threshold:
            continue
        if params.only_sentence_gaps and not s.sentence_gap:
            continue
        out.append(s)
    return tuple(out)


def keep_ranges(
    duration: float,
    cuts: Sequence[SilenceSpan],
    keep: float,
) -> list[tuple[float, float]]:
    """把「剪掉的静音」换算成**要保留的区间列表**。

    每个被剪的静音段保留**尾部** ``keep`` 秒（自然衔接，不留断口），
    其余部分丢弃。返回的区间按时间升序、两两不重叠。
    """
    ranges: list[tuple[float, float]] = []
    cur = 0.0
    for c in cuts:
        if c.start > cur + 1e-3:
            ranges.append((cur, c.start))
        keep_from = max(c.start, c.end - keep)
        if c.end - keep_from > 1e-3:
            ranges.append((keep_from, c.end))
        cur = c.end
    if duration - cur > 1e-3:
        ranges.append((cur, duration))
    return ranges


# ── ③ 单元内拼接 / 组内多单元拼接 ──────────────────────────────────


def assemble_unit(
    source: Path,
    dest: Path,
    bounds: SnapBounds,
    *,
    params: SilenceParams,
    sentences: Sequence[object] = (),
    work_dir: Path | None = None,
    preset: str = "veryfast",
    crf: int = 20,
) -> TrimResult:
    """切出一个话题单元并去气口（产出**单个**单元的素材）。

    流程：切原区间 → 检测静音 → 算保留区间 → 每区间切一条 → 拼成一条。

    :param work_dir: 中间文件目录（默认 ``dest.parent``）
    :raises RuntimeError: ffmpeg 失败
    """
    from liveclip.cut import cut_range  # 局部 import：避免顶层循环依赖

    work = work_dir or dest.parent
    work.mkdir(parents=True, exist_ok=True)

    duration = bounds.duration
    silences = detect_silences(source, bounds.start, bounds.end, params, sentences=sentences)
    cuts = plan_silence_cuts(silences, params)
    ranges = keep_ranges(duration, cuts, params.keep)

    parts: list[Path] = []
    for i, (a, b) in enumerate(ranges):
        if b - a <= 1e-3:
            continue
        p = work / f"{dest.stem}_p{i:02d}_{a:.2f}-{b:.2f}.mp4"
        cut_range(
            source,
            p,
            start=bounds.start + a,
            end=bounds.start + b,
            reencode=True,
            preset=preset,
            crf=crf,
        )
        parts.append(p)

    if not parts:
        raise RuntimeError(f"单元 {bounds.start:.1f}-{bounds.end:.1f} 没有可用片段")
    if len(parts) == 1:
        parts[0].replace(dest)
    else:
        from liveclip.concat import concat_videos  # 局部 import：同上

        concat_videos(parts, dest, reencode=True, preset=preset, crf=crf)

    saved = sum((c.duration - params.keep) for c in cuts)
    return TrimResult(
        path=dest,
        unit_count=1,
        part_count=len(parts),
        input_duration=duration,
        output_duration=duration - saved,
        saved=saved,
        silences=silences,
        cuts=cuts,
        bytes=dest.stat().st_size if dest.exists() else 0,
    )


def assemble_group(
    source: Path,
    dest: Path,
    units: Sequence[SnapBounds],
    *,
    params: SilenceParams,
    sentences: Sequence[object] = (),
    work_dir: Path | None = None,
    preset: str = "veryfast",
    crf: int = 20,
) -> TrimResult:
    """把多个话题单元**硬切拼接**成一条素材（单元间 gap 直接跳过）。

    ⚠️ **单元之间的 gap 不补** —— 跳过即「切痕」（ADR-035 成片形态：
    话题单元 × 硬切拼接，**保留切痕**）。

    :param units: 各话题单元的吸附后区间（**按时间升序**）
    """
    from liveclip.concat import concat_videos  # 局部 import

    work = work_dir or dest.parent
    work.mkdir(parents=True, exist_ok=True)

    all_silences: list[SilenceSpan] = []
    all_cuts: list[SilenceSpan] = []
    parts: list[Path] = []
    input_duration = 0.0

    for i, u in enumerate(units):
        unit_dest = work / f"{dest.stem}_u{i:02d}.mp4"
        r = assemble_unit(
            source,
            unit_dest,
            u,
            params=params,
            sentences=sentences,
            work_dir=work / f"unit{i:02d}",
            preset=preset,
            crf=crf,
        )
        parts.append(unit_dest)
        input_duration += u.duration
        all_silences.extend(r.silences)
        all_cuts.extend(r.cuts)

    if len(parts) == 1:
        parts[0].replace(dest)
    else:
        concat_videos(parts, dest, reencode=True, preset=preset, crf=crf)

    saved = sum((c.duration - params.keep) for c in all_cuts)
    return TrimResult(
        path=dest,
        unit_count=len(units),
        part_count=len(parts),
        input_duration=input_duration,
        output_duration=input_duration - saved,
        saved=saved,
        silences=tuple(all_silences),
        cuts=tuple(all_cuts),
        bytes=dest.stat().st_size if dest.exists() else 0,
    )
