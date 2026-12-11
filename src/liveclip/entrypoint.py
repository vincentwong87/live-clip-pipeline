"""A-3 切入点选择：**句边界选点原语**（ADR-026 决策 3）。

**位置**：A-2b 之后、成片组装之前。A-3 要回答的问题是「这段从哪一句切进去当开头」。

---

## 为什么是「原语」而不是「一个函数」

ADR-026 决策 3：抽出一个可复用原语，**A-3 是它的「开头选点」应用**，
阶段 3 的「换款选点」是**同一个原语的另一个应用**（spec §6.3 已标二者同族）。

⇒ 原语内部**只做一件事**：在句边界序列里，按**注入的判据**选点。
「开头看钩子性」「换款看不切断话」这些语义**不在原语里**，由调用方注入。

因此本模块的形状是：

```python
select_entry_points(sentences, scope_start=..., scope_end=..., criteria=..., max_candidates=...)
```

- ``sentences`` —— 句边界序列（ASR 产出，**全场绝对秒**）
- ``scope_start`` / ``scope_end`` —— 选点范围（**全场绝对秒**）
- ``criteria`` —— **判据对象**（硬约束一票否决 + 钩子性只排序）
- 输出 —— 通过硬约束的候选（排序后 2–3 个）+ 被否决的候选（留痕）

## 判据分层（ADR-026 决策 2）

| 层 | 性质 | 作用 |
|---|---|---|
| 硬约束 | 一票否决 | 「不能错」—— 半句切入、语义悬空、起始废帧 |
| 钩子性 | 只排序 | 「选哪个更好」—— 信息量 / 悬念互动 / 独立性 |

⚠️ **钩子性不参与否决** —— 钩子性退化成字数/词命中是可接受的代价
（ADR-026「最可能错的地方」第 2 条）。**最终由人抽检兜底**，所以输出**多候选**
（ADR-026 决策 4）：单推荐会掩盖误判，人要看到备选才能发现「机器选的不是最好」。

## 为什么否决的候选也要落盘

被硬约束否决的候选**同样落盘**（``rejected``）——
「机器为什么不要这个」必须看得见，否则误判无法被发现（与 A-1 的淘汰留痕同一条纪律，N-13）。

纯计算模块：只收裸对象与数值，**零 IO、零模型调用、零云端调用**（plan §3.1）。
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

__all__ = [
    "CheckResult",
    "EntryCandidate",
    "EntryCriteria",
    "EntrySelection",
    "FrameCheck",
    "HardRule",
    "HookWeights",
    "RejectedCandidate",
    "SentenceBoundary",
    "SoftRule",
    "build_opening_criteria",
    "select_entry_points",
]


# ══════════════════════════════════════════════════════════════════════════
# 输入数据结构
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class SentenceBoundary:
    """一个句边界（ASR 产出，**全场绝对秒**）。

    :param index: 句序号（全场连续，1 起）
    :param start: 句起始秒（全场绝对秒）
    :param end: 句结束秒（全场绝对秒）
    :param text: 句文本（**用校正后的** —— 术语错词会连带影响卖点词命中）
    """

    index: int
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    @property
    def chars(self) -> int:
        """句字数（去空白）—— 钩子性的「信息量」粗代理。"""
        return len(re.sub(r"\s+", "", self.text))


#: 起始帧是否非废帧 —— ``f(起始秒) -> True 表示该帧不是废帧``。
#:
#: ``None`` = **信号不可得**（没扫帧 / 扫帧失败）⇒ 该硬约束**跳过**，不否决。
#: 「跳过」与「通过」在落盘里是两种状态，不可混同（否则看起来像判定过了）。
FrameCheck = Callable[[float], bool]


# ══════════════════════════════════════════════════════════════════════════
# 判据（注入对象）
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class HardRule:
    """一条硬约束 —— **不通过即否决**（ADR-026 决策 2）。

    :param name: 判据名（落盘用）
    :param predicate: ``f(句) -> bool`` —— True = 通过
    :param detail: ``f(句) -> str`` —— 通过/不通过时的人话说明
    :param skipped: 该判据是否被跳过（信号不可得时由调用方置位）
    """

    name: str
    predicate: Callable[[SentenceBoundary], bool]
    detail: Callable[[SentenceBoundary], str]
    skipped: bool = False


@dataclass(frozen=True, slots=True)
class SoftRule:
    """一条钩子性判据 —— **只做排序**，不否决。

    :param name: 判据名（落盘用）
    :param score: ``f(句) -> 0..1`` —— 越大越好（**未乘权重**）
    :param reason: ``f(句, 得分) -> str`` —— 一句话理由（命中才写）
    """

    name: str
    score: Callable[[SentenceBoundary], float]
    reason: Callable[[SentenceBoundary, float], str]


@dataclass(frozen=True, slots=True)
class EntryCriteria:
    """一组判据 —— **原语只认这个，不认「开头」语义**。

    阶段 3 的换款选点 = 另一组 :class:`EntryCriteria`（硬约束 = 不切断话，
    钩子性 = 新款信息量）⇒ 原语不用改。
    """

    hard_rules: tuple[HardRule, ...] = ()
    soft_rules: tuple[SoftRule, ...] = ()


@dataclass(frozen=True, slots=True)
class HookWeights:
    """钩子性各维度的权重（**先验，不是实测** —— ADR-026 只做粗排，人抽检兜底）。

    :param information: 信息量权重（卖点词命中 + 句长适宜）
    :param curiosity: 悬念互动权重（疑问句 / 互动称呼）
    :param independence: 独立性权重（句首不依赖上文）
    """

    information: float = 0.5
    curiosity: float = 0.3
    independence: float = 0.2


# ══════════════════════════════════════════════════════════════════════════
# 输出数据结构
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class CheckResult:
    """一条判据的判定结果（**落盘必须能看出哪条通过、哪条没通过**）。"""

    name: str
    kind: str  # "hard" | "soft"
    passed: bool
    skipped: bool = False
    detail: str = ""
    score: float | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "name": self.name,
            "kind": self.kind,
            "passed": self.passed,
            "skipped": self.skipped,
            "detail": self.detail,
        }
        if self.score is not None:
            payload["score"] = round(self.score, 4)
        return payload


@dataclass(frozen=True, slots=True)
class EntryCandidate:
    """一个候选切入点。

    :param rank: 排序（1 = 最优）
    :param sentence_index: 句序号（全场连续）
    :param start: 切入秒（**全场绝对秒**）
    :param end: 该句结束秒
    :param text: 句文本
    :param score: 钩子性总分（排序用）
    :param reason: 一句话理由（人话）
    :param checks: 逐条判据的判定结果
    """

    rank: int
    sentence_index: int
    start: float
    end: float
    text: str
    score: float
    reason: str
    checks: tuple[CheckResult, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "rank": self.rank,
            "sentence_index": self.sentence_index,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
            "score": round(self.score, 4),
            "reason": self.reason,
            "checks": [c.to_dict() for c in self.checks],
        }


@dataclass(frozen=True, slots=True)
class RejectedCandidate:
    """被硬约束否决的候选（**留痕** —— 误杀要看得见）。"""

    sentence_index: int
    start: float
    text: str
    failed: tuple[CheckResult, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "sentence_index": self.sentence_index,
            "start": round(self.start, 3),
            "text": self.text,
            "failed": [c.to_dict() for c in self.failed],
        }


@dataclass(frozen=True, slots=True)
class EntrySelection:
    """一次选点的结果。

    :param candidates: 通过硬约束的候选（按钩子性排序）
    :param rejected: 被硬约束否决的候选
    :param scope_start: 选点范围起始秒（绝对）
    :param scope_end: 选点范围结束秒（绝对）
    :param relaxed: 是否**放宽了范围**（范围内无候选句 ⇒ 扩到整个区间）
    :param considered: 参与判定的句数
    """

    candidates: tuple[EntryCandidate, ...] = ()
    rejected: tuple[RejectedCandidate, ...] = ()
    scope_start: float = 0.0
    scope_end: float = 0.0
    relaxed: bool = False
    considered: int = 0


# ══════════════════════════════════════════════════════════════════════════
# 原语
# ══════════════════════════════════════════════════════════════════════════


def select_entry_points(
    sentences: Sequence[SentenceBoundary],
    *,
    scope_start: float,
    scope_end: float,
    criteria: EntryCriteria,
    max_candidates: int = 3,
    tolerance: float = 0.5,
) -> EntrySelection:
    """在句边界序列里按注入的判据选点（**原语本体**）。

    **选点池的定义**：**起点落在选点范围内**的句子
    （``scope_start - tolerance <= start <= scope_end``）。

    ⚠️ **刻意不含「跨进范围」的那一句** —— dense 区间由 LLM 判定，起点可能落在
    某个句子中间。若把「跨进来的上一句」也算候选，切入点就会**早于 dense 起点**
    ⇒ 切片从 dense 之前的闲聊切入，A-3 的初衷（从卖点密集处起头）就废了。

    ⚠️ **但要留一点容差**（默认 0.5s）—— 实测 dense 起点的句中偏移**中位仅
    0.03s**（LLM 给的时间点与句边界本就有浮点级误差）。严格 ``>=`` 会把
    「几乎正好对齐」的句子全部误排除（实测：56 个 dense 区间里 16 个变空）。

    :param sentences: 句边界序列（全场绝对秒）
    :param scope_start: 选点范围起始秒（绝对）
    :param scope_end: 选点范围结束秒（绝对）
    :param criteria: 注入的判据
    :param max_candidates: 最多给几个候选（ADR-026 决策 4：2–3 个）
    :param tolerance: 范围起点的容差（秒）—— 见 docstring 的实测说明
    :return: 选点结果
    """
    scope = (float(scope_start), float(scope_end))
    pool = sorted(
        (s for s in sentences if scope[0] - tolerance <= s.start <= scope[1]),
        key=lambda s: s.start,
    )
    if not pool:
        return EntrySelection(scope_start=scope[0], scope_end=scope[1])

    passed: list[tuple[SentenceBoundary, float, str, tuple[CheckResult, ...]]] = []
    rejected: list[RejectedCandidate] = []

    for sentence in pool:
        results: list[CheckResult] = []
        failed: list[CheckResult] = []
        for rule in criteria.hard_rules:
            if rule.skipped:
                result = CheckResult(
                    name=rule.name,
                    kind="hard",
                    passed=True,
                    skipped=True,
                    detail="信号不可得，跳过",
                )
            else:
                ok = bool(rule.predicate(sentence))
                result = CheckResult(
                    name=rule.name,
                    kind="hard",
                    passed=ok,
                    detail=rule.detail(sentence),
                )
            results.append(result)
            if not result.passed:
                failed.append(result)

        if failed:
            rejected.append(
                RejectedCandidate(
                    sentence_index=sentence.index,
                    start=sentence.start,
                    text=sentence.text,
                    failed=tuple(failed),
                )
            )
            continue

        score = 0.0
        reasons: list[str] = []
        for soft in criteria.soft_rules:
            value = float(soft.score(sentence))
            score += value
            results.append(
                CheckResult(
                    name=soft.name,
                    kind="soft",
                    passed=value > 0.0,
                    detail=soft.reason(sentence, value),
                    score=value,
                )
            )
            if value > 0.0:
                reasons.append(soft.reason(sentence, value))

        passed.append(
            (sentence, score, "；".join(reasons), tuple(results))
        )

    # 同分时按起点靠前 —— 更贴近区间开头，语义上更「像一个开头」
    passed.sort(key=lambda item: (-item[1], item[0].start))

    candidates = tuple(
        EntryCandidate(
            rank=index,
            sentence_index=item[0].index,
            start=item[0].start,
            end=item[0].end,
            text=item[0].text,
            score=item[1],
            reason=item[2] or "通过全部硬约束",
            checks=item[3],
        )
        for index, item in enumerate(passed[: max(0, max_candidates)], start=1)
    )

    return EntrySelection(
        candidates=candidates,
        rejected=tuple(rejected),
        scope_start=scope[0],
        scope_end=scope[1],
        considered=len(pool),
    )


# ══════════════════════════════════════════════════════════════════════════
# 「开头选点」判据（**A-3 的应用**，非原语本体）
# ══════════════════════════════════════════════════════════════════════════


def build_opening_criteria(
    *,
    selling_points: Sequence[str] = (),
    hanging_openers: Sequence[str] = (),
    hanging_exceptions: Sequence[str] = (),
    weak_openers: Sequence[str] = (),
    address_words: Sequence[str] = (),
    min_chars: int = 8,
    max_chars: int = 60,
    weights: HookWeights | None = None,
    frame_check: FrameCheck | None = None,
) -> EntryCriteria:
    """构造「开头选点」判据（A-3 用）。

    **三层硬约束**（ADR-026 决策 2 的表）：

    1. **句边界** —— 天然满足（候选只在句首产生），落盘显式标注
    2. **无语义悬空** —— 句首代词/指示词词表粗筛（**只粗筛**，精确判需 LLM，
       ADR-026「最可能错的地方」第 1 条）
    3. **起始帧非废帧** —— 复用 A-1 的低信息帧信号；信号不可得时**跳过**该判据

    **三层钩子性**（只排序）：信息量 / 悬念互动 / 独立性。

    ⚠️ 词表与权重**都是业务判据** ⇒ 由调用方从 ``config.toml`` 注入
    （STD-004 §2：改值不改代码）。

    :param selling_points: 卖点词（来自 A-2b 的 ``dense_ranges[].selling_points``）
    :param hanging_openers: **强悬空词表**（句首出现即否决）
    :param hanging_exceptions: **悬空例外前缀**（句首以此开头则不算悬空）。
        用于区分**连词用法**与**指代用法**：「那么在这个基础上开发出…」
        的「那」是连词，不是指代 ⇒ 不该否决；而「那这个多少钱」的「那」是指代。
        **没有这个例外，单字词表会大量误杀**（实测：56 个 dense 区间里
        20 条被单字「那」误杀）
    :param weak_openers: **弱悬空词表**（句首出现只降独立性得分，不否决）
    :param address_words: 互动称呼（如「姐妹们」）
    :param min_chars: 句长下界（太短 ⇒ 信息量不足）
    :param max_chars: 句长上界（太长 ⇒ 不像一个「开头」）
    :param weights: 钩子性权重
    :param frame_check: 起始帧检查。``None`` = 信号不可得 ⇒ 该硬约束跳过
    """
    cfg = weights or HookWeights()
    hang_set = tuple(w for w in hanging_openers if w)
    exception_set = tuple(w for w in hanging_exceptions if w)
    weak_set = tuple(w for w in weak_openers if w)
    address_set = tuple(w for w in address_words if w)
    points = tuple(p for p in selling_points if p)

    def head_of(text: str) -> str:
        """句首前三字（去掉前导标点）—— 悬空词表的匹配范围。

        ⚠️ **三字而非两字**：ASR 句子按标点切，句首常带一个连词
        （「那这个弧度…」「那么面料上…」），两字窗口看不到「这个」。
        """
        return re.sub(r"^[\s，。！？、,.!?…]+", "", text)[:3]

    def first_hit(words: Sequence[str], head: str) -> str:
        return next((w for w in words if w in head), "")

    def is_exception(head: str) -> bool:
        """句首是否落在**例外前缀**里（连词用法，不是指代）。"""
        return any(head.startswith(prefix) for prefix in exception_set)

    # ── 硬约束 1：句边界 ───────────────────────────────────────────
    def boundary_detail(sentence: SentenceBoundary) -> str:
        return f"句 {sentence.index} 的起点（{sentence.start:.1f}s）"

    # ── 硬约束 2：无语义悬空 ───────────────────────────────────────
    def dangling_predicate(sentence: SentenceBoundary) -> bool:
        head = head_of(sentence.text)
        if is_exception(head):
            return True
        return not first_hit(hang_set, head)

    def dangling_detail(sentence: SentenceBoundary) -> str:
        head = head_of(sentence.text)
        hit = first_hit(hang_set, head)
        if hit and not is_exception(head):
            return f"句首悬空指代「{hit}」"
        if is_exception(head):
            return f"句首「{head}」是连词用法，非指代"
        return f"句首「{head}」无悬空指代"

    # ── 硬约束 3：起始帧非废帧 ─────────────────────────────────────
    def frame_predicate(sentence: SentenceBoundary) -> bool:
        if frame_check is None:
            return True
        return bool(frame_check(sentence.start))

    def frame_detail(sentence: SentenceBoundary) -> str:
        if frame_check is None:
            return "未扫帧，跳过"
        if frame_check(sentence.start):
            return "起始帧非废帧"
        return "起始帧落在低信息画面上"

    def boundary_predicate(_sentence: SentenceBoundary) -> bool:
        """句边界天然满足 —— 候选只在句首产生（N-12）。"""
        return True

    hard_rules = (
        HardRule(name="句边界", predicate=boundary_predicate, detail=boundary_detail),
        HardRule(
            name="无语义悬空",
            predicate=dangling_predicate,
            detail=dangling_detail,
        ),
        HardRule(
            name="起始帧非废帧",
            predicate=frame_predicate,
            detail=frame_detail,
            skipped=frame_check is None,
        ),
    )

    # ── 钩子性 1：信息量 ───────────────────────────────────────────
    def information_score(sentence: SentenceBoundary) -> float:
        hits = [p for p in points if p in sentence.text]
        hit_score = min(1.0, len(hits) / 2.0)
        if min_chars <= sentence.chars <= max_chars:
            length_score = 1.0
        elif sentence.chars < min_chars:
            length_score = 0.4
        else:
            length_score = 0.6
        return hit_score * 0.6 + length_score * 0.4

    def information_reason(sentence: SentenceBoundary, _value: float) -> str:
        hits = [p for p in points if p in sentence.text]
        if hits:
            return f"命中卖点词「{'、'.join(hits)}」"
        if sentence.chars < min_chars:
            return f"句长偏短（{sentence.chars} 字）"
        if sentence.chars > max_chars:
            return f"句长偏长（{sentence.chars} 字）"
        return "句长适宜"

    # ── 钩子性 2：悬念互动 ─────────────────────────────────────────
    def curiosity_score(sentence: SentenceBoundary) -> float:
        text = sentence.text
        address = any(w in text for w in address_set)
        question = bool(re.search(r"[？?]|吗$|呢$|吧$", text))
        if address and question:
            return 1.0
        if address or question:
            return 0.6
        return 0.0

    def curiosity_reason(sentence: SentenceBoundary, value: float) -> str:
        if value <= 0.0:
            return ""
        text = sentence.text
        address = next((w for w in address_set if w in text), "")
        question = bool(re.search(r"[？?]|吗$|呢$|吧$", text))
        bits = []
        if address:
            bits.append(f"互动称呼「{address}」")
        if question:
            bits.append("疑问句式")
        return "、".join(bits)

    # ── 钩子性 3：独立性 ───────────────────────────────────────────
    def independence_score(sentence: SentenceBoundary) -> float:
        if first_hit(weak_set, head_of(sentence.text)):
            return 0.0
        return 1.0 if sentence.chars >= min_chars else 0.5

    def independence_reason(sentence: SentenceBoundary, value: float) -> str:
        if value <= 0.0:
            hit = first_hit(weak_set, head_of(sentence.text))
            return f"句首承接词「{hit}」，依赖上文"
        return "句首独立"

    soft_rules = (
        SoftRule(name="信息量", score=information_score, reason=information_reason),
        SoftRule(name="悬念互动", score=curiosity_score, reason=curiosity_reason),
        SoftRule(name="独立性", score=independence_score, reason=independence_reason),
    )

    # 权重在**建判据时**乘进得分 —— 权重属业务判据（config.toml），不混进原语
    weight_by_name = {
        "信息量": cfg.information,
        "悬念互动": cfg.curiosity,
        "独立性": cfg.independence,
    }

    def weighted_score(
        sentence: SentenceBoundary, rule: SoftRule, weight: float
    ) -> float:
        return rule.score(sentence) * weight

    return EntryCriteria(
        hard_rules=hard_rules,
        soft_rules=tuple(
            SoftRule(
                name=rule.name,
                score=functools.partial(
                    weighted_score,
                    rule=rule,
                    weight=weight_by_name.get(rule.name, 0.0),
                ),
                reason=rule.reason,
            )
            for rule in soft_rules
        ),
    )
