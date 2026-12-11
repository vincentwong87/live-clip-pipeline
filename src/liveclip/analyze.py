"""A-2b：LLM 理解 —— 把「段转写 + A-1 帧信号」合并成「分段 / 款边界 / 卖点密集」。

**位置**（ADR-025 决策 1、ADR-034 决策 1）：A-2a 转写之后、A-3 切入点之前。
**逐段调 LLM**（每个粗切段一次），**不整场调**。

---

## 合并语义 = 分层接棒，不是平行加权（ADR-025 决策 1/2）

| 层 | 谁做 | 产出 |
|---|---|---|
| **口播主线** | LLM 看转写文本 | `speech_good`（讲得好）—— 「这段口播是不是在有效讲卖点」 |
| **物理约束** | **本地确定性算**（A-1 已算好） | 款边界重叠 / 段时长 / 低信息 / 静止占比 |
| **视觉触发** | LLM 看帧信号字段 | `visual_trigger`（展示得好）—— 口播稀疏但画面在动时**独立触发** |

⚠️ **两个维度只作「触发条件与边界识别」，不作独立评分**（ADR-025「最可能错的地方」
第 1 条）—— 做成两个平行打分器就退回平行加权的老路。
⇒ 输出里**没有 score 字段**，只有 `keep`/`drop` + 两个布尔维度。

⚠️ **帧信号以确定性字段进 LLM，LLM 只消费不重算**（ADR-025 决策 3）。
本模块**不抽帧、不传画面**（Q40 已证视频输入不划算，ADR-031）。

---

## 款号不进 LLM（ADR-034 决策 4）

`style_boundaries` 只标「这里**疑似**换款」，**款号归属仍走 `match.py` 飞书图库**
（ADR-007）。误标只影响候选数，不污染款号。

---

## 卖点密集分两层（ADR-025 决策 4）

| 层 | 谁做 | 作用 |
|---|---|---|
| **粗层** | 本地统计：STD-005 正词表（= 卖点词表，ADR-027 决策 4）在段内的命中词 | **输入线索** —— 告诉 LLM「这段提到了哪些面料词」 |
| **精层** | LLM 判定 | **产出** `dense_ranges[]` —— 「这段口播在有效讲卖点」 |

⚠️ 粗层**不能单独当结论** —— 「很显白」是卖点、「今天天气不错」不是，词命中分不清
（ADR-025 备选与否决理由）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from liveclip.core.config import AnalyzeConfig
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.glossary import Glossary, default_glossary

__all__ = [
    "AnalyzeClient",
    "AnalyzeError",
    "DenseRange",
    "FrameSignals",
    "SegmentAnalysis",
    "SegmentInput",
    "SubSegment",
    "TranscriptSentence",
    "build_prompt",
    "build_segment_inputs",
    "load_prescreen_segments",
    "load_transcript_sentences",
    "make_minimax_client",
    "parse_analysis_response",
    "run_analyze",
]


class AnalyzeError(RuntimeError):
    """A-2b 分析失败（输入缺失 / LLM 调用失败 / 输出无法解析）。"""


# ══════════════════════════════════════════════════════════════════════════
# 输入数据结构
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class FrameSignals:
    """A-1 落盘的帧信号（**确定性字段，LLM 只消费不重算**，ADR-025 决策 3）。

    ⚠️ **字段名逐字取自 `liveclip/prescreen.py` 的 `signals` dict**（ADR-034
    「最可能错的地方」第 3 条：不许凭文档臆想字段名）：

    | 键 | 含义 |
    |---|---|
    | `duration` | 段时长（秒） |
    | `static_ratio` | 静止占比（连续静止时长占比） |
    | `dark_ratio` | 暗帧占比 |
    | `flat_ratio` | 纯色帧占比 |
    | `low_info_ratio` | 低信息（暗场/纯色）占比 |
    | `style_overlap_count` | 与款边界的重叠个数 |

    缺字段 ⇒ 填 0.0 并**不报错**（信号是辅助信息，不该因此让整段分析失败）。
    """

    duration: float = 0.0
    static_ratio: float = 0.0
    dark_ratio: float = 0.0
    flat_ratio: float = 0.0
    low_info_ratio: float = 0.0
    style_overlap_count: float = 0.0

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FrameSignals:
        """从 A-1 的 ``signals`` dict 构造。**缺字段填 0.0，不报错**。"""
        def num(key: str) -> float:
            value = raw.get(key, 0.0)
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0

        return cls(
            duration=num("duration"),
            static_ratio=num("static_ratio"),
            dark_ratio=num("dark_ratio"),
            flat_ratio=num("flat_ratio"),
            low_info_ratio=num("low_info_ratio"),
            style_overlap_count=num("style_overlap_count"),
        )

    def to_prompt_lines(self) -> list[str]:
        """转成 prompt 里的确定性字段行。"""
        return [
            f"- 段时长：{self.duration:.1f} 秒",
            f"- 静止占比：{self.static_ratio:.1%}（画面长时间不动的比例）",
            f"- 暗场占比：{self.dark_ratio:.1%}",
            f"- 纯色占比：{self.flat_ratio:.1%}",
            f"- 低信息占比：{self.low_info_ratio:.1%}（黑场/纯色画面比例）",
            f"- 与已知款边界的重叠数：{self.style_overlap_count:.0f}",
        ]


@dataclass(frozen=True, slots=True)
class TranscriptSentence:
    """转写里的一句（**全场绝对秒**）。"""

    start: float
    end: float
    text: str

    @property
    def text_corrected(self) -> str:
        """STD-005 词表层校正后的文本（A-2a 已算好，落盘在 ``text_corrected``）。

        ⚠️ 本字段是**别名** —— 构造时传入的 ``text`` 就是校正后的文本。
        """
        return self.text


@dataclass(frozen=True, slots=True)
class SegmentInput:
    """送 LLM 的一个粗切段（**已脱敏**：不含款号，ADR-034 决策 4）。

    :param segment_id: 粗切段序号（A-1 的 ``index``）
    :param start: 段起始秒（**全场绝对秒**）
    :param end: 段结束秒（全场绝对秒）
    :param signals: A-1 的帧信号
    :param sentences: 段内的转写句（全场绝对秒）
    :param selling_point_hits: 粗层卖点词命中（STD-005 正词表）
    :param decision: A-1 的判定（``kept`` / ``flagged``）
    :param reasons: A-1 的原因编号（如 ``("F2",)``）
    """

    segment_id: int
    start: float
    end: float
    signals: FrameSignals
    sentences: tuple[TranscriptSentence, ...] = ()
    selling_point_hits: tuple[str, ...] = ()
    decision: str = ""
    reasons: tuple[str, ...] = ()

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    @property
    def speech_chars(self) -> int:
        """段内口播字数（粗判「口播稀疏」的输入线索）。"""
        return sum(len(s.text) for s in self.sentences)


@dataclass(frozen=True, slots=True)
class SubSegment:
    """段内续切（一个粗切段里的多个语义单元）。**相对段起点秒**。"""

    start: float
    end: float
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "label": self.label,
        }


@dataclass(frozen=True, slots=True)
class DenseRange:
    """卖点密集区间（**精层，LLM 判定**）。**相对段起点秒**。"""

    start: float
    end: float
    selling_points: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "selling_points": list(self.selling_points),
        }


@dataclass(frozen=True, slots=True)
class SegmentAnalysis:
    """一个粗切段的分析结果（ADR-034 决策 3 的输出契约）。

    ⚠️ **没有 score 字段** —— 两维度只作触发与边界识别，不作独立评分
    （ADR-025「最可能错的地方」第 1 条）。
    """

    segment_id: int
    verdict: str = "keep"
    verdict_reason: str = ""
    speech_good: bool = False
    visual_trigger: bool = False
    sub_segments: tuple[SubSegment, ...] = ()
    style_boundaries: tuple[float, ...] = ()
    dense_ranges: tuple[DenseRange, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "verdict": self.verdict,
            "verdict_reason": self.verdict_reason,
            "speech_good": self.speech_good,
            "visual_trigger": self.visual_trigger,
            "sub_segments": [s.to_dict() for s in self.sub_segments],
            "style_boundaries": [round(b, 3) for b in self.style_boundaries],
            "dense_ranges": [d.to_dict() for d in self.dense_ranges],
        }


#: LLM 客户端签名 —— ``(prompt 文本) -> 原始输出文本``
AnalyzeClient = Callable[[str], str]


# ══════════════════════════════════════════════════════════════════════════
# 输入装配
# ══════════════════════════════════════════════════════════════════════════


def load_prescreen_segments(path: Path) -> list[dict[str, Any]]:
    """读 A-1 的 ``prescreen.json`` → 存活段列表。

    **只取 ``kept`` / ``flagged``**（``rejected`` 的段已被软删除到
    ``clips/_rejected/``，不该再进 LLM）。

    :raises AnalyzeError: 文件不存在 / JSON 非法 / 根节点不是对象
    """
    if not path.exists():
        raise AnalyzeError(f"缺少预筛结果 {path}，请先跑 prescreen 步骤")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AnalyzeError(f"预筛结果读取失败：{path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise AnalyzeError(f"预筛结果根节点必须是对象：{path}")

    out: list[dict[str, Any]] = []
    for row in payload.get("segments", []) or []:
        if not isinstance(row, dict):
            continue
        decision = str(row.get("decision", "") or "")
        if decision == "rejected":
            continue
        out.append(row)
    if not out:
        raise AnalyzeError(f"{path} 里没有存活段（kept/flagged）—— 无可分析的段")
    return out


def load_transcript_sentences(path: Path) -> tuple[TranscriptSentence, ...]:
    """读 A-2a 的 ``transcript.json`` → 句级转写（**用 ``text_corrected``**）。

    :raises AnalyzeError: 文件不存在 / JSON 非法
    """
    if not path.exists():
        raise AnalyzeError(f"缺少转写结果 {path}，请先跑 asr 步骤")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AnalyzeError(f"转写结果读取失败：{path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise AnalyzeError(f"转写结果根节点必须是对象：{path}")

    out: list[TranscriptSentence] = []
    for row in payload.get("sentences", []) or []:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text_corrected", "") or row.get("text", "") or "")
        if not text:
            continue
        out.append(
            TranscriptSentence(
                start=float(row.get("start", 0.0) or 0.0),
                end=float(row.get("end", 0.0) or 0.0),
                text=text,
            )
        )
    return tuple(out)


def build_segment_inputs(
    prescreen_segments: Sequence[dict[str, Any]],
    sentences: Sequence[TranscriptSentence],
    *,
    glossary: Glossary | None = None,
) -> list[SegmentInput]:
    """把 A-1 段 + 转写句装配成送 LLM 的输入。

    :param prescreen_segments: A-1 的存活段（每项含 ``index/start/end/signals/decision/reasons``）
    :param sentences: 全场句级转写
    :param glossary: 术语表（粗层卖点词命中用）。``None`` = 内置基线表
    """
    table = glossary or default_glossary()
    canonical = table.canonical_words()

    out: list[SegmentInput] = []
    for row in prescreen_segments:
        try:
            start = float(row.get("start", 0.0) or 0.0)
            end = float(row.get("end", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        raw_signals = row.get("signals")
        signals = FrameSignals.from_dict(raw_signals if isinstance(raw_signals, dict) else {})

        in_segment = tuple(s for s in sentences if s.start < end and s.end > start)
        joined = "".join(s.text for s in in_segment)
        hits = tuple(word for word in canonical if word in joined)

        reasons_raw = row.get("reasons") or []
        reasons = tuple(str(r) for r in reasons_raw) if isinstance(reasons_raw, list) else ()

        out.append(
            SegmentInput(
                segment_id=int(row.get("index", 0) or 0),
                start=start,
                end=end,
                signals=signals,
                sentences=in_segment,
                selling_point_hits=hits,
                decision=str(row.get("decision", "") or ""),
                reasons=reasons,
            )
        )
    return out


# ══════════════════════════════════════════════════════════════════════════
# Prompt
# ══════════════════════════════════════════════════════════════════════════

ANALYZE_PROMPT_TEMPLATE = """你是直播切片的**内容分析师**（东南亚市场，丝绸 / 宋锦 / 香云纱类目）。

【任务】
分析下面这一段直播，判断：这段**值不值得继续做切片**，以及在段内做哪些切分。

【判定语义（务必分清）】
1. `speech_good`（讲得好）= 这段口播**在有效讲卖点**（讲面料、工艺、搭配、穿着场景）。
   闲聊、欢迎新观众、催单、重复上一句、纯口水话 ⇒ 不是。
2. `visual_trigger`（展示得好）= **口播稀疏但画面在动** —— 画面有实拍动作
   （试穿、走动、面料垂坠特写）但主播没在讲，这段**仍然值得保留**，不要因为
   「没讲什么」就 drop。
   ⇒ **两个维度是独立的**：口播稀疏 + 画面在动 ⇒ `speech_good=false` 但
   `visual_trigger=true`，`verdict` 应该是 `keep`。
3. `verdict` = `keep`（值得继续做切片）/ `drop`（不值得）。
   **`speech_good` 或 `visual_trigger` 任一为真 ⇒ `keep`**。
   只有两者都假（口播是废话、画面也基本不动）才 `drop`。

【时间基准（重要）】
- 所有 `start` / `end` 一律用**相对本段起点的秒数**（0 = 本段第一秒）。
- 下面「口播转写」每行前面的时间**已经是相对秒**，直接引用，**不要再减一次**。
- 区间必须落在 `0` 到 `{duration:.1f}` 之间。

【款边界】
- `style_boundaries`：本段内**疑似换款**的时间点（相对秒，可多个）。
  只标「这里像是在换款」，**不要下结论说换了款**，**更不要写款号**。
  - 「讲完了 A 款、开始讲 B 款」⇒ 标换款点。
  - 「把 A 款的一个卖点换个说法再讲」⇒ **不是**换款，不要标。

【卖点密集】
- `dense_ranges`：口播**在有效讲卖点**的区间（相对秒）。
  - `selling_points` = 这段里主播讲的具体卖点词（如「薯莨染色」「三蒸三晒」
    「手工盘扣」），**照抄主播说的词**，不要自己发挥。
  - 「很显白」这种泛泛的话**不算**卖点。
  - 整段都没有有效卖点 ⇒ 输出空数组 `[]`。

【续切】
- `sub_segments`：本段内语义明显不同的子单元（相对秒 + 一句话标签）。
  整段只有一个话题 ⇒ 输出空数组 `[]`。

【输出】
**严格输出一个 JSON 对象**，不要任何解释文字、不要 Markdown 代码块、不要前后缀：
{{"segment_id": {segment_id}, "verdict": "keep", "verdict_reason": "一句话理由",
  "speech_good": true, "visual_trigger": false,
  "sub_segments": [{{"start": 0, "end": 0, "label": "子单元标签"}}],
  "style_boundaries": [],
  "dense_ranges": [{{"start": 0, "end": 0, "selling_points": ["卖点词"]}}]}}
"""


def build_prompt(segment: SegmentInput) -> str:
    """组装逐段 prompt。

    ⚠️ **素材里没有款号**（ADR-034 决策 4）—— 只说「讲了什么」，不说「生意怎么样」。
    """
    lines = [
        ANALYZE_PROMPT_TEMPLATE.format(
            segment_id=segment.segment_id,
            duration=segment.duration,
        ),
        "",
        "【本段信息】",
        f"- 段序号：{segment.segment_id}",
        f"- 本段时长：{segment.duration:.1f} 秒",
        f"- 本段全场绝对秒：{segment.start:.1f} - {segment.end:.1f}",
    ]
    if segment.decision:
        lines.append(f"- 本地预筛判定：{segment.decision}"
                     + (f"（原因 {', '.join(segment.reasons)}）" if segment.reasons else ""))
    lines.append(f"- 口播字数：{segment.speech_chars}")

    lines.append("")
    lines.append("【画面物理信号】（本地确定性算出来的，直接用，不要自己重算）")
    lines.extend(segment.signals.to_prompt_lines())

    lines.append("")
    lines.append("【粗层线索：口播里出现过的面料/卖点词】（只是线索，不是结论）")
    if segment.selling_point_hits:
        lines.append("、".join(segment.selling_point_hits))
    else:
        lines.append("（本段没有命中术语表里的词）")

    lines.append("")
    lines.append("【口播转写】（每行前面的时间**已经是相对本段起点的秒数**，直接用，不要再换算）")
    if not segment.sentences:
        lines.append("（本段没有转写内容 —— 这段基本没讲话）")
    else:
        for sentence in segment.sentences:
            # ⚠️ 句子可能**跨越段边界**（句首在段起点之前）⇒ 相对秒为负
            # ⇒ 夹到 [0, duration]，避免模型拿到负数区间。
            relative = min(max(sentence.start - segment.start, 0.0), segment.duration)
            lines.append(f"[{relative:.1f}s] {sentence.text}")

    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════════════════
# 调用与解析
# ══════════════════════════════════════════════════════════════════════════


def make_minimax_client(model_id: str = "MiniMax-M4", max_tokens: int = 8000) -> AnalyzeClient:
    """造一个复用 ``match.call_llm`` 的客户端（**不新增依赖**）。

    ⚠️ ``max_tokens`` ≥8000 —— 实测 3000 时 reasoning token 撞上限、
    content 返回空（ADR-007 代价表）。
    """
    from liveclip.match import call_llm

    def _client(prompt: str) -> str:
        return call_llm(
            [{"type": "text", "text": prompt}],
            model_id=model_id,
            max_tokens=max_tokens,
        )

    return _client


def parse_analysis_response(
    raw: str,
    segment_id: int,
    *,
    segment_start: float = 0.0,
    segment_duration: float | None = None,
) -> SegmentAnalysis:
    """解析模型输出 → :class:`SegmentAnalysis`。

    **容错点**（ADR-034 代价表）：
    - ```json 代码块包裹 → 剥掉
    - 前后有解释文字 → 只抠中间那段 JSON
    - 缺字段 → 填默认值（**不因此失败**）
    - ``style_boundaries`` 写成数字数组或对象数组 → 都接受
    - **时间基准写成全场绝对秒** → 自动换算成相对段起点秒（见
      :func:`_normalize_time`）

    :param segment_start: 本段的**全场绝对**起始秒（用于时间基准归一化）
    :param segment_duration: 本段时长（秒）。``None`` = 不做归一化
    :raises AnalyzeError: 根本不是 JSON
    """
    payload = _extract_json(raw)
    if payload is None:
        raise AnalyzeError(f"模型输出无法解析为 JSON：{raw[:200]}")

    verdict = str(payload.get("verdict", "keep") or "keep").strip().lower()
    if verdict not in ("keep", "drop"):
        verdict = "keep"

    # ── 第一遍：原样收集全部时间值 ──────────────────────────────────
    raw_sub: list[tuple[float, float, str]] = []
    for row in payload.get("sub_segments", []) or []:
        if not isinstance(row, dict):
            continue
        try:
            start = float(row.get("start", 0.0) or 0.0)
            end = float(row.get("end", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        raw_sub.append((start, end, str(row.get("label", "") or "")))

    raw_boundaries: list[float] = []
    for item in payload.get("style_boundaries", []) or []:
        value: float | None = None
        if isinstance(item, dict):
            try:
                value = float(item.get("start", 0.0) or 0.0)
            except (TypeError, ValueError):
                value = None
        elif isinstance(item, (int, float)):
            value = float(item)
        elif isinstance(item, str):
            try:
                value = float(item)
            except ValueError:
                value = None
        if value is not None:
            raw_boundaries.append(value)

    raw_dense: list[tuple[float, float, tuple[str, ...]]] = []
    for row in payload.get("dense_ranges", []) or []:
        if not isinstance(row, dict):
            continue
        try:
            start = float(row.get("start", 0.0) or 0.0)
            end = float(row.get("end", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        raw_points = row.get("selling_points", []) or []
        if isinstance(raw_points, str):
            raw_points = [raw_points]
        points = tuple(str(p).strip() for p in raw_points if str(p).strip())
        raw_dense.append((start, end, points))

    # ── 第二遍：整段判定时间基准 → 归一化 ───────────────────────────
    all_times = [
        value
        for start, end, _ in raw_sub
        for value in (start, end)
    ] + raw_boundaries + [
        value for start, end, _ in raw_dense for value in (start, end)
    ]
    absolute = _detect_absolute_times(
        all_times, segment_start, segment_duration
    )

    sub_segments = [
        SubSegment(
            start=_normalize_time(
                start, segment_start, segment_duration, absolute=absolute
            ),
            end=_normalize_time(
                end, segment_start, segment_duration, absolute=absolute
            ),
            label=label,
        )
        for start, end, label in raw_sub
    ]
    boundaries = [
        _normalize_time(
            value, segment_start, segment_duration, absolute=absolute
        )
        for value in raw_boundaries
    ]
    dense = [
        DenseRange(
            start=_normalize_time(
                start, segment_start, segment_duration, absolute=absolute
            ),
            end=_normalize_time(
                end, segment_start, segment_duration, absolute=absolute
            ),
            selling_points=points,
        )
        for start, end, points in raw_dense
    ]

    return SegmentAnalysis(
        segment_id=int(payload.get("segment_id", segment_id) or segment_id),
        verdict=verdict,
        verdict_reason=str(payload.get("verdict_reason", "") or "").strip(),
        speech_good=_as_bool(payload.get("speech_good")),
        visual_trigger=_as_bool(payload.get("visual_trigger")),
        sub_segments=tuple(sub_segments),
        style_boundaries=tuple(boundaries),
        dense_ranges=tuple(dense),
    )


def _detect_absolute_times(
    values: Sequence[float],
    segment_start: float,
    segment_duration: float | None,
) -> bool:
    """判断模型给的时间是**全场绝对秒**还是**相对段起点秒**。

    **为什么要兜这一层**：契约要求输出相对段起点秒（ADR-034），但模型可能
    直接抄素材里的绝对秒。段 1 起点为 0 时两者相同（看不出来），段 2 起点
    401s 时整段偏移 401s ⇒ 全部越界。

    **判据（整段一致，不能单点判）**：
    - 相对秒必然落在 ``[0, 段时长]``；绝对秒落在 ``[段起点, 段起点+段时长]``
    - 段起点 > 0 时两区间**可能重叠**（段 2：绝对 [401,914] vs 相对 [0,513]）
      ⇒ 单点阈值分不开
    - ⇒ 用**整段一致性**：该段所有时间值都 ``>= 段起点`` ⇒ 判为绝对秒
      （相对秒里几乎不可能全部落在段起点之后）
    - 额外判据：所有值都 ``> 段时长`` ⇒ 只可能是绝对秒（相对秒超不出段长）

    :param values: 该段模型给出的全部时间值
    :param segment_start: 本段全场绝对起始秒
    :param segment_duration: 本段时长。``None`` = 不判定
    :return: True = 是绝对秒，应减去段起点
    """
    if segment_duration is None or not values or segment_start <= 0:
        return False
    # 一致性校验：换算成相对秒后必须**仍落在本段内**
    shifted = [value - segment_start for value in values]
    if not all(0.0 <= value <= segment_duration for value in shifted):
        return False
    if all(value > segment_duration for value in values):
        return True
    if not all(value >= segment_start for value in values):
        return False
    # ⚠️ **重叠区歧义**：段起点 < 段时长时，相对秒也可能落在段起点之后
    # （例：段起点 401、时长 513，相对秒 450 落在 [401,513] 重叠区）。
    # ⇒ 换算后会变成 49 —— 但如果原值其实是相对秒，这就是错的。
    # **无法从数值区分** ⇒ 保守：只有当该段给了**多个**时间值且
    # 全部 ≥ 段起点时，才判绝对秒（多个值一致偏后 ⇒ 更可能是整体偏移）。
    return len(values) >= 2


def _normalize_time(
    value: float,
    segment_start: float,
    segment_duration: float | None,
    *,
    absolute: bool = False,
) -> float:
    """把模型给的时间归一成**相对段起点秒**（契约要求，ADR-034）。

    :param value: 模型给的时间
    :param segment_start: 本段全场绝对起始秒
    :param segment_duration: 本段时长。``None`` = 不做归一化，只夹负数
    :param absolute: 该值是否被判为**全场绝对秒**（由
        :func:`_detect_absolute_times` 整段判定）
    :return: 相对段起点秒
    """
    if absolute and segment_duration is not None:
        value = value - segment_start
    if segment_duration is None:
        return max(value, 0.0)
    return min(max(value, 0.0), segment_duration)


def _as_bool(value: Any) -> bool:
    """LLM 可能返回 ``true`` / ``"true"`` / ``"是"`` / ``1`` —— 都认。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "是", "1")
    return False


def _extract_json(raw: str) -> dict[str, Any] | None:
    """从模型输出里抠出 JSON 对象（容忍 ```json 包裹与前后缀文字）。"""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


# ══════════════════════════════════════════════════════════════════════════
# 编排
# ══════════════════════════════════════════════════════════════════════════


def run_analyze(
    ws: Workspace,
    cfg: AnalyzeConfig,
    report: ReportWriter,
    *,
    client: AnalyzeClient | None = None,
    dry_run: bool = False,
) -> StepOutcome:
    """跑一遍 A-2b LLM 理解。

    :param ws: :class:`~liveclip.core.workspace.Workspace`
    :param cfg: :class:`~liveclip.core.config.AnalyzeConfig`
    :param report: :class:`~liveclip.core.report.ReportWriter`
    :param client: LLM 客户端。``None`` ⇒ 用 MiniMax 既有客户端
    :param dry_run: True 时**不调 LLM、不落盘**，只打印将要分析什么
    """
    from liveclip.core.errors import HardFailure

    seg_dir = ws.segments
    transcript_path = seg_dir / "transcript.json"
    prescreen_path = seg_dir / "prescreen.json"

    if not transcript_path.exists():
        raise HardFailure(f"缺少转写结果 {transcript_path}，请先跑 asr 步骤")
    if not prescreen_path.exists():
        raise HardFailure(f"缺少预筛结果 {prescreen_path}，请先跑 prescreen 步骤")

    try:
        prescreen_segments = load_prescreen_segments(prescreen_path)
        sentences = load_transcript_sentences(transcript_path)
    except AnalyzeError as exc:
        raise HardFailure(str(exc)) from exc

    from liveclip.glossary import load_glossary

    glossary = load_glossary()
    segments = build_segment_inputs(prescreen_segments, sentences, glossary=glossary)
    if not segments:
        raise HardFailure(f"{prescreen_path} 里没有可分析的存活段")

    if dry_run:
        for segment in segments:
            print(
                f"[dry-run] 段 {segment.segment_id} ｜ {segment.duration:.0f}s ｜ "
                f"{len(segment.sentences)} 句 ｜ 卖点词命中 {len(segment.selling_point_hits)}"
            )
        return StepOutcome(
            status="ok",
            exit_code=0,
            message=f"（dry-run）{len(segments)} 段待分析",
        )

    llm = client or make_minimax_client(cfg.model, cfg.max_tokens)

    results: list[SegmentAnalysis] = []
    failed = 0
    for segment in segments:
        prompt = build_prompt(segment)
        last_error = ""
        for _attempt in range(cfg.max_retry + 1):
            try:
                raw = llm(prompt)
            except Exception as exc:
                last_error = f"调用失败：{exc}"
                continue
            try:
                results.append(
                    parse_analysis_response(
                        raw,
                        segment.segment_id,
                        segment_start=segment.start,
                        segment_duration=segment.duration,
                    )
                )
                last_error = ""
                break
            except AnalyzeError as exc:
                last_error = str(exc)
        else:
            pass
        if last_error:
            failed += 1
            report.local_failure(
                "analyze",
                f"segment_{segment.segment_id}",
                f"LLM 分析失败（已重试 {cfg.max_retry} 次）：{last_error}",
            )
            continue
        result = results[-1]
        report.success(
            "analyze",
            f"segment_{segment.segment_id}",
            f"{result.verdict}（{result.verdict_reason}）"
            f"｜讲得好 {result.speech_good}、展示得好 {result.visual_trigger}"
            f"｜卖点密集 {len(result.dense_ranges)} 段、换款候选 {len(result.style_boundaries)} 个",
            verdict=result.verdict,
            speech_good=result.speech_good,
            visual_trigger=result.visual_trigger,
            dense_count=len(result.dense_ranges),
            style_boundary_count=len(result.style_boundaries),
        )

    out_path = seg_dir / "analysis_llm.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": "a2b-llm",
        "model": cfg.model,
        "segments": [item.to_dict() for item in results],
    }
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    kept = sum(1 for item in results if item.verdict == "keep")
    return StepOutcome(
        status="warn" if failed else "ok",
        exit_code=0,
        artifacts=(out_path,),
        message=(
            f"分析 {len(results)} 段：保留 {kept}、丢弃 {len(results) - kept}"
            f"（失败 {failed} 段）"
        ),
    )
