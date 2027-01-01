"""dense 卖点锚定子句 — **公共纯计算模块**（trim15concat / scoring 共用同一套规则）。

从 ``liveclip.steps.trim15concat`` 抽出（prompt-03-dense-scoring-a-impl 任务 1 /
plan §6.6「A 落正式改造」）—— 目的：**裁剪（trim15concat）与选片预估（scoring）
用同一套锚定规则**，否则「打分用的精剪预估时长」和「实剪出来的时长」会各算各的。

**口径**（与 :mod:`liveclip.steps.trim15concat` dense 风格完全一致）：

1. 卖点词全集 = ``group.selling_points``（不是 Top3）；
2. 每个卖点词在**与组区间有交集的句子**里按时间序找首个命中（两级匹配：
   strict 子串 → loose 整词同音 → loose 助词切分逐片段同音）；
3. 核心字区间前后延伸到最近句末标点或字级停顿（>300ms）→ 子句
   （无字级时间戳时退化为**整句**子句）；
4. 多卖点落同一子句 → 按时间区间并集合并（不重复剪）；
5. **组区间吸附**：子句与组区间交集占子句时长 ≥50% ⇒ 保留，否则丢弃；
6. **互动 / 催单话术过滤**（2027-01-01 065 包 E 后续）：对选中子句再按标点切最小片段，
   命中 :data:`DENSE_INTERACTION_PHRASES`（开价 / 憋单 / 引导互动话术）的片段剔除；
   含卖点核心的片段**永不剔除**；全部被剔 ⇒ 回退原样子句（不产空段）。被剔片段落
   ``DensePick.filtered``（可解释性留痕）。
7. 保留子句按时间升序 → ``parts``（**容器轴绝对秒**，与 scoring 的 ``duration`` 同轴）。

⚠️ **时间轴**（B-3 / ADR-050 决策 3）：transcript.json 的字级时间戳在**解码音频轴
毫秒**域；子句边界先在毫秒整数域算（停顿阈值 >300ms 不换算，避免 1.005 因子把恰好
300ms 的间隙放大成边界），再经 ``timeline.to_container_pts`` 换算到**容器轴秒**。

⚠️ **15s 地板不在本模块**：:func:`anchor_dense_subclauses` 只做锚定与合并，返回
**未过地板**的 ``parts``；是否丢弃 <15s 由调用方定（trim15concat 传
``min_out_seconds=_DENSE_MIN_OUT_SECONDS``；scoring 只要预估时长、不过地板）。

纯计算：无 IO、无落盘、不调模型。
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any

from liveclip.copy import CopyError

__all__ = [
    "DENSE_INTERACTION_PHRASES",
    "DENSE_PAUSE_MS",
    "GROUP_OVERLAP_KEEP_RATIO",
    "DensePick",
    "DenseSentence",
    "FilteredFragment",
    "TimedChar",
    "anchor_dense_subclauses",
    "dense_estimated_seconds",
    "dense_pick_sentences",
    "extend_subclause",
    "load_dense_sentences",
    "match_word",
    "to_container_seconds",
]

#: 跨组子句吸附阈值：子句与组区间交集占该子句时长 ≥50% ⇒ 整句用（不 clamp）；
#: 否则丢弃（该子句主体属于别的组）。
GROUP_OVERLAP_KEEP_RATIO = 0.5
#: 子句边界：字级停顿阈值（毫秒）—— 相邻字间隙 > 它即视为子句边界。
#: ⚠️ 在**解码音频轴毫秒整数**域比较（ASR 原始时间戳），不换算到容器轴 ——
#: 换算会把恰好 300ms 的间隙放大成 301.5ms（时间轴因子 1.005）⇒ 误判成边界。
DENSE_PAUSE_MS = 300
#: 句末标点（子句边界之一，与 asr._SENTENCE_END 同口径）
SENTENCE_END_CHARS = "。！？!?；;…～~"
#: dense 互动 / 催单 / 开价话术词表（**唯一集中常量，改这里即可，勿散落**）。
#: 在 dense 选中子句内按标点切最小片段后，命中即剔除（降噪 / 删营销互动话术）。
#: 来源：prompt-03-01-01-e-followups 任务 3 起步词表 + 快手语料（69 场 transcript）实测高频词。
DENSE_INTERACTION_PHRASES: tuple[str, ...] = (
    # 引导互动（扣数字 / 公屏 / 评论 / 关注 / 点赞）
    "扣个",
    "扣小",
    "扣一",
    "扣1",
    "扣 1",
    "扣6",
    "扣 6",
    "扣字",
    "公屏",
    "评论区",
    "弹幕",
    "点关注",
    "关注",
    "点赞",
    "点一点",
    "红心",
    # 导购成交（小黄车 / 链接 / 拍下 / 下单 / 上车 / 手速）
    "小黄车",
    "一号链接",
    "链接",
    "拍下",
    "下单",
    "上车",
    "拍小码",
    "拍大码",
    "去拍",
    "赶紧拍",
    "拍吧",
    "手慢无",
    "拼手速",
    # 开价 / 催单 / 福利
    "开价",
    "憋单",
    "改价",
    "倒计时",
    "三二一",
    "321",
    "秒杀",
    "福利",
    "等一等",
    "等一下",
    "稍等",
    "别着急",
    "库存",
    "优惠券",
    "领券",
)
#: 互动话术过滤的最小片段切分标点（子句内再切）
_INTERACTION_SPLIT_CHARS = "，,。.！!？?；;：:、…～~"
#: 宽松匹配：助词/虚词切分（卖点词是转述不是摘抄，需切分后逐段匹配）
_FUNC_WORDS = ("就是", "其实", "比较", "或者", "一个")
_FUNC_CHARS = "的地得了是和很"
_PUNCT_CHARS = "，、。！？；：…～~"
_SPLIT_RE = re.compile(
    "|".join(re.escape(w) for w in _FUNC_WORDS)
    + "|["
    + re.escape(_FUNC_CHARS + _PUNCT_CHARS)
    + "\\s]+"
)
_MIN_FRAG_LEN = 2
#: 同音/近音容错表（对称）—— ASR 同音错字（重缎↔中缎/中断、丰实↔松实、女↔你）。
#: ⚠️ 为何用字表不用 pypinyin：**零新依赖**（pypinyin 不在依赖里）。只覆盖已实测
#: 的 ASR 同音对，不扩泛化。
_NEAR_HOMOPHONES: dict[str, str] = {
    "重": "中",
    "中": "重",
    "丰": "松",
    "松": "丰",
    "女": "你",
    "你": "女",
    "缎": "断锻段",
    "断": "缎锻段",
    "锻": "缎断段",
    "段": "缎断锻",
}


@dataclasses.dataclass(frozen=True, slots=True)
class FilteredFragment:
    """被互动 / 催单话术过滤掉的最小子句片段（留痕，供日志 / 报告可查）。"""

    text: str
    phrase: str
    start: float
    end: float

    def to_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "phrase": self.phrase,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
        }


@dataclasses.dataclass(frozen=True, slots=True)
class DensePick:
    """dense 挑句（卖点锚定子句精剪）结果。

    :param parts: 选中子句的切段区间（容器轴绝对秒，时间升序；已合并重叠子句）
    :param selling_points_hit: 实际保留子句锚到的卖点词（组内卖点全集子集，保序）
    :param filtered: 被互动 / 催单话术过滤剔除的片段（留痕；默认空）
    """

    parts: tuple[tuple[float, float], ...]
    selling_points_hit: tuple[str, ...]
    filtered: tuple[FilteredFragment, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class TimedChar:
    """带字级时间戳的一个字（解码音频轴毫秒整数，ASR 原始口径）。"""

    char: str
    start_ms: int
    end_ms: int


@dataclasses.dataclass(frozen=True, slots=True)
class DenseSentence:
    """dense 锚定用的句子（容器轴绝对秒）。

    :param start: 句起始秒（容器轴）
    :param end: 句结束秒（容器轴）
    :param text: 校正后文本（已去空白；与 ``chars`` 逐字对齐）
    :param chars: 字级时间戳序列（与 ``text`` 等长，解码音频轴毫秒）；``None`` =
        无字级时间戳（旧 transcript.json / 字级对齐失败）⇒ 退化为句级锚定。
    """

    start: float
    end: float
    text: str
    chars: tuple[TimedChar, ...] | None


def _near_equal(a: str, b: str) -> bool:
    if a == b:
        return True
    return b in _NEAR_HOMOPHONES.get(a, "") or a in _NEAR_HOMOPHONES.get(b, "")


def _find_near(frag: str, text: str, start: int = 0) -> int:
    """在 ``text`` 里从 ``start`` 起逐字（含同音容错）查找 ``frag``，返回首下标，找不到 -1。"""
    n = len(frag)
    if n == 0:
        return -1
    for i in range(start, len(text) - n + 1):
        if all(_near_equal(frag[k], text[i + k]) for k in range(n)):
            return i
    return -1


def _split_fragments(word: str) -> list[str]:
    return [seg for seg in _SPLIT_RE.split(word) if len(seg) >= _MIN_FRAG_LEN]


def match_word(word: str, text: str) -> tuple[str, int, int] | None:
    """卖点词两级匹配：strict 子串 → loose（整词同音 → 助词切分逐片段同音）。

    :return: ``(level, start_idx, end_idx)``；不命中 ``None``
    """
    pos = text.find(word)
    if pos >= 0:
        return "strict", pos, pos + len(word)
    pos = _find_near(word, text, 0)
    if pos >= 0:
        return "loose", pos, pos + len(word)
    frags = _split_fragments(word)
    if not frags:
        return None
    spans: list[tuple[int, int]] = []
    cursor = 0
    for frag in frags:
        idx = _find_near(frag, text, cursor)
        if idx < 0:
            return None
        spans.append((idx, idx + len(frag)))
        cursor = idx + len(frag)
    return "loose", spans[0][0], spans[-1][1]


def extend_subclause(chars: tuple[TimedChar, ...], c0: int, c1: int) -> tuple[int, int]:
    """卖点核心区间 ``[c0, c1)`` 前后延伸到最近句末标点或停顿 → 子句 ``[lo, hi)``。"""
    lo = c0
    i = c0 - 1
    while i >= 0:
        if chars[i + 1].start_ms - chars[i].end_ms > DENSE_PAUSE_MS:
            break
        if chars[i].char in SENTENCE_END_CHARS:
            lo = i + 1
            break
        lo = i
        i -= 1

    hi = c1
    i = c1
    while i < len(chars):
        if chars[i].start_ms - chars[i - 1].end_ms > DENSE_PAUSE_MS:
            break
        hi = i + 1
        if chars[i].char in SENTENCE_END_CHARS:
            break
        i += 1
    return lo, hi


def to_container_seconds(timeline: Any, seconds: float) -> float:
    if timeline is None:
        return seconds
    return float(timeline.to_container_pts(seconds))


def load_dense_sentences(
    payload: Any,
    timeline: Any,
) -> tuple[DenseSentence, ...]:
    """从 ``transcript.json`` 原始结构构建 dense 锚定句（含字级时间戳、容器轴）。

    ⚠️ **向后兼容**：旧 transcript.json 无 ``char_timestamps`` 字段 / 长度对不上
    ⇒ ``chars=None``（下游退化为句级锚定，不 crash）。
    """
    rows = payload.get("sentences") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return ()
    out: list[DenseSentence] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_text = str(row.get("text") or "")
        corrected = str(row.get("text_corrected") or row.get("text") or "").strip()
        if not corrected:
            continue
        try:
            start = to_container_seconds(timeline, float(row["start"]))
            end = to_container_seconds(timeline, float(row["end"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise CopyError(f"transcript.json 里的句子结构不完整：{exc}") from exc

        text = re.sub(r"\s+", "", corrected)
        chars: tuple[TimedChar, ...] | None = None
        spans = row.get("char_timestamps")
        if isinstance(spans, list) and len(spans) == len(raw_text):
            built: list[TimedChar] = []
            ok = True
            for ch, span in zip(raw_text, spans, strict=True):
                if span is None:
                    continue
                if not isinstance(span, (list, tuple)) or len(span) != 2:
                    ok = False
                    break
                try:
                    s_ms = float(span[0])
                    e_ms = float(span[1])
                except (TypeError, ValueError):
                    ok = False
                    break
                built.append(
                    TimedChar(
                        char=ch,
                        start_ms=round(s_ms),
                        end_ms=round(e_ms),
                    )
                )
            if ok and len(built) == len(text):
                chars = tuple(built)
        out.append(DenseSentence(start=start, end=end, text=text, chars=chars))
    return tuple(out)


def _find_interaction_phrase(text: str) -> str | None:
    """片段文本命中的首个互动 / 催单话术词；未命中 ``None``。"""
    for phrase in DENSE_INTERACTION_PHRASES:
        if phrase and phrase in text:
            return phrase
    return None


def _filter_subclause_interaction(
    chars: tuple[TimedChar, ...],
    lo: int,
    hi: int,
    core: tuple[int, int],
    timeline: Any,
) -> tuple[list[tuple[int, int]], list[FilteredFragment]]:
    """子句 ``[lo, hi)`` 按标点切最小片段 → 剔除命中互动话术的片段。

    - 含卖点核心 ``core=[c0, c1)`` 的片段**永不剔除**（不能误删卖点）；
    - 返回 ``(保留片段 index 区间, 被剔留痕)``；相邻保留片段（中间只隔标点）并回一段；
    - 全部被剔 / 无片段 ⇒ 回退原样 ``[(lo, hi)]``（不产空段）。
    """
    c0, c1 = core
    frags: list[tuple[int, int]] = []
    i = lo
    while i < hi:
        if chars[i].char in _INTERACTION_SPLIT_CHARS:
            i += 1
            continue
        j = i
        while j < hi and chars[j].char not in _INTERACTION_SPLIT_CHARS:
            j += 1
        frags.append((i, j))
        i = j
    if not frags:
        return [(lo, hi)], []

    def _close(end: int) -> int:
        """保留段收尾：把紧随其后的标点并入（保持子句原跨度口径）。"""
        while end < hi and chars[end].char in _INTERACTION_SPLIT_CHARS:
            end += 1
        return end

    kept_runs: list[tuple[int, int]] = []
    dropped: list[FilteredFragment] = []
    cur: tuple[int, int] | None = None
    for a, b in frags:
        text = "".join(chars[k].char for k in range(a, b))
        hits_core = a < c1 and b > c0
        phrase = None if hits_core else _find_interaction_phrase(text)
        if phrase is None:
            cur = (cur[0], b) if cur is not None else (a, b)
        else:
            if cur is not None:
                kept_runs.append((cur[0], _close(cur[1])))
                cur = None
            dropped.append(
                FilteredFragment(
                    text=text,
                    phrase=phrase,
                    start=to_container_seconds(timeline, chars[a].start_ms / 1000.0),
                    end=to_container_seconds(timeline, chars[b - 1].end_ms / 1000.0),
                )
            )
    if cur is not None:
        kept_runs.append((cur[0], _close(cur[1])))
    if not kept_runs:
        return [(lo, hi)], []
    return kept_runs, dropped


def _fragment_covered(frag: FilteredFragment, parts: tuple[tuple[float, float], ...]) -> bool:
    """被剔片段是否仍被最终 ``parts`` 覆盖 ≥50%（覆盖 ⇒ 未真正剔除）。"""
    dur = frag.end - frag.start
    if dur <= 0:
        return False
    overlap = sum(max(0.0, min(frag.end, e) - max(frag.start, s)) for s, e in parts)
    return overlap >= 0.5 * dur


def anchor_dense_subclauses(
    *,
    group: Any,
    sentences: tuple[DenseSentence, ...],
    group_start: float,
    group_end: float,
    timeline: Any = None,
) -> DensePick:
    """卖点锚定 → 同子句合并 → 组区间吸附 ⇒ 保留子句区间（**不过 15s 地板**）。

    :return: ``DensePick(parts=..., selling_points_hit=...)``；无合格子句 ⇒ 空
    """
    words = tuple(getattr(group, "selling_points", ()) or ())
    if not words:
        return DensePick(parts=(), selling_points_hit=())

    relevant = sorted(
        (s for s in sentences if s.end > group_start and s.start < group_end and s.text),
        key=lambda s: (s.start, s.end),
    )
    if not relevant:
        return DensePick(parts=(), selling_points_hit=())

    # (start, end, matched_word) 的原始子句区间
    raw: list[tuple[float, float, str]] = []
    filtered_seen: dict[tuple[str, str, float], FilteredFragment] = {}
    for word in words:
        for sentence in relevant:
            found = match_word(word, sentence.text)
            if found is None:
                continue
            _level, c0, c1 = found
            chars = sentence.chars
            if chars is not None and len(chars) == len(sentence.text):
                lo, hi = extend_subclause(chars, c0, c1)
                # 互动 / 催单话术过滤：子句按标点切最小片段，剔除命中片段
                runs, dropped = _filter_subclause_interaction(chars, lo, hi, (c0, c1), timeline)
                for a, b in runs:
                    # 子句边界在解码音频轴（毫秒整数）算完后换算到容器轴（B-3）
                    sub_start = to_container_seconds(timeline, chars[a].start_ms / 1000.0)
                    sub_end = to_container_seconds(timeline, chars[b - 1].end_ms / 1000.0)
                    if sub_end > sub_start:
                        raw.append((sub_start, sub_end, word))
                for frag in dropped:
                    filtered_seen.setdefault((frag.text, frag.phrase, round(frag.start, 3)), frag)
            else:
                # 无字级时间戳 ⇒ 退化为句级锚定（整句），无法按标点细切 ⇒ 不过滤
                sub_start = sentence.start
                sub_end = sentence.end
                if sub_end > sub_start:
                    raw.append((sub_start, sub_end, word))
            break  # 同一卖点词只取首个命中（时间序）

    if not raw:
        dropped_only = tuple(
            sorted(filtered_seen.values(), key=lambda f: (f.start, f.end, f.phrase))
        )
        return DensePick(parts=(), selling_points_hit=(), filtered=dropped_only)

    # 合并重叠子句（多个卖点落同一子句 → 并集，不重复剪）
    raw.sort(key=lambda item: (item[0], item[1]))
    merged: list[dict[str, Any]] = []
    for sub_start, sub_end, word in raw:
        if merged and sub_start < merged[-1]["end"]:
            merged[-1]["end"] = max(merged[-1]["end"], sub_end)
            merged[-1]["words"].append(word)
        else:
            merged.append({"start": sub_start, "end": sub_end, "words": [word]})

    # 组区间吸附：子句主体在组内（≥50%）→ 整句保留；否则丢弃
    kept: list[dict[str, Any]] = []
    for item in merged:
        start = float(item["start"])
        end = float(item["end"])
        overlap = min(end, group_end) - max(start, group_start)
        if overlap <= 0:
            continue
        if overlap / (end - start) >= GROUP_OVERLAP_KEEP_RATIO:
            kept.append(item)
    all_dropped = sorted(filtered_seen.values(), key=lambda f: (f.start, f.end, f.phrase))
    if not kept:
        return DensePick(parts=(), selling_points_hit=(), filtered=tuple(all_dropped))

    parts = tuple((float(item["start"]), float(item["end"])) for item in kept)
    # 留痕只记「最终成片里确实不包含」的片段：同一句多卖点锚定时，被 A 锚点过滤掉的
    # 片段可能正落在 B 锚点保留的范围内（并集仍在成片里）⇒ 不算剔除，不列。
    filtered = tuple(f for f in all_dropped if not _fragment_covered(f, parts))
    kept_words = {w for item in kept for w in item["words"]}
    hit_words: list[str] = []
    for word in words:
        if word in kept_words and word not in hit_words:
            hit_words.append(word)
    return DensePick(parts=parts, selling_points_hit=tuple(hit_words), filtered=filtered)


def dense_pick_sentences(
    *,
    group: Any,
    sentences: tuple[DenseSentence, ...],
    group_start: float,
    group_end: float,
    timeline: Any = None,
    min_out_seconds: float = 0.0,
) -> DensePick:
    """dense 挑句 = :func:`anchor_dense_subclauses` + **可选**总时长地板。

    :param min_out_seconds: 保留子句总时长 < 它 ⇒ 返回空（trim15concat 传 15.0，
        对齐 B-2 成片下限；scoring 预估不传 = 0.0 不过地板）。
    """
    pick = anchor_dense_subclauses(
        group=group,
        sentences=sentences,
        group_start=group_start,
        group_end=group_end,
        timeline=timeline,
    )
    if not pick.parts:
        return pick
    total = sum(e - s for s, e in pick.parts)
    if total < min_out_seconds:
        return DensePick(parts=(), selling_points_hit=())
    return pick


def dense_estimated_seconds(
    *,
    group: Any,
    sentences: tuple[DenseSentence, ...],
    group_start: float,
    group_end: float,
    timeline: Any = None,
) -> float:
    """**dense 精剪预估时长**（秒，容器轴）= 保留子句总时长；无合格子句 ⇒ 0.0。

    scoring dense 风格的 ``duration_fit`` 输入（plan §6.6 A 方案）——
    与 trim15concat 实剪用的是同一个 :func:`anchor_dense_subclauses`，未过 15s 地板。
    """
    pick = anchor_dense_subclauses(
        group=group,
        sentences=sentences,
        group_start=group_start,
        group_end=group_end,
        timeline=timeline,
    )
    return sum(e - s for s, e in pick.parts)
