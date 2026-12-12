"""原语：**15s 滑窗精剪** + **concat**（组内 Top3 卖点 × 15s 拼接）。

**决策依据**：
[ADR-028](../../docs/adr/028-collection-assembly-semantics.md)（组内 Top3×15s 拼接允许）；
[ADR-035](../../docs/adr/035-subclip-splitting-and-dense-verdict.md) 修订（15s 精剪方向已定、
**位置待测** —— 本模块是「本地做」那一侧的实现，prompt §18 A/B 对比用）。

**这个模块做什么**（纯计算，零 IO、零互相 import）：

1. **15s 滑窗精剪** —— 对每个 Top3 卖点，在**它命中的子片段区间内**滑一个 15s 窗口，
   取「窗口内命中该卖点词的句子数最多」的窗口，起止**吸附句边界**
   （复用 :func:`liveclip.subclip.snap_to_sentence_boundaries`）。
   软上限 30s（不足 15s 时取能取到的最大窗口，**不硬凑**）。

2. **concat** —— 把 N 个精剪片段按时间顺序拼成一条素材（ffmpeg concat demuxer）。

⚠️ **Top3 口径不归本模块管** —— 卖点由调用方用
:func:`liveclip.copy.select_top_selling_points` 算好传进来
（权重 = 卖点词跨子片段出现次数、降序取 N、不足全取、空则兜底抽词）。
**本模块只回答「这个卖点该取哪一段」**，不重新定义「哪些卖点是 Top3」
（prompt §18.2「不要自己改 Top3 口径」）。

⚠️ **命中判据 = 句文本包含该卖点词**（子串匹配）——
  卖点词是 A-2b 从主播原话里摘的、ASR 可能有同音错字 ⇒ 命中不到就退化成
  「窗口覆盖最多句」，**不猜、不硬判命中**。

⚠️ **严格子串常常匹配不上** —— A-2b 给的卖点词**是转述、不是逐字摘抄**
  （实测组 2：卖点 `四锦角踝的面料` vs 原话 `四锦角踝的一个面料` ——
  中间多个「一个」，严格子串不命中）。
  ⇒ 命中判据分**两级**（都不改变 Top3 口径，只解决「在哪一句」）：
  ① **严格** = 整词子串命中；
  ② **宽松** = 按中文助词切开（的/地/得/了/是/和/与/…）后
  **各段都在句里**（单字段忽略）。
  排序用宽松命中数，报告里两个数都留痕（`hit_count` 宽松 / `strict_hit_count` 严格）。

纯计算模块：只收裸对象与数值，不 import 其他 liveclip 原语模块（plan §3.1）。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = [
    "SellingPointTrim",
    "TrimPlan",
    "match_level",
    "merge_trim_ranges",
    "plan_trim_windows",
    "select_best_window",
    "split_trim_ranges",
]

#: 宽松命中时用来切分卖点词的助词/连词（**只切、不改词**）
_SPLIT_PATTERN = re.compile(r"[的地得了是和与以及、，,。！!？?；;：:（）()【】\[\]]+")

#: 宽松命中时忽略的分段长度（单字段信息量太低，如「是」「的」）
_MIN_SEGMENT_LEN = 2


@dataclass(frozen=True, slots=True)
class SellingPointTrim:
    """一个卖点词 + 为它选出的精剪窗口。

    :param word: 卖点词（原样，来自 Top3 列表）
    :param start: 窗口起点秒（全场绝对秒，**已吸附句边界**）
    :param end: 窗口终点秒（全场绝对秒，**已吸附句边界**）
    :param hit_count: 窗口内命中该卖点词的**句子数**（**宽松口径**，见下）
    :param strict_hit_count: 窗口内**严格子串**命中的句子数（留痕用）
    :param covered_sentences: 窗口覆盖的句子总数
    :param matched: 该词是否真的在窗口内被命中过（False ⇒ 退化取「覆盖句最多」）
    :param source_start: 滑窗搜索的**原始**起止（吸附前，留痕）
    :param truncated: 是否因软上限被截断
    """

    word: str
    start: float
    end: float
    hit_count: int
    covered_sentences: int
    matched: bool
    source_start: float
    source_end: float
    strict_hit_count: int = 0
    truncated: bool = False

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass(frozen=True, slots=True)
class TrimPlan:
    """一组卖点的精剪计划。

    :param trims: 每个卖点的窗口（按卖点传入顺序）
    """

    trims: tuple[SellingPointTrim, ...]

    @property
    def total_seconds(self) -> float:
        return sum(t.duration for t in self.trims)

    @property
    def ranges(self) -> tuple[tuple[float, float], ...]:
        """窗口区间序列（供 ``cut_range`` 逐段切）。"""
        return tuple((t.start, t.end) for t in self.trims)


def match_level(word: str, text: str) -> int:
    """判一句话是否命中该卖点词 —— **两级**。

    :param word: 卖点词
    :param text: 句子文本
    :return: ``2`` = 严格命中（整词子串）；``1`` = 宽松命中（切分后各段都在句里）；
        ``0`` = 不命中

    ⚠️ **为什么需要宽松层** —— A-2b 给的卖点词**是转述、不是逐字摘抄**：
    实测组 2 的卖点 ``四锦角踝的面料``，原话是 ``四锦角踝的一个面料`` ——
    中间多了「一个」，严格子串不命中 ⇒ 会退化成「随便取覆盖句最多的窗口」，
    **等于没聚焦到卖点**。

    ⚠️ **宽松层只解决「在哪一句」**，**不改变 Top3 口径**
    （哪些卖点入选仍由调用方的 ``select_top_selling_points`` 决定）。
    """
    if word in text:
        return 2
    segments = [seg for seg in _SPLIT_PATTERN.split(word) if len(seg) >= _MIN_SEGMENT_LEN]
    if not segments:
        return 0
    if all(seg in text for seg in segments):
        return 1
    return 0


def select_best_window(
    word: str,
    sentences: Sequence[tuple[float, float, str]],
    *,
    window_seconds: float = 15.0,
) -> tuple[float, float, int, int, bool, int]:
    """在一个句子序列里，选「命中该卖点词的句子数最多」的窗口。

    **纯计算**（不吸附、不截断 —— 那两步由 :func:`plan_trim_windows` 负责）。

    :param word: 卖点词
    :param sentences: ``(start, end, text)`` 序列（**必须按时间升序**）
    :param window_seconds: 窗口长度（秒）
    :return: ``(start, end, hit_count, covered_sentences, matched, strict_hit_count)``

    ⚠️ **命中判据 = :func:`match_level` 的两级口径**（宽松优先计数，严格数另记）。
      一个词都没命中时 ⇒ 退化成「覆盖句子数最多」的窗口，``matched=False``
      （**不硬判命中、不猜**）。
    """
    if not sentences:
        return (0.0, 0.0, 0, 0, False, 0)

    ordered = sorted(sentences, key=lambda item: (item[0], item[1]))

    best: tuple[float, float, int, int, int] | None = None
    best_matched = False

    for start_index in range(len(ordered)):
        start = ordered[start_index][0]
        end_limit = start + window_seconds
        hits = 0
        strict = 0
        covered = 0
        last_end = start
        for sentence_start, sentence_end, text in ordered[start_index:]:
            if sentence_start > end_limit:
                break
            covered += 1
            last_end = max(last_end, sentence_end)
            level = match_level(word, text)
            if level == 2:
                hits += 1
                strict += 1
            elif level == 1:
                hits += 1
        if covered == 0:
            continue
        candidate = (start, min(last_end, end_limit), hits, covered, strict)
        # 比较：命中数优先 → 覆盖句数 → 更短（更聚焦）
        if best is None:
            best = candidate
            best_matched = hits > 0
            continue
        if hits != best[2]:
            if hits > best[2]:
                best = candidate
                best_matched = hits > 0
            continue
        if covered != best[3]:
            if covered > best[3]:
                best = candidate
                best_matched = hits > 0
            continue
        span = candidate[1] - candidate[0]
        best_span = best[1] - best[0]
        if span < best_span:
            best = candidate
            best_matched = hits > 0

    if best is None:
        return (0.0, 0.0, 0, 0, False, 0)
    return (best[0], best[1], best[2], best[3], best_matched, best[4])


def plan_trim_windows(
    selling_points: Sequence[tuple[str, float, float]],
    sentences: Sequence[tuple[float, float, str]],
    *,
    window_seconds: float = 15.0,
    max_seconds: float = 30.0,
) -> TrimPlan:
    """为每个卖点选 15s 精剪窗口（**吸附句边界** + 软上限截断）。

    :param selling_points: ``(word, search_start, search_end)`` 序列 ——
        **搜索范围**（该卖点命中的子片段区间）。由调用方给定。
    :param sentences: ``(start, end, text)`` 序列（全场绝对秒，按时间升序）
    :param window_seconds: 滑窗长度（秒），默认 15
    :param max_seconds: 软上限（秒），默认 30 —— 吸附后超出的部分从尾部砍
    :return: :class:`TrimPlan`

    ⚠️ **吸附用 :func:`liveclip.subclip.snap_to_sentence_boundaries` 的同款规则**
      （起点→句首 / 终点→句尾），但本模块**零互相 import** ⇒ 这里实现等价逻辑。
      ⚠️ **规则必须与 `snap_to_sentence_boundaries` 保持一致**（N-12 全项目统一口径）。
    """
    ordered = sorted(sentences, key=lambda item: (item[0], item[1]))
    trims: list[SellingPointTrim] = []

    for word, search_start, search_end in selling_points:
        # 只在「该卖点命中的子片段区间」内搜索
        scoped = [
            item
            for item in ordered
            if item[1] >= search_start - 0.001 and item[0] <= search_end + 0.001
        ]
        if not scoped:
            # 子片段区间内没有句子 ⇒ 不硬造窗口（**留空**，由调用方决定是否跳过）
            trims.append(
                SellingPointTrim(
                    word=word,
                    start=search_start,
                    end=search_start,
                    hit_count=0,
                    covered_sentences=0,
                    matched=False,
                    source_start=search_start,
                    source_end=search_end,
                )
            )
            continue

        raw_start, raw_end, hits, covered, matched, strict = select_best_window(
            word,
            scoped,
            window_seconds=window_seconds,
        )
        if raw_end <= raw_start:
            raw_start, raw_end = scoped[0][0], scoped[-1][1]
            hits, covered, matched, strict = 0, len(scoped), False, 0

        snapped_start = _snap_start(ordered, raw_start)
        snapped_end = _snap_end(ordered, raw_end)

        truncated = False
        if snapped_end - snapped_start > max_seconds:
            snapped_end = snapped_start + max_seconds
            truncated = True

        trims.append(
            SellingPointTrim(
                word=word,
                start=snapped_start,
                end=snapped_end,
                hit_count=hits,
                covered_sentences=covered,
                matched=matched,
                source_start=raw_start,
                source_end=raw_end,
                strict_hit_count=strict,
                truncated=truncated,
            )
        )

    return TrimPlan(trims=tuple(trims))


def merge_trim_ranges(
    trims: Sequence[SellingPointTrim],
    *,
    min_gap: float = 0.0,
) -> tuple[tuple[float, float], ...]:
    """把**重叠/相邻**的精剪窗口合并（concat 前必做）。

    ⚠️ **为什么必须合并** —— 实测（组 2，prompt §18）：Top3 三个卖点**命中同一个子片段**，
    滑出来的窗口有两个**完全相同**（570.75–587.31s）⇒ 不合并直接 concat
    ⇒ **同一段 16.6s 的内容在成片里出现两次**。

    :param trims: 窗口序列
    :param min_gap: 小于等于本间隔的窗口视为「相邻」，一并合并（默认 0 = 只合并重叠）
    :return: 合并后的区间序列（按时间升序）
    """
    usable = [t for t in trims if t.end > t.start]
    if not usable:
        return ()
    ordered = sorted(usable, key=lambda t: (t.start, t.end))
    merged: list[list[float]] = [[ordered[0].start, ordered[0].end]]
    for trim in ordered[1:]:
        last = merged[-1]
        if trim.start - last[1] <= min_gap:
            last[1] = max(last[1], trim.end)
        else:
            merged.append([trim.start, trim.end])
    return tuple((start, end) for start, end in merged)


def split_trim_ranges(
    trims: Sequence[SellingPointTrim],
    sentences: Sequence[tuple[float, float, str]],
) -> tuple[tuple[float, float], ...]:
    """把精剪窗口切成**互不重叠**的片段（concat 的输入）。

    ⚠️ **为什么不能直接 concat 原窗口** —— 实测（组 2，prompt §18）：Top3 三个卖点
    **命中同一个子片段**，滑出来的三个窗口两两重叠（两个完全相同）⇒ 直接 concat
    ⇒ 同一段 16.6s 的内容在成片里**出现两次**。

    本函数按时间顺序**扣掉已被前面片段占用的时间**，把每个卖点剩下的独占部分
    切成一段；切点落在**句边界**（句子末尾或下一句句首），不切断一句话。

    :param trims: 窗口序列（来自 :func:`plan_trim_windows`）
    :param sentences: ``(start, end, text)`` 序列（全场绝对秒，按时间升序）
    :return: 互不重叠的区间序列（按时间升序）
    """
    ordered = sorted(
        (t for t in trims if t.end > t.start),
        key=lambda t: (t.start, t.end),
    )
    parts: list[tuple[float, float]] = []
    claimed_until: float | None = None

    for trim in ordered:
        start = trim.start if claimed_until is None else max(trim.start, claimed_until)
        if start >= trim.end:
            continue  # 完全被前面的片段吃掉了
        start = _snap_cut_point(sentences, start)
        end = _snap_cut_point(sentences, trim.end)
        if end <= start:
            continue
        parts.append((start, end))
        claimed_until = end

    return tuple(parts)


def _snap_cut_point(sentences: Sequence[tuple[float, float, str]], t: float) -> float:
    """把切点吸附到**句边界**（句子末尾，或下一句句首）。

    - 恰在句末 ⇒ 就用该句末（不吞掉后面的静音）
    - 落在句内 / 句间 ⇒ 下一句的句首
    """
    for _sentence_start, sentence_end, _text in sentences:
        if abs(sentence_end - t) < 0.001:
            return sentence_end
    for sentence_start, _sentence_end, _text in sentences:
        if sentence_start >= t - 0.001:
            return sentence_start
    return t


def _snap_start(sentences: Sequence[tuple[float, float, str]], t: float) -> float:
    """起点吸附（与 ``snap_to_sentence_boundaries`` 同规则）。

    - 落在句内 ⇒ 该句**句首**
    - 落在句间空隙 ⇒ **下一句的句首**
    """
    for sentence_start, sentence_end, _text in sentences:
        if sentence_start <= t <= sentence_end:
            return sentence_start
    for sentence_start, _sentence_end, _text in sentences:
        if sentence_start > t:
            return sentence_start
    return t


def _snap_end(sentences: Sequence[tuple[float, float, str]], t: float) -> float:
    """终点吸附（与 ``snap_to_sentence_boundaries`` 同规则）。

    - 落在句内 ⇒ 该句**句尾**
    - 落在句间空隙 ⇒ **前一句的句尾**
    """
    for sentence_start, sentence_end, _text in sentences:
        if sentence_start <= t <= sentence_end:
            return sentence_end
    previous: float | None = None
    for _sentence_start, sentence_end, _text in sentences:
        if sentence_end <= t:
            previous = sentence_end
        else:
            break
    return previous if previous is not None else t
