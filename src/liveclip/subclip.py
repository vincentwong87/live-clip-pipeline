"""原语：按 dense_ranges 精切 —— 切点吸附句边界 + 重叠合并 + 最短阈值。

**决策依据**：[ADR-035](../../../docs/adr/035-subclip-splitting-and-dense-verdict.md)
（续切 = 按 dense_ranges 精切，dense 之外不产出；切点吸附句边界）；
[ADR-026](../../../docs/adr/026-entry-point-selection.md)（N-12：切点必须落在句边界）。

**这个模块做什么**（纯计算，零 IO、零互相 import）：

1. **吸附**（决策 2 / N-12）—— dense 边界是 LLM 给的时间点，实测 **36/56 落在句中**
   （RES-015 §2.3）⇒ 切点必须吸附到句边界，否则切在话中间。
   吸附规则**对称且可解释**：

   | 端点位置 | 起点吸附 | 终点吸附 |
   |---|---|---|
   | 落在某句**句内** | 该句**句首**（向前扩，含完整句） | 该句**句尾**（向后扩） |
   | 落在**句间空隙** | **下一句的句首**（空隙无内容，不引入前句闲聊） | **前一句的句尾**（不引入后句内容） |

2. **合并**（ADR-035「最可能错的地方」3）—— 吸附后相邻 dense 可能头尾重叠
   （实测 56 个区间里 **14 对**重叠，最大 54.5s）⇒ 重叠部分**合并去重**，
   避免切出重复素材。

   ⚠️ **合并是全局的，不分粗切段** —— 实测（RES-016）段9 与段10 的两个
   dense 区间吸附后**完全重合**（都吸到同一句话），若按段分开处理就会
   **切出两份一模一样的素材**（各 23MB）。⇒ 跨段也合并。

3. **最短阈值**（「最可能错的地方」1）—— 吸附后仍过短的子片段**丢弃并留痕**
   （先合并后判定；合并优先是因为重叠的区间本就是同一段话）。

4. **dense 之外不产出**（决策 1）—— 只有 dense 区间才有子片段，
   区间之间的空隙**不产出任何东西**（段内筛除 = 续切本身）。

⚠️ **不消费 ``verdict``**（决策 3）—— ``verdict`` 段级零区分度（RES-014），
续切只读 ``dense_ranges``。

纯计算模块：只收裸对象与数值，不 import 其他 liveclip 模块（plan §3.1）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

__all__ = [
    "DenseSpan",
    "SentenceSpan",
    "SubClipPlan",
    "SubClipPlanResult",
    "plan_subclips",
    "snap_to_sentence_boundaries",
]


@dataclass(frozen=True, slots=True)
class SentenceSpan:
    """一个句边界（**全场绝对秒**）。

    :param index: 句序号（A-2a 的 ``index``）
    :param start: 句首秒
    :param end: 句尾秒
    """

    index: int
    start: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass(frozen=True, slots=True)
class DenseSpan:
    """一个 dense 区间（**全场绝对秒** + 原始相对秒留痕）。

    :param segment_id: 所属粗切段序号
    :param index: 段内 dense 区间序号（0 起）
    :param start: 起始秒（全场绝对秒）
    :param end: 结束秒（全场绝对秒）
    :param relative_start: 起始秒（相对段起点秒，A-2b 原样）
    :param relative_end: 结束秒（相对段起点秒，A-2b 原样）
    :param selling_points: 卖点词（A-2b 判定）
    """

    segment_id: int
    index: int
    start: float
    end: float
    relative_start: float = 0.0
    relative_end: float = 0.0
    selling_points: tuple[str, ...] = ()

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass(frozen=True, slots=True)
class SubClipPlan:
    """一个子片段的切点计划（**还没切**）。

    :param segment_id: 来源粗切段序号（**主段** = 第一个来源的段号）
    :param dense_indices: 覆盖的 dense 区间**段内**序号（合并后可能不止一个）
    :param dense_refs: 覆盖的 dense 区间**完整引用**（``(段号, 段内序号)``）
    :param start: 切点起始秒（全场绝对秒，**已吸附句边界**）
    :param end: 切点结束秒（全场绝对秒，**已吸附句边界**）
    :param selling_points: 卖点词（合并时取并集）
    :param sources: 被合并/覆盖的原始 dense 区间（留痕）
    :param dense_refs: 覆盖的 dense 区间**完整引用**（``(段号, 段内序号)``）
    :param snapped_bounds: 与 ``sources`` 一一对应的**逐个**吸附后边界
        （合并后的整体边界是并集，逐个的才看得出「每个 dense 被扩张了多少」）
    """

    segment_id: int
    dense_indices: tuple[int, ...]
    start: float
    end: float
    selling_points: tuple[str, ...]
    sources: tuple[DenseSpan, ...]
    dense_refs: tuple[tuple[int, int], ...] = ()
    snapped_bounds: tuple[tuple[float, float], ...] = ()

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    @property
    def merged(self) -> bool:
        """是否由多个 dense 区间合并而来。"""
        return len(self.sources) > 1

    @property
    def segment_ids(self) -> tuple[int, ...]:
        """来源粗切段序号（去重、保序）—— 跨段合并时不止一个。"""
        out: list[int] = []
        for src in self.sources:
            if src.segment_id not in out:
                out.append(src.segment_id)
        return tuple(out)


@dataclass(frozen=True, slots=True)
class DroppedSpan:
    """被丢弃的 dense 区间（**留痕**，不许静默丢 —— N-13）。

    :param span: 原始 dense 区间
    :param reason: 丢弃原因编号（``"too_short"``）
    :param detail: 人可读说明
    :param snapped_start: 吸附后起点
    :param snapped_end: 吸附后终点
    """

    span: DenseSpan
    reason: str
    detail: str
    snapped_start: float
    snapped_end: float


@dataclass(frozen=True, slots=True)
class SubClipPlanResult:
    """续切计划的产出。

    :param clips: 子片段切点计划（按段内起点排序）
    :param dropped: 被丢弃的 dense 区间（留痕）
    """

    clips: tuple[SubClipPlan, ...]
    dropped: tuple[DroppedSpan, ...]

    @property
    def total_seconds(self) -> float:
        return sum(c.duration for c in self.clips)


def snap_to_sentence_boundaries(
    sentences: Sequence[SentenceSpan],
    start: float,
    end: float,
) -> tuple[float, float]:
    """把 ``[start, end]`` 吸附到句边界。

    规则见模块 docstring 的表格：

    - 起点落在句内 ⇒ 该句**句首**；落在句间空隙 ⇒ **下一句的句首**
    - 终点落在句内 ⇒ 该句**句尾**；落在句间空隙 ⇒ **前一句的句尾**

    :param sentences: 句边界序列（全场绝对秒，按时间升序）
    :param start: 原始起点
    :param end: 原始终点
    :returns: ``(吸附后起点, 吸附后终点)``
    """
    snapped_start = _snap_start(sentences, start)
    snapped_end = _snap_end(sentences, end)
    return snapped_start, snapped_end


def _snap_start(sentences: Sequence[SentenceSpan], t: float) -> float:
    """起点吸附。"""
    for sentence in sentences:
        if sentence.start <= t <= sentence.end:
            return sentence.start
    # 落在句间空隙（或是第一句之前）→ 下一句的句首
    for sentence in sentences:
        if sentence.start > t:
            return sentence.start
    return t


def _snap_end(sentences: Sequence[SentenceSpan], t: float) -> float:
    """终点吸附。"""
    for sentence in sentences:
        if sentence.start <= t <= sentence.end:
            return sentence.end
    # 落在句间空隙（或是最后一句之后）→ 前一句的句尾
    previous = None
    for sentence in sentences:
        if sentence.end <= t:
            previous = sentence.end
        else:
            break
    return previous if previous is not None else t


def plan_subclips(
    dense_spans: Sequence[DenseSpan],
    sentences: Sequence[SentenceSpan],
    *,
    min_duration: float = 5.0,
    merge_overlaps: bool = True,
) -> SubClipPlanResult:
    """算子片段的切点计划。

    流程：

    ```
    dense 区间（绝对秒）
      │ ① 吸附：起点 → 句首 / 终点 → 句尾（跨句时取最近边界）
      ▼
    吸附后区间
      │ ② 重叠 → 合并去重（**全局，不分段**；ADR-035「最可能错的地方」3）
      ▼
    合并后区间
      │ ③ 短于 min_duration → 丢弃并留痕
      ▼
    子片段切点计划
    ```

    ⚠️ **合并是全局的，不分粗切段** —— 段边界来自 gap 检测（静止 ≥5s），
    但**吸附会越过段边界**（dense 落在段边界附近时，吸到邻段的句），
    于是相邻两段的 dense 可能吸附成同一段话。
    实测（RES-016）：段9 与段10 各有一个 dense 吸附后**完全重合**
    ⇒ 按段分开处理会切出**两份一模一样的素材**。⇒ 跨段也合并。

    :param dense_spans: dense 区间（**全场绝对秒**）
    :param sentences: 句边界序列（全场绝对秒）
    :param min_duration: 子片段最短时长（秒）—— 短于此则丢弃留痕
    :param merge_overlaps: 是否合并重叠区间（**不分段**）
    """
    if not dense_spans:
        return SubClipPlanResult(clips=(), dropped=())

    # ── ① 吸附 ────────────────────────────────────────────────────────
    snapped: list[tuple[DenseSpan, float, float]] = []
    for span in dense_spans:
        s, e = snap_to_sentence_boundaries(sentences, span.start, span.end)
        if e < s:
            s, e = span.start, span.end
        snapped.append((span, s, e))

    # 按（起点, 段号, 段内序号）排序 —— 重叠判定靠时间顺序
    snapped.sort(key=lambda item: (item[1], item[0].segment_id, item[0].index))

    # ── ② 重叠合并（全局，不分段）────────────────────────────────────
    # groups 的元素 = (sources, 每个 source 自己的吸附边界, 并集起点, 并集终点)
    groups: list[tuple[list[DenseSpan], list[tuple[float, float]], float, float]] = []
    for span, s, e in snapped:
        if merge_overlaps and groups:
            last_sources, last_bounds, last_s, last_e = groups[-1]
            if s < last_e:
                # 重叠 ⇒ 合并（取并集）
                groups[-1] = (
                    [*last_sources, span],
                    [*last_bounds, (s, e)],
                    min(last_s, s),
                    max(last_e, e),
                )
                continue
        groups.append(([span], [(s, e)], s, e))

    # ── ③ 最短阈值 ────────────────────────────────────────────────────
    clips: list[SubClipPlan] = []
    dropped: list[DroppedSpan] = []
    for sources, bounds, s, e in groups:
        points: list[str] = []
        for span in sources:
            for point in span.selling_points:
                if point not in points:
                    points.append(point)
        plan = SubClipPlan(
            segment_id=sources[0].segment_id,
            dense_indices=tuple(span.index for span in sources),
            start=s,
            end=e,
            selling_points=tuple(points),
            sources=tuple(sources),
            dense_refs=tuple((span.segment_id, span.index) for span in sources),
            snapped_bounds=tuple(bounds),
        )
        if plan.duration < min_duration:
            dropped.append(
                DroppedSpan(
                    span=sources[0],
                    reason="too_short",
                    detail=(
                        f"吸附后 {plan.duration:.1f}s < 最短阈值 {min_duration:.1f}s"
                        f"（dense 原长 {sources[0].duration:.1f}s）"
                    ),
                    snapped_start=s,
                    snapped_end=e,
                )
            )
            continue
        clips.append(plan)

    return SubClipPlanResult(clips=tuple(clips), dropped=tuple(dropped))
