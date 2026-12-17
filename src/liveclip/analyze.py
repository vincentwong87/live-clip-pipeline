"""A-2b：LLM 理解 —— 把「段转写」变成「卖点密集区间」。

**位置**（ADR-025 决策 1、ADR-034 决策 1）：A-2a 转写之后、A-3 切入点之前。
**逐段调 LLM**（每个粗切段一次），**不整场调**。

---

## 瘦契约（ADR-034 / ADR-035「瘦契约修订」，prompt §11）

A-2b 每次调用输出 7 字段，下游**只消费 `dense_ranges`** 1 个
（``steps/subclip.py`` / ``steps/entrypoint.py`` 都只读它）。

其余 6 字段（``verdict`` / ``verdict_reason`` / ``speech_good`` /
``visual_trigger`` / ``sub_segments`` / ``style_boundaries``）
既下游不消费、又 RES-014 已证段级无区分度（11/11 全 keep）⇒ 是白烧的
output + reasoning token。

⇒ **输出契约收敛为 1 字段**；连带砍掉**只为 ``visual_trigger`` 服务的帧信号输入**
（帧信号不参与「口播讲卖点」判定）。

⚠️ **「保留 / 丢弃」的统计口径同步改**：`dense_ranges` 非空 = keep
（等价关系，ADR-035 决策 3 已定）。⚠️ **下游不消费 verdict 这条不变** ——
本模块不再产出它。

---

## 款号不进 LLM（ADR-034 决策 4）

`style_boundaries` **已彻底移除**（本模块不再产出，``copy.py`` 也不再读）——
数据复查证它是幻影（既漏标又错标：款9横跨 628s 塞 13 卖点）。
款号归属仍走 ``match.py`` 飞书图库（ADR-007）。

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
    "SegmentAnalysis",
    "SegmentInput",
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

    ⚠️ **没有帧信号字段**（prompt §11.2 第 2/3 点）—— 帧信号只服务
    ``visual_trigger``，瘦契约后该字段不存在 ⇒ 信号不进 prompt、也不进结构。
    帧信号本身仍由 A-1 落盘（``frame_signals.json``），别的步骤要用照样能读。

    :param segment_id: 粗切段序号（A-1 的 ``index``）
    :param start: 段起始秒（**全场绝对秒**）
    :param end: 段结束秒（全场绝对秒）
    :param sentences: 段内的转写句（全场绝对秒）
    :param selling_point_hits: 粗层卖点词命中（STD-005 正词表）
    :param decision: A-1 的判定（``kept`` / ``flagged``）
    :param reasons: A-1 的原因编号（如 ``("F2",)``）
    """

    segment_id: int
    start: float
    end: float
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
    """一个粗切段的分析结果（**瘦契约**：只有 2 个字段）。

    ⚠️ **没有 score 字段** —— 两维度只作触发与边界识别，不作独立评分
    （ADR-025「最可能错的地方」第 1 条）。
    ⚠️ **没有 verdict / speech_good / visual_trigger / sub_segments /
    style_boundaries**（prompt §11.2 第 3 点）—— 下游不消费 + 段级无区分度。
    ⇒ 「保留 / 丢弃」的判据 = **``dense_ranges`` 非空**（ADR-035 决策 3）。
    """

    segment_id: int
    dense_ranges: tuple[DenseRange, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "dense_ranges": [d.to_dict() for d in self.dense_ranges],
        }

    @property
    def kept(self) -> bool:
        """本段是否「保留」= **dense_ranges 非空**（瘦契约后的统计口径）。"""
        return bool(self.dense_ranges)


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
分析下面这一段直播，找出**口播在有效讲卖点**的区间。

【判定语义】
`dense_ranges`：本段内口播在有效讲卖点的区间（相对秒）。
- **一个 dense 只覆盖一个话题/卖点维度**（如「讲面料」是一段、「讲做工」是另一段、
  「讲搭配」又是另一段），**不要**把连续十几个话题挤进同一个 dense。
- 主播话题切换处就是 dense 的边界 —— 一段讲货话术可以拆成多个 dense，
  每个 dense 一个话题、配它自己的 `selling_points`。
- 判据：一个 dense 只讲一个维度（面料/做工/版型/上身/功能/搭配其一），同一维度下可以有多个近义卖点词（如「顶配料子/四锦角踝/镂空/四锦绞罗」都是面料），不因词多而拆。
- `selling_points` = 这段里主播讲的**具体卖点词/短语**，照抄主播原话，不要自己发挥。
- 卖点**不止面料/工艺**，以下维度出现就标（⚠️ 不要只标面料一类）：
  面料材质（四锦角踝、真丝、欧根纱）／做工细节（荷叶边领子、珠珠、手工盘扣）／
  版型（收腰、A字）／上身效果（显瘦、优雅、显高）／功能（透气、耐穿）／
  搭配（配裙子、包臀裙、好搭）
- 「好看」「不错」这种没信息的词不算；有具体指向的（显瘦、配包臀裙）算。
- 讲的是**价格 / 成本 / 供应商 / 售后** ⇒ 不是卖点。
- 整段都没有有效卖点 ⇒ 输出空数组 `[]`。
- ⚠️ **只输出 `dense_ranges`** —— 不要给 keep/drop 结论、不要给理由、
  不要给「讲得好 / 展示得好」的判断、不要给段内切分、不要给换款点。

【时间基准（重要）】
- 所有 `start` / `end` 一律用**相对本段起点的秒数**（0 = 本段第一秒）。
- 下面「口播转写」每行前面的时间**已经是相对秒**，直接引用，**不要再减一次**。
- 区间必须落在 `0` 到 `{duration:.1f}` 之间。

【输出】
**严格输出一个 JSON 对象**，不要任何解释文字、不要 Markdown 代码块、不要前后缀：
{{"segment_id": {segment_id},
  "dense_ranges": [{{"start": 0, "end": 0, "selling_points": ["卖点词"]}}]}}
"""


def build_prompt(segment: SegmentInput) -> str:
    """组装逐段 prompt（**瘦契约**：只喂转写 + 粗层线索）。

    ⚠️ **素材里没有款号**（ADR-034 决策 4）—— 只说「讲了什么」，不说「生意怎么样」。
    ⚠️ **不喂帧信号**（prompt §11.2 第 2 点）—— 帧信号只服务已删除的
    ``visual_trigger``，对「口播讲卖点」判定无用 ⇒ 砍掉即省 input token。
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
        lines.append(
            f"- 本地预筛判定：{segment.decision}"
            + (f"（原因 {', '.join(segment.reasons)}）" if segment.reasons else "")
        )
    lines.append(f"- 口播字数：{segment.speech_chars}")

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


def make_minimax_client(
    model_id: str = "MiniMax-M4",
    max_tokens: int = 8000,
    reasoning_effort: str | None = None,
) -> AnalyzeClient:
    """造一个复用 ``match.call_llm`` 的客户端（**不新增依赖**）。

    ⚠️ 输出上限 ≥8000 —— 实测 3000 时 reasoning token 撞上限、
    content 返回空（ADR-007 代价表）。

    :param reasoning_effort: 思考档位。``None`` = 不传 = 服务端默认（max）。
        ⚠️ **本任务不调它** —— prompt §4 明确「分析阶段降耗不碰」，
        分析质量（dense_ranges）是整条链路基石。参数留着是为了接口一致，
        默认值保持「不传」。
    """
    from liveclip.match import call_llm

    def _client(prompt: str) -> str:
        return call_llm(
            [{"type": "text", "text": prompt}],
            model_id=model_id,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )

    return _client


def parse_analysis_response(
    raw: str,
    segment_id: int,
    *,
    segment_start: float = 0.0,
    segment_duration: float | None = None,
) -> SegmentAnalysis:
    """解析模型输出 → :class:`SegmentAnalysis`（**瘦契约：只解析 dense_ranges**）。

    **容错点**（ADR-034 代价表）：
    - ```json 代码块包裹 → 剥掉
    - 前后有解释文字 → 只抠中间那段 JSON
    - 缺字段 → 填默认值（**不因此失败**）
    - **时间基准写成全场绝对秒** → 自动换算成相对段起点秒（见
      :func:`_normalize_time`）

    ⚠️ **只解析 ``dense_ranges``**（prompt §11.2 第 4 点）—— 其余 6 字段
    已从契约删除，模型若仍返回也**忽略**（不报错、不落盘）。
    ⚠️ **时间基准整段判定的样本只剩 dense 的时间值** —— dense 为空 ⇒
    不判基准（无值可换算）。

    :param segment_start: 本段的**全场绝对**起始秒（用于时间基准归一化）
    :param segment_duration: 本段时长（秒）。``None`` = 不做归一化
    :raises AnalyzeError: 根本不是 JSON
    """
    payload = _extract_json(raw)
    if payload is None:
        raise AnalyzeError(f"模型输出无法解析为 JSON：{raw[:200]}")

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

    # ── 整段判定时间基准 → 归一化（**只收集 dense 的时间值**）────────
    all_times = [value for start, end, _ in raw_dense for value in (start, end)]
    absolute = _detect_absolute_times(all_times, segment_start, segment_duration)

    dense = [
        DenseRange(
            start=_normalize_time(start, segment_start, segment_duration, absolute=absolute),
            end=_normalize_time(end, segment_start, segment_duration, absolute=absolute),
            selling_points=points,
        )
        for start, end, points in raw_dense
    ]

    return SegmentAnalysis(
        segment_id=int(payload.get("segment_id", segment_id) or segment_id),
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

    # ── B-3 时间轴换算（ADR-050 决策 3）：句时间戳 音频轴 → 容器轴 ──────
    # build_prompt 的 relative = sentence.start - segment.start 两轴混算 ⇒ 先换到
    # 容器轴（与 segment.start 同轴）。timeline 缺失 ⇒ 降级恒等 + 告警一次。
    from liveclip.timeline import convert_sentences, load_timeline

    timeline = load_timeline(ws.raw / f"{ws.session_id}.mp4")
    if timeline is None:
        report.warning(
            "analyze",
            "timeline",
            "缺少时间轴映射表（<raw>.timeline.json），跳过音频轴→容器轴换算（降级为现状混轴行为）",
        )
    else:
        sentences = convert_sentences(sentences, timeline)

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

    # ⚠️ **effort 默认不传** —— 分析阶段降耗本任务不碰（prompt §4），
    # 但字段留着：配了才生效，不配就是服务端默认（max）。
    llm = client or make_minimax_client(
        cfg.model,
        cfg.max_tokens,
        reasoning_effort=cfg.reasoning_effort or None,
    )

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
            f"卖点密集 {len(result.dense_ranges)} 段（{'保留' if result.kept else '丢弃'}）",
            kept=result.kept,
            dense_count=len(result.dense_ranges),
        )

    out_path = seg_dir / "analysis_llm.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": "a2b-llm",
        "model": cfg.model,
        "segments": [item.to_dict() for item in results],
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ⚠️ **统计口径 = dense_ranges 非空 = keep**（瘦契约后没有 verdict）
    kept = sum(1 for item in results if item.kept)
    return StepOutcome(
        status="warn" if failed else "ok",
        exit_code=0,
        artifacts=(out_path,),
        message=(
            f"分析 {len(results)} 段：保留 {kept}、丢弃 {len(results) - kept}（失败 {failed} 段）"
        ),
    )
