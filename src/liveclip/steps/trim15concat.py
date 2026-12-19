"""步骤：阶段 2 · 形态侧 —— **组内 Top3 卖点 × 15s 精剪 + concat**（ADR-028 转正）。

**位置**（ADR-044 决策 1）：match 之后、package 之前。

```
data/sessions/<id>/segments/analysis_llm.json   ← A-2b 理解（dense 话题单元）
data/sessions/<id>/segments/plan.json           ← 分段计划（段起点）
data/sessions/<id>/segments/transcript.json     ← A-2a 转写（逐句）
data/recut/<id>/group<NN>_素材.mp4               ← recut_candidates 的组素材
  │ ① 切组（**与 subcopy / recut_candidates 同源同参** ⇒ 组号一致）
  │ ② 每组取 **Top3 卖点**（口径同 ``subcopy``）
  │ ③ 每卖点滑 15s 窗口（吸附句边界）→ **去重叠**（各自独占段）
  │ ④ 切段 + concat → 精剪成片
  ▼
data/recut/<id>/trimmed/group<NN>_精剪.mp4        ← 精剪成片（package 的输入）
   ⚠️ **切片来源 = 源视频**（全局时间轴）—— 不是 group<NN>_素材.mp4（局部时间轴）
data/recut/<id>/trimmed/trim_report.json         ← 每组的窗口/时长留痕
```

⚠️ **为什么要去重叠**（RES-023 §2.2 实测）：Top3 三个卖点**全部命中同一个
dense 区间**时，滑出来的三个窗口**两两重叠**（两个完全相同）⇒ 直接 concat
⇒ **同一段 16.6s 的内容在成片里出现两次**（用户一眼就能看出来）。
⇒ 必须走 :func:`liveclip.trim15.split_trim_ranges`（扣掉已被占用的时间）。

⚠️ **命中判据必须两级**（RES-023 §2.1）：卖点词是**转述、不是逐字摘抄**
（`四锦角踝的面料` vs 原话「四锦角踝的**一个**面料」）⇒ 严格子串不命中会
退化成「随便取覆盖句最多的窗口」⇒ 精剪等于没做。⇒ 先严格、再宽松
（按中文助词切分后各段都在句里）。

⚠️ **切组口径必须与 subcopy / recut_candidates 完全一致** —— 切组不同 ⇒
组号错位 ⇒ 精剪到别的组的区间 ⇒ 成片内容与文案不符。
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path
from typing import Any

from liveclip.copy import (
    CopyError,
    group_dense_units_into_adjacent_groups,
    parse_dense_units,
    parse_transcript_sentences,
    select_top_selling_points,
    split_orphan_groups,
)
from liveclip.core.config import Trim15ConcatConfig
from liveclip.core.errors import HardFailure
from liveclip.core.match_result import dedup_dropped_group_ids
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.trim15 import (
    plan_trim_windows,
    split_trim_ranges,
)

__all__ = ["TRIMMED_DIR_REL", "run"]

#: 精剪成片的落盘子目录（选片目录内）。
TRIMMED_DIR_REL = "trimmed"

# ── dense 风格：卖点锚定子句精剪 + 硬切快接（plan §6.6 / 2026-12-19 定案）──
#: 跨组子句吸附阈值：子句与组区间交集占该子句时长 ≥50% ⇒ 整句用（不 clamp）；
#: 否则丢弃（该子句主体属于别的组）。沿用原「组边界吸附」思路，改为子句级。
_GROUP_OVERLAP_KEEP_RATIO = 0.5
#: 目标总时长（秒）—— 预留 ~25% smartedit 缩水余量（实测缩水 16.8%~35.4%）
_DENSE_TARGET_SECONDS = 20.0
#: 成片总时长下限（秒）—— 对齐 B-2 `[steps.package].min_final_duration_seconds=15`：
#: 拼接子句总时长 <15s 必被 package 判 dropped（白花 8 豆/组）⇒ 直接跳过不出片。
_DENSE_MIN_OUT_SECONDS = 15.0
#: 子句边界：字级停顿阈值（毫秒）—— 相邻字间隙 > 它即视为子句边界。
#: ⚠️ 在**解码音频轴毫秒整数**域比较（ASR 原始时间戳），不换算到容器轴 ——
#: 换算会把恰好 300ms 的间隙放大成 301.5ms（时间轴因子 1.005）⇒ 误判成边界。
_DENSE_PAUSE_MS = 300
#: 句末标点（子句边界之一，与 asr._SENTENCE_END 同口径）
_SENTENCE_END_CHARS = "。！？!?；;…～~"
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
#: ⚠️ 为何用字表不用 pypinyin：**零新依赖**（pypinyin 不在依赖里，prompt 任务 3
#: 要求「用最便宜、零新依赖的方案」）。只覆盖已实测的 ASR 同音对，不扩泛化。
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
class _DensePick:
    """dense 挑句（卖点锚定子句精剪）结果。

    :param parts: 选中子句的切段区间（容器轴绝对秒，时间升序；已合并重叠子句）
    :param selling_points_hit: 实际保留子句锚到的卖点词（组内卖点全集子集，保序）
    """

    parts: tuple[tuple[float, float], ...]
    selling_points_hit: tuple[str, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class _TimedChar:
    """带字级时间戳的一个字（解码音频轴毫秒整数，ASR 原始口径）。"""

    char: str
    start_ms: int
    end_ms: int


@dataclasses.dataclass(frozen=True, slots=True)
class _DenseSentence:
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
    chars: tuple[_TimedChar, ...] | None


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


def _match_word(word: str, text: str) -> tuple[str, int, int] | None:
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


def _extend_subclause(chars: tuple[_TimedChar, ...], c0: int, c1: int) -> tuple[int, int]:
    """卖点核心区间 ``[c0, c1)`` 前后延伸到最近句末标点或停顿 → 子句 ``[lo, hi)``。"""
    lo = c0
    i = c0 - 1
    while i >= 0:
        if chars[i + 1].start_ms - chars[i].end_ms > _DENSE_PAUSE_MS:
            break
        if chars[i].char in _SENTENCE_END_CHARS:
            lo = i + 1
            break
        lo = i
        i -= 1

    hi = c1
    i = c1
    while i < len(chars):
        if chars[i].start_ms - chars[i - 1].end_ms > _DENSE_PAUSE_MS:
            break
        hi = i + 1
        if chars[i].char in _SENTENCE_END_CHARS:
            break
        i += 1
    return lo, hi


def _to_container_seconds(timeline: Any, seconds: float) -> float:
    if timeline is None:
        return seconds
    return float(timeline.to_container_pts(seconds))


def _load_dense_sentences(
    payload: Any,
    timeline: Any,
) -> tuple[_DenseSentence, ...]:
    """从 ``transcript.json`` 原始结构构建 dense 锚定句（含字级时间戳、容器轴）。

    ⚠️ **向后兼容**：旧 transcript.json 无 ``char_timestamps`` 字段 / 长度对不上
    ⇒ ``chars=None``（下游退化为句级锚定，不 crash）。
    """
    rows = payload.get("sentences") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return ()
    out: list[_DenseSentence] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_text = str(row.get("text") or "")
        corrected = str(row.get("text_corrected") or row.get("text") or "").strip()
        if not corrected:
            continue
        try:
            start = _to_container_seconds(timeline, float(row["start"]))
            end = _to_container_seconds(timeline, float(row["end"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise CopyError(f"transcript.json 里的句子结构不完整：{exc}") from exc

        text = re.sub(r"\s+", "", corrected)
        chars: tuple[_TimedChar, ...] | None = None
        spans = row.get("char_timestamps")
        if isinstance(spans, list) and len(spans) == len(raw_text):
            built: list[_TimedChar] = []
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
                    _TimedChar(
                        char=ch,
                        start_ms=round(s_ms),
                        end_ms=round(e_ms),
                    )
                )
            if ok and len(built) == len(text):
                chars = tuple(built)
        out.append(_DenseSentence(start=start, end=end, text=text, chars=chars))
    return tuple(out)


def _dense_pick_sentences(
    *,
    group: Any,
    sentences: tuple[_DenseSentence, ...],
    group_start: float,
    group_end: float,
    timeline: Any = None,
) -> _DensePick:
    """dense 风格挑句：**卖点锚定子句精剪 + 硬切快接**（plan §6.6 / 2026-12-19）。

    口径：

    1. 卖点词全集 = ``group.selling_points``（**不是 Top3**）；
    2. 每个卖点词在**与组区间有交集的句子**里按时间序找首个命中（两级匹配：
       strict 子串 → loose 助词切分 + 同音容错）→ 核心字区间；
    3. 核心区间前后延伸到最近句末标点或字级停顿（>0.3s）→ 子句
       （无字级时间戳时退化为**整句**子句）；
    4. 多卖点落同一子句 → 按时间区间并集合并（不重复剪）；
    5. **组区间吸附**：子句与组区间交集占子句时长 ≥50% ⇒ 整句保留，否则丢弃；
    6. 保留子句按时间升序拼接；总时长 <15.0s（B-2 成片下限）→ 空中止（不猜）。
    """
    words = tuple(getattr(group, "selling_points", ()) or ())
    if not words:
        return _DensePick(parts=(), selling_points_hit=())

    relevant = sorted(
        (
            s
            for s in sentences
            if s.end > group_start and s.start < group_end and s.text
        ),
        key=lambda s: (s.start, s.end),
    )
    if not relevant:
        return _DensePick(parts=(), selling_points_hit=())

    # (start, end, matched_word) 的原始子句区间
    raw: list[tuple[float, float, str]] = []
    for word in words:
        for sentence in relevant:
            found = _match_word(word, sentence.text)
            if found is None:
                continue
            _level, c0, c1 = found
            chars = sentence.chars
            if chars is not None and len(chars) == len(sentence.text):
                lo, hi = _extend_subclause(chars, c0, c1)
                # 子句边界在解码音频轴（毫秒整数）算完后换算到容器轴（B-3）
                sub_start = _to_container_seconds(timeline, chars[lo].start_ms / 1000.0)
                sub_end = _to_container_seconds(timeline, chars[hi - 1].end_ms / 1000.0)
            else:
                # 无字级时间戳 ⇒ 退化为句级锚定（整句）
                sub_start = sentence.start
                sub_end = sentence.end
            if sub_end > sub_start:
                raw.append((sub_start, sub_end, word))
            break  # 同一卖点词只取首个命中（时间序）

    if not raw:
        return _DensePick(parts=(), selling_points_hit=())

    # 合并重叠子句（多个卖点落同一子句 → 并集，不重复剪）
    raw.sort(key=lambda item: (item[0], item[1]))
    merged: list[dict[str, Any]] = []
    for sub_start, sub_end, word in raw:
        if merged and sub_start < merged[-1]["end"]:
            merged[-1]["end"] = max(merged[-1]["end"], sub_end)
            merged[-1]["words"].append(word)
        else:
            merged.append(
                {"start": sub_start, "end": sub_end, "words": [word]}
            )

    # 组区间吸附：子句主体在组内（≥50%）→ 整句保留；否则丢弃
    kept: list[dict[str, Any]] = []
    for item in merged:
        start = float(item["start"])
        end = float(item["end"])
        overlap = min(end, group_end) - max(start, group_start)
        if overlap <= 0:
            continue
        if overlap / (end - start) >= _GROUP_OVERLAP_KEEP_RATIO:
            kept.append(item)
    if not kept:
        return _DensePick(parts=(), selling_points_hit=())

    parts = tuple((float(item["start"]), float(item["end"])) for item in kept)
    total = sum(e - s for s, e in parts)
    # ⚠️ 对齐 B-2：总时长 <15s 必被 package 判 dropped ⇒ 挑句层直接跳过（省豆）
    if total < _DENSE_MIN_OUT_SECONDS:
        return _DensePick(parts=(), selling_points_hit=())

    kept_words = {w for item in kept for w in item["words"]}
    hit_words: list[str] = []
    for word in words:
        if word in kept_words and word not in hit_words:
            hit_words.append(word)
    return _DensePick(parts=parts, selling_points_hit=tuple(hit_words))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CopyError(f"读取失败 {path}: {exc}") from exc


def _load_segment_starts(plan: dict[str, Any]) -> dict[int, float]:
    """从 ``plan.json`` 取每段的起始绝对秒（段序号 = 下标 + 1）。

    ⚠️ **与 ``subcopy._load_segment_starts`` 同口径**（同一份数据、同一算法）——
    不一致 ⇒ dense 区间的绝对秒偏移 ⇒ 精剪到错的区间。
    """
    ledger = plan.get("ledger")
    rows = ledger.get("segments") if isinstance(ledger, dict) else None
    if not isinstance(rows, list):
        raise CopyError("plan.json 缺 ledger.segments 数组")
    out: dict[int, float] = {}
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        try:
            out[index] = float(row["start"])
        except (KeyError, TypeError, ValueError):
            continue
    if not out:
        raise CopyError("plan.json 的 ledger.segments 里没有可用的 start")
    return out


def _sentences_as_tuples(
    sentences: tuple[Any, ...],
) -> tuple[tuple[float, float, str], ...]:
    """把 :class:`MaterialSentence` 转成 ``(start, end, text)`` 三元组。

    ⚠️ **trim15 的入参口径**（``plan_trim_windows`` / ``split_trim_ranges``）。
    """
    return tuple((s.start, s.end, s.text) for s in sentences)


def run(
    ws: Workspace,
    cfg: Trim15ConcatConfig,
    report: ReportWriter,
) -> StepOutcome:
    """跑一遍「组内 Top3 × 15s 精剪 + concat」。

    :param ws: 落盘根（场次内聚）
    :param cfg: 本步骤配置
    :param report: 报告写入器
    :raises HardFailure: 上游产物缺失
    """
    if not cfg.enabled:
        report.warning("trim15concat", ws.session_id, "特性开关关闭（enabled=false）—— 跳过")
        # StepStatus 契约只有 ok/warn/failed（STD-004 §3）——「关闭跳过」不是失败
        return StepOutcome(status="ok", exit_code=0, message="精剪步骤已关闭")

    if cfg.style not in ("original", "dense"):
        raise HardFailure(f"未知剪辑风格 {cfg.style!r}（仅支持 original/dense）")

    seg_dir = ws.segments
    analysis_path = seg_dir / "analysis_llm.json"
    plan_path = seg_dir / "plan.json"
    transcript_path = seg_dir / "transcript.json"
    recut_dir = ws.recut

    for path, hint in (
        (analysis_path, "请先跑 analyze 步骤"),
        (plan_path, "请先跑 segment 步骤"),
        (transcript_path, "请先跑 asr 步骤"),
    ):
        if not path.exists():
            raise HardFailure(f"缺少上游产物 {path}。{hint}")

    try:
        plan = _read_json(plan_path)
        segment_starts = _load_segment_starts(plan)
        units = parse_dense_units(_read_json(analysis_path), segment_starts=segment_starts)
        transcript_payload = _read_json(transcript_path)
        sentences = parse_transcript_sentences(transcript_payload)
    except CopyError as exc:
        raise HardFailure(str(exc)) from exc

    # ── B-3 时间轴换算（ADR-050 决策 3）：句时间戳 音频轴 → 容器轴 ──────
    # segment_starts（plan.json）本来就是容器轴，不换算；换完句时间戳后
    # dense 绝对秒、15s 窗口、吸附/clamp 与 cut_range 全在容器轴自洽。
    from liveclip.timeline import convert_sentences, load_timeline

    timeline = load_timeline(ws.raw / f"{ws.session_id}.mp4")
    if timeline is None:
        report.warning(
            "trim15concat",
            ws.session_id,
            "缺少时间轴映射表（<raw>.timeline.json），跳过音频轴→容器轴换算（降级为现状混轴行为）",
        )
    else:
        sentences = convert_sentences(sentences, timeline)
    # dense 锚定句（含字级时间戳；旧 transcript 无字级字段 ⇒ 退化为句级锚定）
    dense_sentences = _load_dense_sentences(transcript_payload, timeline)

    if not units:
        raise HardFailure(f"{analysis_path} 里没有 dense 话题单元 —— 无可精剪内容")

    # ── 切组（**与 subcopy / recut_candidates 同源同参** ⇒ 组号一致）──
    try:
        groups = group_dense_units_into_adjacent_groups(
            units,
            gap_seconds=cfg.group_gap_seconds,
            max_group_duration=cfg.max_group_duration,
            segment_starts=segment_starts,
        )
    except Exception as exc:  # pragma: no cover - 防御
        raise HardFailure(f"切组失败：{exc}") from exc
    if not groups:
        raise HardFailure("dense 话题单元聚类后没有相邻组 —— 无可精剪内容")

    kept_groups, orphan_groups = split_orphan_groups(
        groups, min_selling_points=cfg.min_selling_points
    )

    # ── 同款去重剔除（ADR-038 §4 决策 2）──────────────────────────────
    # match 在 trim15 之前跑；其产物里的 ``dedup.dropped`` 是「同款重复、
    # **不重复剪辑**」的剔除依据。此前没人消费 ⇒ 被丢弃的重复组也出了精剪
    # （2026-12-15 实测：group19 / group25 同款已 drop，仍切了 30MB 成片）。
    dropped_groups = dedup_dropped_group_ids(recut_dir)
    dedup_skipped = sorted(g.style_index for g in kept_groups if g.style_index in dropped_groups)
    if dropped_groups:
        kept_groups = tuple(g for g in kept_groups if g.style_index not in dropped_groups)

    out_dir = recut_dir / TRIMMED_DIR_REL
    out_dir.mkdir(parents=True, exist_ok=True)

    # ⚠️ **切片来源 = 源视频**（不是 ``group<NN>_素材.mp4``）。
    # 原因（2026-12-15 实测修）：组素材是「多个 unit 去静音后 concat」的
    # 局部素材 —— **内部时间轴 ≠ 全局时间轴**（既拼接又裁静音）。
    # 而 trim15 的窗口是**全局绝对秒**（卖点词 → 句子 → 全局秒）⇒
    # 拿全局时间去切局部素材 ⇒ 越界 ⇒ 切出 261 字节空 mp4（27/41 组失败）。
    # ⇒ 按 RES-023 的 A/B 口径，直接从**源视频**按全局时间切。
    source = ws.raw / f"{ws.session_id}.mp4"
    if not source.exists():
        raise HardFailure(f"缺少源视频 {source}。请先跑 download 步骤")

    sentence_tuples = _sentences_as_tuples(sentences)
    rows: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0
    skipped = 0

    for group in kept_groups:
        style_index = group.style_index
        material = source  # ⚠️ 源视频（全局时间轴）—— 不是局部组素材
        dest = out_dir / f"group{style_index:02d}_精剪.mp4"
        dense_pick: _DensePick | None = None

        if cfg.style == "dense":
            # ── dense 风格：卖点锚定子句精剪 + 硬切快接（plan §6.6 / 2026-12-19）──
            dense_pick = _dense_pick_sentences(
                group=group,
                sentences=dense_sentences,
                group_start=group.start,
                group_end=group.end,
                timeline=timeline,
            )
            if not dense_pick.parts:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    "组内卖点未锚到合格子句（未命中/跨组子句被吸附丢弃/拼接总时长<15s）—— 跳过（不猜）",
                )
                skipped += 1
                continue
            parts = dense_pick.parts
        else:
            # ── original 风格：组内 Top3 卖点 × 15s 滑窗（回归基线，勿动）──
            # Top3 卖点（口径同 subcopy）
            try:
                refs = select_top_selling_points(
                    units,
                    group,
                    top_n=cfg.top_selling_points,
                )
            except Exception as exc:  # pragma: no cover - 防御
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    f"取卖点失败，跳过：{exc}",
                )
                failed += 1
                continue

            if not refs:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    "组内无卖点词（Top3 为空）—— 跳过精剪（**不猜**）",
                )
                skipped += 1
                continue

            # ── 15s 滑窗（吸附句边界）+ 去重叠 ──────────────────────
            plan_obj = plan_trim_windows(
                [(r.word, r.start, r.end) for r in refs],
                sentence_tuples,
                window_seconds=cfg.window_seconds,
                max_seconds=cfg.max_seconds,
            )
            # ⚠️ **吸附越界的回落** —— 句子粒度可能很长（实测 37s/句），
            # `_snap_start` 把起点吸到句首后**整个窗口落到组外**（实测 group 1：
            # snapped 337.05-367.05 全在组区间 [374.5,405.9] 之前）。
            # ⇒ 该卖点的窗口整体越界时，**回落到吸附前的 source 窗口**
            # （source 在组内），而不是把该组整个丢掉。
            adjusted = []
            for trim in plan_obj.trims:
                s, e = trim.start, trim.end
                if e <= group.start or s >= group.end:
                    s, e = trim.source_start, trim.source_end
                s = max(s, group.start)
                e = min(e, group.end)
                if e - s >= 0.5:
                    adjusted.append(dataclasses.replace(trim, start=s, end=e))
            if adjusted:
                plan_obj = dataclasses.replace(plan_obj, trims=tuple(adjusted))

            parts = split_trim_ranges(plan_obj.trims, sentence_tuples)
            if not parts:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    "精剪窗口去重后为空 —— 跳过（**不猜**）",
                )
                skipped += 1
                continue

            # ⚠️ **clamp 到组区间** —— 吸附句首可能回溯到组外（实测：组1 起点
            # 374.5 被 `_snap_start` 吸到前一句句首 337.05，越出组区间 37s）
            # ⇒ 不 clamp 就会把**别的组的内容**剪进成片（张冠李戴）。
            clamped: list[tuple[float, float]] = []
            for start, end in parts:
                s = max(start, group.start)
                e = min(end, group.end)
                if e - s >= 0.5:  # 太短（被 clamp 截没）就不要了
                    clamped.append((s, e))
            if not clamped:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    f"精剪窗口 clamp 到组区间 [{group.start:.1f}, {group.end:.1f}] 后为空 —— 跳过",
                )
                skipped += 1
                continue
            parts = tuple(clamped)

        row = _cut_and_concat(
            material=material,
            dest=dest,
            parts=parts,
            cfg=cfg,
            out_dir=out_dir,
            style_index=style_index,
        )
        if dense_pick is not None:
            row["style"] = "dense"
            row["picked_sentences"] = len(dense_pick.parts)
            row["selling_points_hit"] = list(dense_pick.selling_points_hit)
            picked_seconds = round(sum(e - s for s, e in dense_pick.parts), 3)
            row["picked_seconds"] = picked_seconds
            # 缩水余量目标 ≥20s；不足时**标注**并仍产出（≥15s 才产出，不补闲聊句）
            row["short_of_target"] = picked_seconds < _DENSE_TARGET_SECONDS
        rows.append(row)
        if row["status"] == "ok":
            succeeded += 1
        else:
            failed += 1
            report.warning(
                "trim15concat",
                f"group{style_index:02d}",
                f"精剪失败：{row.get('message', '')}",
            )

    report_path = out_dir / "trim_report.json"
    report_path.write_text(
        json.dumps(
            {
                "session": ws.session_id,
                "style": cfg.style,
                "window_seconds": cfg.window_seconds,
                "max_seconds": cfg.max_seconds,
                "top_selling_points": cfg.top_selling_points,
                "group_gap_seconds": cfg.group_gap_seconds,
                "max_group_duration": cfg.max_group_duration,
                "groups_total": len(kept_groups),
                "succeeded": succeeded,
                "failed": failed,
                "skipped": skipped,
                "orphan_groups": [o.style_index for o in orphan_groups],
                "min_selling_points": cfg.min_selling_points,
                "dedup_dropped": dedup_skipped,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    message = (
        f"精剪完成：成功 {succeeded} / 失败 {failed} / 跳过 {skipped}"
        f"（共 {len(kept_groups)} 组，孤组 {len(orphan_groups)}）"
    )
    return StepOutcome(
        status="warn" if failed else "ok",
        exit_code=0 if not failed else 1,
        artifacts=(report_path,),
        message=message,
    )


def _cut_and_concat(
    *,
    material: Path,
    dest: Path,
    parts: tuple[tuple[float, float], ...],
    cfg: Trim15ConcatConfig,
    out_dir: Path,
    style_index: int,
) -> dict[str, Any]:
    """切段 + concat → 一条精剪成片。

    ⚠️ **0 段 / 1 段的处理**：
    - **0 段** ⇒ 调用方已拦（不猜）。
    - **1 段** ⇒ **不 concat**（``concat_videos`` 要求 ≥2 段）—— 直接把
      那段切成成片。⚠️ **不为了凑 concat 而补段**（补了就是张冠李戴）。
    """
    from liveclip.concat import ConcatError, concat_videos
    from liveclip.cut import CutError, cut_range

    work_dir = out_dir / "_work" / f"g{style_index:02d}"
    work_dir.mkdir(parents=True, exist_ok=True)

    cut_parts: list[Path] = []
    try:
        for index, (start, end) in enumerate(parts, start=1):
            part_path = work_dir / f"p{index:02d}.mp4"
            cut_range(
                material,
                part_path,
                start=start,
                end=end,
                reencode=cfg.reencode,
                preset=cfg.preset,
                crf=cfg.crf,
            )
            cut_parts.append(part_path)
    except CutError as exc:
        return {
            "group": style_index,
            "status": "failed",
            "message": f"切段失败：{exc}",
            "parts": [list(p) for p in parts],
        }

    try:
        if len(cut_parts) == 1:
            # ⚠️ **只有 1 段 ⇒ 不 concat**（concat_videos 要求 ≥2）
            cut_parts[0].replace(dest)
            duration = round(parts[0][1] - parts[0][0], 3)
        else:
            result = concat_videos(
                cut_parts,
                dest,
                reencode=cfg.reencode,
                preset=cfg.preset,
                crf=cfg.crf,
            )
            duration = round(result.duration, 3)
    except (ConcatError, OSError) as exc:
        return {
            "group": style_index,
            "status": "failed",
            "message": f"拼接失败：{exc}",
            "parts": [list(p) for p in parts],
        }

    return {
        "group": style_index,
        "status": "ok",
        "material": str(material),
        "output": str(dest),
        "parts": [list(p) for p in parts],
        "part_count": len(parts),
        "duration": duration,
        "bytes": dest.stat().st_size if dest.exists() else 0,
    }
