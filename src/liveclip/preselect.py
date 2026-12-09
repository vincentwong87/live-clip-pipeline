"""环节 2.5 预选择：不全量剪辑，按配额挑款（ADR-013 决策 6）。

**位置**：环节 2 切片之后、环节 3 包装之前 —— **必须在付费之前完成**
（ADR-013 决策 1：一旦 ``smartedit`` 提交，8 豆已扣，无法退回）。

**纯本地计算，零外部调用、零模型调用。** 输入全部是 0 成本的信号
（ADR-013 决策 3：已剪台账 / chat 分析 / 本地帧间运动量）。

**六步算法**（ADR-013 决策 6）：

```
Step 1  硬剔除（R1–R4）        每条剔除必须带原因编号，不许静默丢弃
Step 2  台账去重（R5）          edited_count >= 1 默认跳过
Step 3  打分                    0.5*n(dense) + 0.3*n(style) + 0.2*(1-chat) - 0.2*dur_penalty
Step 4  配额截断                按 score 降序取前 N（默认 5），不足不补
Step 5  人工确认                输出待审清单（本模块只产出，不自动提交）
Step 6  逐条提交 + 成功后记账   记账时机 = smartedit 成功后（见 package.py）
```

**两条硬规定**：

1. **时长不是硬剔除项**（spec §3.3：时长是倾向不是硬约束，超出 20–60s 只警告）。
   时长只进 Step 3 的 ``dur_penalty``。
2. **每条被剔除的段必须带原因编号**（R1–R5）—— 静默丢弃会让用户以为
   「所有段都进了待审清单」，从而漏掉不该剪的款。

**诚实声明**（ADR-013 决策 3）：这套信号是**内容侧**的，不是**价值侧**的。
「卖点密集」衡量的是主播讲得多不多，不是这款好不好卖。所以预选择
**不能替代商业判断**，最终名单需人工确认。

纯计算模块：只收裸对象与数值，不 import 其他 liveclip 模块。
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "AnalysisResult",
    "AnalysisSegment",
    "AnalysisStyle",
    "EditedLedger",
    "MotionSamples",
    "PreselectReport",
    "PreselectResult",
    "RejectReason",
    "RejectedSegment",
    "Segment",
    "load_analysis",
    "load_ledger",
    "parse_analysis",
    "preselect",
]

# ══════════════════════════════════════════════════════════════════════════
# 剔除原因编号（ADR-013 决策 6 Step 1 / Step 2）
# ══════════════════════════════════════════════════════════════════════════


class RejectReason:
    """剔除原因编号。**常量用字符串**，便于直接落 JSON 供人工阅读。"""

    #: 款边界内含 ≥2 款 —— 违反单款成片的产品定义
    MULTI_STYLE = "R1"
    #: 空镜占比 > 30%
    EMPTY_FRAME_RATIO = "R2"
    #: 闲聊占比 > 50%
    CHAT_RATIO = "R3"
    #: 卖点密集区间缺失或 < 3s
    NO_SELLING_POINT = "R4"
    #: 台账已剪过（edited_count >= 1）
    ALREADY_EDITED = "R5"
    #: 卖点密集区间 < 20s —— 成片时长不足，不可��
    #:
    #: ⚠️ **TODO（未进 ADR-013 决策 6 Step 1）** —— 本判据由用户 2026-12-08
    #: 口头提出，实现先行。台账见 docs/README.md「未决项台账」的 P-15。
    #: 理由：quick-cut 实测精简 19%，20s → 约 16s；低于此成片不可用。
    #:
    #: ⚠️ **与 ADR-013 决策 6 Step 1「时长不是硬剔除项」有张力**：
    #: 那条讲的是**段总时长**（倾向不阻断）；这里限的是**卖点密集区间长度**
    #: （是硬门槛，否则成片不可用）。两者不是同一个量。
    MIN_DENSE_DURATION = "R6"

    @staticmethod
    def all() -> tuple[str, ...]:
        return (
            RejectReason.MULTI_STYLE,
            RejectReason.EMPTY_FRAME_RATIO,
            RejectReason.CHAT_RATIO,
            RejectReason.NO_SELLING_POINT,
            RejectReason.ALREADY_EDITED,
            RejectReason.MIN_DENSE_DURATION,
        )


#: 原因编号 → 中文说明（供报告与 CLI 展示）
REASON_TEXT: dict[str, str] = {
    RejectReason.MULTI_STYLE: "款边界内含 ≥2 款（违反单款成片定义）",
    RejectReason.EMPTY_FRAME_RATIO: "空镜占比 > 30%",
    RejectReason.CHAT_RATIO: "闲聊占比 > 50%",
    RejectReason.NO_SELLING_POINT: "卖点密集区间缺失或 < 3s",
    RejectReason.ALREADY_EDITED: "该款已剪过（台账 edited_count >= 1）",
    RejectReason.MIN_DENSE_DURATION: "卖点密集区间 < 20s（成片时长不足）",
}


# ══════════════════════════════════════════════════════════════════════════
# 输入数据结构
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class Segment:
    """**款级**片段清单里的一条（ADR-013 决策 7.3）。

    ⚠️ **输入契约已变更**（ADR-013 决策 7）：preselect 的输入不再是
    「环节 2 的切片清单」，而是「**按 chat 款边界重切后的款级片段**」。
    环节 2 的空档段是**粗切容器**（决策 7.5），款边界以 chat 为准。

    :param session_id: 场次 ID（如 ``20261207``）
    :param index: 款序号（1 起）
    :param start: 起始秒（**全场绝对秒**）
    :param end: 结束秒（**全场绝对秒**）
    :param clip_path: 款级切片文件路径
    :param style_code: 款号。**允许为空** —— V1 的 SKU 靠人工补。
        ⚠️ 段级款号**不得**继承给拆出的所有款（ADR-013 决策 7.4）
    :param fabric_term: 面料术语表正词（标题用，来自 chat 分析）
    :param color_and_style: 画面可见的颜色与轮廓（来自 chat 分析）
    :param dense_seconds: **卖点密集区间长度**（= 重切后片段时长）。
        0 = 未提供，回退到从 analysis 推导
    :param style_duration: **原 style 区间长度**（主播讲这款的总时长）。
        0 = 未提供，回退到从 analysis 推导
    """

    session_id: str
    index: int
    start: float
    end: float
    clip_path: Path
    style_code: str = ""
    fabric_term: str = ""
    color_and_style: str = ""
    dense_seconds: float = 0.0
    style_duration: float = 0.0

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def ledger_key(self) -> str:
        """台账 key = **场次ID + 款起始时间戳**（ADR-013 决策 6 Step 2）。

        ⚠️ **不因 ``style_code`` 有值就改用它** —— 那会让 key 变成
        「纯款号」，**跨场去重就失效了**（不同场的同一款会撞在一起，
        而同一场里同款两段又会被误判成同一款）。

        ADR-013 的 V1 退化方案明写：SKU 由人工在确认环节补进台账的
        ``sku`` 字段，**key 一律用「场次ID + 款起始时间戳」**。
        人工补的款号让**人**能认出重复，靠的是台账里的 ``sku`` 字段，
        不是靠 key 的构造方式。

        段起始时间戳用**款起始时间**（``start``）—— 即该款出现在本场的
        哪个时刻，这是 ADR 说的「款起始时间戳」。
        """
        return f"{self.session_id}@{self.start:.3f}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "index": self.index,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "duration": round(self.duration, 3),
            "clip_path": str(self.clip_path),
            "style_code": self.style_code,
            "fabric_term": self.fabric_term,
            "color_and_style": self.color_and_style,
            "ledger_key": self.ledger_key,
        }


@dataclass(frozen=True, slots=True)
class AnalysisSegment:
    """chat 分析的三类分段之一。

    :param start: 起始秒
    :param end: 结束秒
    :param category: ``闲聊`` / ``知识讲解`` / ``衣服讲解``
    """

    start: float
    end: float
    category: str

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def is_chat(self) -> bool:
        return self.category == "闲聊"


@dataclass(frozen=True, slots=True)
class AnalysisStyle:
    """chat 分析标注的一款。

    :param start: 起始秒
    :param end: 结束秒
    :param fabric_term: 术语表正词（标题用）
    :param color_and_style: 画面可见的颜色与轮廓
    :param selling_point_dense_range: 卖点密集区间 ``(起, 止)``。可能为空
    """

    start: float
    end: float
    fabric_term: str = ""
    color_and_style: str = ""
    selling_point_dense_range: tuple[float, float] | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def dense_seconds(self) -> float:
        """卖点密集区间长度。缺失记 0。"""
        if self.selling_point_dense_range is None:
            return 0.0
        start, end = self.selling_point_dense_range
        return max(0.0, end - start)


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    """chat 分析结果（STD-006 §1.1 的输出 JSON）。

    :param segments: 三类分段
    :param styles: 逐款标注
    :param empty_frames: 空镜区间
    """

    segments: tuple[AnalysisSegment, ...] = field(default_factory=tuple)
    styles: tuple[AnalysisStyle, ...] = field(default_factory=tuple)
    empty_frames: tuple[tuple[float, float], ...] = field(default_factory=tuple)

    def styles_overlapping(self, start: float, end: float) -> tuple[AnalysisStyle, ...]:
        """与 ``[start, end)`` 有重叠的款。

        **R1 判据**用这个 —— 段内重叠 ≥2 款即违反单款成片定义。
        重叠判据用「正长度相交」，相邻不接壤不算重叠。
        """
        return tuple(
            style
            for style in self.styles
            if min(style.end, end) - max(style.start, start) > 0.0
        )

    def chat_seconds_in(self, start: float, end: float) -> float:
        """落在 ``[start, end)`` 内的闲聊秒数（**按分段求和，可重叠**）。

        ⚠️ 聊天分析的三类分段本应互斥，但**不假设**——
        实测数据可能重叠。重叠时按上界计（不重复计入超过段时长）。
        """
        total = 0.0
        for seg in self.segments:
            if not seg.is_chat:
                continue
            lo = max(seg.start, start)
            hi = min(seg.end, end)
            if hi > lo:
                total += hi - lo
        return min(total, max(0.0, end - start))

    def empty_seconds_in(self, start: float, end: float) -> float:
        """落在 ``[start, end)`` 内的空镜秒数。"""
        total = 0.0
        for lo, hi in self.empty_frames:
            overlap_lo = max(lo, start)
            overlap_hi = min(hi, end)
            if overlap_hi > overlap_lo:
                total += overlap_hi - overlap_lo
        return min(total, max(0.0, end - start))


@dataclass(frozen=True, slots=True)
class MotionSamples:
    """本地帧间运动量采样（ADR-011 ``static_frame`` 信号）。

    :param times: 各采样点的时间（秒），升序
    :param motions: 对应的帧间运动量（YAVG）。越小画面越静止
    """

    times: tuple[float, ...] = field(default_factory=tuple)
    motions: tuple[float, ...] = field(default_factory=tuple)

    def static_seconds_in(
        self,
        start: float,
        end: float,
        *,
        threshold: float = 2.0,
        min_run_seconds: float = 5.0,
    ) -> float:
        """``[start, end)`` 内「连续静止 ≥ min_run_seconds」的累计秒数。

        **R2 判据**：``YAVG < 2.0`` **且连续 ≥5s** 的累计秒数 / 段时长 > 30%。
        连续性是关键 —— 单帧静止不足以判定空镜（ADR-011 实测：
        单帧层面有重叠，段层面才零漏检）。

        ⚠️ **连续时长按采样点计，不按墙钟时长计** —— 若采样步长是 2s，
        连续 3 个采样点（6s 墙钟）才算满足 ``min_run_seconds=5``。
        判据写的是「连续 ≥5s」，故按**墙钟**算：``(点数 × 步长) >= min_run_seconds``。
        """
        if not self.times or len(self.times) != len(self.motions):
            return 0.0

        # 采样步长（取相邻点间隔的中位数，容忍个别抖动）
        step = _median_step(self.times)

        # 找出所有连续静止段，**只保留墙钟时长 ≥ min_run_seconds 的**，
        # 再取与目标区间重叠部分
        total = 0.0
        run_start: float | None = None
        run_points = 0

        def close_run(last_time: float) -> None:
            nonlocal run_start, run_points, total
            if run_start is None:
                return
            run_seconds = run_points * step
            if run_seconds >= min_run_seconds:
                total += _overlap(run_start, last_time, start, end)
            run_start = None
            run_points = 0

        for time, motion in zip(self.times, self.motions, strict=True):
            if motion < threshold:
                if run_start is None:
                    run_start = time
                run_points += 1
            else:
                close_run(time)
        close_run(self.times[-1] + step)

        return total


@dataclass(frozen=True, slots=True)
class EditedLedger:
    """已剪台账（``data/ledger/edited.json``）。

    :param entries: ``{台账key: 台账条目}``
    :param deleted_hashes: **平台侧已删除**的成片 hash 集合（**D-3**）。
        来自 ``ledger/deleted.jsonl``。
    :param deleted_sku_counts: 各款号在平台侧被删的次数（**D-3**）。

        **「发过但已删」≠「发过」** —— 用户在平台后台删掉的成片，
        不该再被 R5 当成「已剪过」永久剔除（spec §2.7 D-3 / §3.5）。
    """

    entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    deleted_hashes: frozenset[str] = frozenset()
    deleted_sku_counts: Mapping[str, int] = field(default_factory=dict)

    def edited_count(self, key: str) -> int:
        """该 key 已剪次数。无记录记 0。

        ⚠️ **已删的不算**（**D-3**）—— 该 key 的成片若在删除账本里
        （hash 命中），这次剪辑等于没发生过 → 记 0。
        """
        entry = self.entries.get(key)
        if not entry:
            return 0
        if self._entry_deleted(entry):
            return 0
        try:
            return int(entry.get("edited_count", 0))
        except (TypeError, ValueError):
            return 0

    def _entry_deleted(self, entry: dict[str, Any]) -> bool:
        """该台账条目对应的成片是否已被平台侧删除。"""
        digest = str(entry.get("clip_sha256", "") or "")
        if digest and digest in self.deleted_hashes:
            return True
        # 退化：条目没记 hash 时按款号判断（删除账本记了同款号）
        sku = str(entry.get("sku", "") or "")
        return bool(sku) and self.deleted_sku_counts.get(sku, 0) > 0

    def selected_sku_counts(self) -> dict[str, int]:
        """各 SKU 被**选中过**的次数（跨场累计）。

        ⚠️ 与 ``edited_count`` 不同 —— 这里数的是「**被预选择选中过**」，
        即**上一次的选中的款**，用来给下次降权。

        **为什么单独记**（用户 2026-12-08 定）：「上次剪过的款下次降权」是
        **软信号** —— 不排除（排除是 R5 的活），只是排后面。
        而「剪成功过」是硬事实（记账时机 = smartedit 成功之后）。

        所以台账记两类：
        - ``edited_count``：**剪成功**的次数 → R5 硬去重用
        - ``selected_count``（本方法）：**被选中**的次数 → 下次降权用

        只认有 ``sku`` 的条目 —— 人工补过款号才谈得上「同款」。
        """
        counts: dict[str, int] = {}
        for entry in self.entries.values():
            sku = str(entry.get("sku", "") or "")
            if not sku:
                continue
            try:
                count = int(entry.get("selected_count", 0))
            except (TypeError, ValueError):
                count = 0
            counts[sku] = counts.get(sku, 0) + count
        return counts

    def selection_count_for(self, sku: str) -> int:
        """某 SKU 被选中过几次。"""
        return self.selected_sku_counts().get(sku, 0)

    def edited_count_for_sku(self, sku: str) -> int:
        """某 SKU **剪成功**过几次（跨场累计）。

        **R5 的判据**（ADR-013 决策 6 Step 2：「匹配到 SKU 且 edited_count >= 1」）。

        ⚠️ 同一个 SKU 可能在多个场次各有一条台账记录（key 是时间戳），
        所以要把**所有**该 SKU 的条目加起来 —— 这才拦得住跨场重复。

        ⚠️ **已删的不算**（**D-3**）：该条目对应的成片被平台侧删除过
        ⇒ 这次剪辑不算数（「发过但已删」≠「发过」）。
        """
        total = 0
        for entry in self.entries.values():
            if str(entry.get("sku", "") or "") != sku:
                continue
            if self._entry_deleted(entry):
                continue
            try:
                total += int(entry.get("edited_count", 0))
            except (TypeError, ValueError):
                continue
        return total


# ══════════════════════════════════════════════════════════════════════════
# 输出
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class PreselectResult:
    """一条通过 Step 1–2 的段的打分结果。

    :param segment: 原段
    :param score: 综合分
    :param dense_seconds: 卖点密集区间长度（原始值）
    :param style_seconds: 款在镜头时长（原始值）
    :param chat_ratio: 闲聊占比（原始值）
    :param dur_penalty: 时长偏离惩罚（0~1）
    :param dense_norm: 归一化后的卖点密度分项
    :param style_norm: 归一化后的主推时长分项
    :param chat_score: 归一化后的闲聊分项
    :param repeat_penalty: 「上次选中的款」降权系数（0~1）。
        1 = 上次选中过（降权最狠），0 = 没选中过
    """

    segment: Segment
    score: float
    dense_seconds: float
    style_seconds: float
    chat_ratio: float
    dur_penalty: float
    dense_norm: float = 0.0
    style_norm: float = 0.0
    chat_score: float = 0.0
    repeat_penalty: float = 0.0

    @property
    def fabric_term(self) -> str:
        """该段对应款的术语表正词（标题用）。取重叠最多的款。"""
        return ""  # 由 preselect 填充（见 fabric_term_of）

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment": self.segment.to_dict(),
            "score": round(self.score, 4),
            "components": {
                "dense_seconds": round(self.dense_seconds, 3),
                "dense_norm": round(self.dense_norm, 4),
                "style_seconds": round(self.style_seconds, 3),
                "style_norm": round(self.style_norm, 4),
                "chat_ratio": round(self.chat_ratio, 4),
                "chat_score": round(self.chat_score, 4),
                "dur_penalty": round(self.dur_penalty, 4),
                "repeat_penalty": round(self.repeat_penalty, 4),
            },
        }


@dataclass(frozen=True, slots=True)
class RejectedSegment:
    """一条被剔除的段。**必须带原因编号。**"""

    segment: Segment
    reason: str
    detail: str = ""

    @property
    def reason_text(self) -> str:
        return REASON_TEXT.get(self.reason, self.reason)

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment": self.segment.to_dict(),
            "reason": self.reason,
            "reason_text": self.reason_text,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class PreselectReport:
    """预选择报告（Step 5 待审清单的载体）。

    :param selected: 通过 Step 1–2 且进入配额的段（按 score 降序）
    :param rejected: 被剔除的段，**每条带原因编号**
    :param quota: 本次配额
    :param overflow: 因配额被截断的段（**不是剔除**，是超额）
    """

    selected: tuple[PreselectResult, ...] = field(default_factory=tuple)
    rejected: tuple[RejectedSegment, ...] = field(default_factory=tuple)
    quota: int = 5
    overflow: tuple[PreselectResult, ...] = field(default_factory=tuple)

    @property
    def selected_count(self) -> int:
        return len(self.selected)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)

    def reason_counts(self) -> dict[str, int]:
        """各原因编号的剔除条数（统计用）。"""
        counts: dict[str, int] = {}
        for item in self.rejected:
            counts[item.reason] = counts.get(item.reason, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "quota": self.quota,
            "summary": {
                "selected": self.selected_count,
                "rejected": self.rejected_count,
                "overflow": len(self.overflow),
                "reason_counts": self.reason_counts(),
            },
            "selected": [r.to_dict() for r in self.selected],
            "rejected": [r.to_dict() for r in self.rejected],
            "overflow": [r.to_dict() for r in self.overflow],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent) + "\n"


# ══════════════════════════════════════════════════════════════════════════
# 六步算法
# ══════════════════════════════════════════════════════════════════════════


def preselect(
    segments: Sequence[Segment],
    analysis: AnalysisResult,
    ledger: EditedLedger,
    motion: MotionSamples,
    *,
    quota: int = 5,
    empty_ratio_threshold: float = 0.30,
    chat_ratio_threshold: float = 0.50,
    min_dense_seconds: float = 3.0,
    static_threshold: float = 2.0,
    static_min_run_seconds: float = 5.0,
    min_final_duration: float = 20.0,
    target_duration: tuple[float, float] = (25.0, 60.0),
    weight_dense: float = 0.5,
    weight_style: float = 0.3,
    weight_chat: float = 0.2,
    weight_dur: float = 0.2,
    weight_repeat: float = 0.3,
    include_overflow: bool = True,
) -> PreselectReport:
    """跑 ADR-013 决策 6 的六步算法。

    :param segments: 环节 2 切片清单
    :param analysis: chat 分析结果
    :param ledger: 已剪台账
    :param motion: 本地帧间运动量
    :param quota: 配额上限（默认 5）。**是上限不是目标** —— 不足不补
    :param empty_ratio_threshold: R2 空镜占比阈值
    :param chat_ratio_threshold: R3 闲聊占比阈值
    :param min_dense_seconds: R4 卖点密集区间最短秒数
    :param static_threshold: 静止判定的运动量阈值
    :param static_min_run_seconds: 静止判定要求的连续时长
    :param min_final_duration: R6 门槛 —— 卖点密集区间短于此值即剔除
        （TODO：未进 ADR-013 决策 6 Step 1，见 docs/README.md P-15）
    :param target_duration: 理想时长区间，超出即产生 ``dur_penalty``
    :param weight_repeat: 「上次选中的款」降权权重。
        **软信号**（用户 2026-12-08 定）：降权不排除 ——
        排除是 R5 的活（已剪过就不剪），这里是「上次选中的排后面」
    :param include_overflow: 是否把「因配额被截断」的段记进 ``overflow``
    """
    if quota < 0:
        raise ValueError(f"配额不能为负：{quota}")

    rejected: list[RejectedSegment] = []
    passed: list[PreselectResult] = []

    # ── Step 1 + Step 2：硬剔除与台账去重 ────────────────────────────────
    for segment in segments:
        reason = _reject_reason(
            segment,
            analysis,
            ledger,
            motion,
            empty_ratio_threshold=empty_ratio_threshold,
            chat_ratio_threshold=chat_ratio_threshold,
            min_dense_seconds=min_dense_seconds,
            static_threshold=static_threshold,
            static_min_run_seconds=static_min_run_seconds,
            min_final_duration=min_final_duration,
        )
        if reason is not None:
            code, detail = reason
            rejected.append(
                RejectedSegment(segment=segment, reason=code, detail=detail)
            )
            continue

        dense, style_secs, chat_ratio = _raw_metrics(segment, analysis)
        passed.append(
            PreselectResult(
                segment=segment,
                score=0.0,  # Step 3 算
                dense_seconds=dense,
                style_seconds=style_secs,
                chat_ratio=chat_ratio,
                dur_penalty=_dur_penalty(segment.duration, target_duration),
                repeat_penalty=_repeat_penalty(segment, ledger),
            )
        )

    # ── Step 3：打分（min-max 归一化在本场通过的段内）────────────────────
    scored = _score(
        passed,
        weight_dense=weight_dense,
        weight_style=weight_style,
        weight_chat=weight_chat,
        weight_dur=weight_dur,
        weight_repeat=weight_repeat,
    )

    # ── Step 4：配额截断 ─────────────────────────────────────────────────
    ordered = sorted(scored, key=lambda r: (-r.score, r.segment.index))
    selected = tuple(ordered[:quota])
    overflow = tuple(ordered[quota:]) if include_overflow else ()

    return PreselectReport(
        selected=selected,
        rejected=tuple(rejected),
        quota=quota,
        overflow=overflow,
    )


def _reject_reason(
    segment: Segment,
    analysis: AnalysisResult,
    ledger: EditedLedger,
    motion: MotionSamples,
    *,
    empty_ratio_threshold: float,
    chat_ratio_threshold: float,
    min_dense_seconds: float,
    static_threshold: float,
    static_min_run_seconds: float,
    min_final_duration: float = 20.0,
) -> tuple[str, str] | None:
    """Step 1–2 的剔除判定。命中即返回 ``(原因编号, 说明)``，否则 None。

    **判据顺序固定**：R1 → R2 → R3 → R4 → R6 → R5。
    一段可能命中多条，**记第一条**（最先命中的原因最能解释「为什么剔」）。

    ⚠️ **R6 放在 R5 之前**：R6 是 Step 1 判据（内容质量），R5 是 Step 2
    （台账去重）。ADR-013 决策 6 的步骤顺序是 Step 1 → Step 2。
    """
    duration = segment.duration
    if duration <= 0:
        return (RejectReason.NO_SELLING_POINT, f"段时长非法：{duration}")

    # R1 款边界内含 ≥2 款
    overlapping = analysis.styles_overlapping(segment.start, segment.end)
    if len(overlapping) >= 2:
        detail = "、".join(
            f"{s.fabric_term or '未命名'}（{s.start:.0f}-{s.end:.0f}s）" for s in overlapping
        )
        return (RejectReason.MULTI_STYLE, f"段内含 {len(overlapping)} 款：{detail}")

    # R2 空镜占比 > 阈值
    static_seconds = motion.static_seconds_in(
        segment.start,
        segment.end,
        threshold=static_threshold,
        min_run_seconds=static_min_run_seconds,
    )
    empty_ratio = static_seconds / duration
    if empty_ratio > empty_ratio_threshold:
        return (
            RejectReason.EMPTY_FRAME_RATIO,
            f"空镜 {static_seconds:.1f}s / 段长 {duration:.1f}s = {empty_ratio:.0%}",
        )

    # R3 闲聊占比 > 阈值
    chat_seconds = analysis.chat_seconds_in(segment.start, segment.end)
    chat_ratio = chat_seconds / duration
    if chat_ratio > chat_ratio_threshold:
        return (
            RejectReason.CHAT_RATIO,
            f"闲聊 {chat_seconds:.1f}s / 段长 {duration:.1f}s = {chat_ratio:.0%}",
        )

    # R4 卖点密集区间缺失或过短
    dense_seconds = _dense_seconds(segment, analysis)
    if dense_seconds < min_dense_seconds:
        return (
            RejectReason.NO_SELLING_POINT,
            f"卖点密集区间 {dense_seconds:.1f}s < {min_dense_seconds:.1f}s",
        )

    # R6 卖点密集区间太短 ⇒ 成片时长不足（TODO：未进 ADR-013 决策 6 Step 1）
    if dense_seconds < min_final_duration:
        return (
            RejectReason.MIN_DENSE_DURATION,
            f"卖点密集区间 {dense_seconds:.1f}s < {min_final_duration:.1f}s（成片不可用）",
        )

    # R5 台账去重 —— **按 SKU 判**（ADR-013 决策 6 Step 2 原文：
    # 「匹配到 SKU 且 edited_count >= 1」）。
    #
    # ⚠️ 不是按 ledger_key（时间戳）判 —— 那样只能防「同一段重跑」，
    # 跨场同款一个都拦不住。**判据是款号**：
    # ① 本段款号已知 → 查台账里该 SKU 剪过几次
    # ② 本段款号未知 → 查台账里**同 key** 剪过几次（同一段重跑）
    #
    # 这也正是「SKU 由人工补」的用处 —— 补了款号，R5 才能跨场生效。
    sku = segment.style_code
    if sku:
        count = ledger.edited_count_for_sku(sku)
        if count >= 1:
            return (
                RejectReason.ALREADY_EDITED,
                f"款 {sku} 已剪 {count} 次",
            )
    else:
        key = segment.ledger_key
        count = ledger.edited_count(key)
        if count >= 1:
            return (
                RejectReason.ALREADY_EDITED,
                f"台账 {key} 已剪 {count} 次",
            )

    return None


def _raw_metrics(
    segment: Segment,
    analysis: AnalysisResult,
) -> tuple[float, float, float]:
    """取三个原始指标：卖点密集秒数 / 款在镜头秒数 / 闲聊占比。

    ⚠️ **两个时长是不同信号，不可混用**（ADR-013 决策 6 Step 3）：

    | 指标 | 含义 | 取值 |
    |---|---|---|
    | ``dense_seconds`` | 卖点密集区间有多长 | **重切后片段时长** |
    | ``style_seconds`` | 主推程度（主播讲这款多久） | **原 style 区间长度** |

    ⚠️ 若两者都取 dense 长度，``0.5 + 0.3`` 会退化成一项 ——
    等于把 dense 的权重从 0.5 悄悄提到 0.8。
    """
    duration = segment.duration
    dense = _dense_seconds(segment, analysis)
    style_seconds = (
        segment.style_duration
        if segment.style_duration > 0
        else _style_seconds(segment, analysis)
    )
    chat_ratio = analysis.chat_seconds_in(segment.start, segment.end) / duration
    return dense, style_seconds, chat_ratio


def _dense_seconds(segment: Segment, analysis: AnalysisResult) -> float:
    """卖点密集区间长度。

    **优先用片段自带的**（重切后即为 dense_range 长度），
    没有才从 analysis 推导（兼容旧契约的段级输入）。
    """
    if segment.dense_seconds > 0:
        return segment.dense_seconds
    return _max_dense_seconds(segment, analysis)


def _max_dense_seconds(segment: Segment, analysis: AnalysisResult) -> float:
    """段内**重叠最多的款**的卖点密集区间长度。

    用「重叠最多的款」而不是「所有款的最大值」—— 段内多款已由 R1 剔除，
    走到这一步通常只有一款；若有重叠，取与本段重叠最久的那款。
    """
    overlapping = analysis.styles_overlapping(segment.start, segment.end)
    if not overlapping:
        return 0.0

    def overlap_seconds(style: AnalysisStyle) -> float:
        return min(style.end, segment.end) - max(style.start, segment.start)

    best = max(overlapping, key=overlap_seconds)
    return min(best.dense_seconds, segment.duration)


def _style_seconds(segment: Segment, analysis: AnalysisResult) -> float:
    """款在镜头时长 = **款边界跨度**（ADR-013 决策 3 信号表）。

    ⚠️ **不是「与本段重叠的时长」** —— ADR 的原文是「款边界跨度」，
    即该款从出现到消失的整段时长。

    **为什么不用重叠时长**：段内多款时（R1 会剔除）本无差别；但一段只
    含某款的一部分时（如款从 0s 讲到 120s，本段只切到 0–40s），
    重叠时长只有 40s，跨度却是 120s。ADR 的信号表明确写「款边界跨度
    （chat 分析 + 本地 motion）」，且理由是「**主播停留越久 = 主推程度越高**」
    —— 主推程度由款的完整跨度体现，不由本段切到了多少体现。

    取段内**重叠最多的款**的完整跨度（该款可能延伸出本段之外）。
    """
    overlapping = analysis.styles_overlapping(segment.start, segment.end)
    if not overlapping:
        return 0.0

    def overlap_seconds(style: AnalysisStyle) -> float:
        return min(style.end, segment.end) - max(style.start, segment.start)

    best = max(overlapping, key=overlap_seconds)
    return best.duration


def _dur_penalty(duration: float, target: tuple[float, float]) -> float:
    """时长偏离惩罚（0~1）。

    落在 ``target`` 区间内 = 0；偏离越远越接近 1。

    区间外的偏离量**按到最近端点的距离**算，再除以区间宽度做归一 ——
    这样「区间宽度的 50% 偏离」就对应 penalty≈0.5，尺度稳定。
    """
    low, high = target
    if high <= low:
        return 0.0
    if low <= duration <= high:
        return 0.0
    deviation = low - duration if duration < low else duration - high
    return min(1.0, deviation / (high - low))


def _repeat_penalty(segment: Segment, ledger: EditedLedger) -> float:
    """「上次选中的款」降权系数（0~1）。

    **软信号**（用户 2026-12-08 定）：上次选中过的款，这次**排后面**，
    但**不排除** —— 排除是 R5 的活（R5 看的是「剪成功过」）。

    系数算法：``min(1.0, 被选中次数)``。

    - 0 次 → 0（不降权）
    - 1 次 → 1（降满档）

    **只认有 ``sku`` 的台账条目** —— 人工补过款号才谈得上「同款」。
    款号未知的段（匹配失败、还没补）降权不了 —— 这是 V1 的已知缺口，
    靠人工补款号解决（ADR-013 决策 6 Step 2）。
    """
    sku = segment.style_code
    if not sku:
        return 0.0
    return min(1.0, float(ledger.selection_count_for(sku)))


def _score(
    results: list[PreselectResult],
    *,
    weight_dense: float,
    weight_style: float,
    weight_chat: float,
    weight_dur: float,
    weight_repeat: float,
) -> list[PreselectResult]:
    """Step 3 打分。min-max 归一化**在本场通过的段内**做。"""
    if not results:
        return []

    dense_values = [r.dense_seconds for r in results]
    style_values = [r.style_seconds for r in results]

    dense_min, dense_max = _min_max(dense_values)
    style_min, style_max = _min_max(style_values)

    out: list[PreselectResult] = []
    for result in results:
        dense_norm = _normalize(result.dense_seconds, dense_min, dense_max)
        style_norm = _normalize(result.style_seconds, style_min, style_max)
        chat_score = 1.0 - result.chat_ratio

        # 「上次选中的款」降权（用户 2026-12-08 定）
        repeat_penalty = result.repeat_penalty

        score = (
            weight_dense * dense_norm
            + weight_style * style_norm
            + weight_chat * chat_score
            - weight_dur * result.dur_penalty
            - weight_repeat * repeat_penalty
        )
        out.append(
            PreselectResult(
                segment=result.segment,
                score=score,
                dense_seconds=result.dense_seconds,
                style_seconds=result.style_seconds,
                chat_ratio=result.chat_ratio,
                dur_penalty=result.dur_penalty,
                dense_norm=dense_norm,
                style_norm=style_norm,
                chat_score=chat_score,
                repeat_penalty=repeat_penalty,
            )
        )
    return out


def _min_max(values: Sequence[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    return min(values), max(values)


def _normalize(value: float, low: float, high: float) -> float:
    """min-max 归一化到 [0, 1]。

    **全部相等时取 0.5** —— 取 0 会让「所有段一样好」被误读成「都很差」，
    取 1 则误读成「都极好」。0.5 是中性的。
    """
    if high <= low:
        return 0.5
    return (value - low) / (high - low)


def _median_step(times: Sequence[float]) -> float:
    """采样步长（相邻间隔的中位数）。"""
    if len(times) < 2:
        return 1.0
    # 注意：``times[1:]`` 比 ``times`` 短一个元素，**不能用 strict=True**
    gaps = [b - a for a, b in itertools.pairwise(times) if b > a]
    if not gaps:
        return 1.0
    gaps.sort()
    return gaps[len(gaps) // 2]


def _overlap(a: float, b: float, c: float, d: float) -> float:
    """``[a, b)`` 与 ``[c, d)`` 的重叠长度。"""
    lo = max(a, c)
    hi = min(b, d)
    return hi - lo if hi > lo else 0.0


# ══════════════════════════════════════════════════════════════════════════
# 载入（IO 层薄壳，方便 CLI 与测试）
# ══════════════════════════════════════════════════════════════════════════


def load_analysis(path: Path) -> AnalysisResult:
    """从 JSON 载入 chat 分析结果（STD-006 §1.1 的输出格式）。

    :raises ValueError: 文件不存在 / 解析失败
    """
    if not path.exists():
        raise ValueError(f"分析文件不存在：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"分析 JSON 解析失败：{path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"分析 JSON 根节点必须是对象：{path}")
    return parse_analysis(payload)


def parse_analysis(payload: dict[str, Any]) -> AnalysisResult:
    """把 chat 分析 JSON 转成 :class:`AnalysisResult`。

    **容错**：缺字段当空，不抛异常 —— 分析不完整时应该少剔除一点，
    而不是让整个预选择崩掉。
    """
    segments = tuple(
        AnalysisSegment(
            start=float(item.get("start", 0.0)),
            end=float(item.get("end", 0.0)),
            category=str(item.get("category", "")),
        )
        for item in payload.get("segments", []) or []
    )
    styles: list[AnalysisStyle] = []
    for item in payload.get("styles", []) or []:
        dense = item.get("selling_point_dense_range")
        dense_range: tuple[float, float] | None = None
        if isinstance(dense, (list, tuple)) and len(dense) >= 2:
            dense_range = (float(dense[0]), float(dense[1]))
        styles.append(
            AnalysisStyle(
                start=float(item.get("start", 0.0)),
                end=float(item.get("end", 0.0)),
                fabric_term=str(item.get("fabric_term", "")),
                color_and_style=str(item.get("color_and_style", "")),
                selling_point_dense_range=dense_range,
            )
        )
    empty_frames = tuple(
        (float(item.get("start", 0.0)), float(item.get("end", 0.0)))
        for item in payload.get("empty_frames", []) or []
    )
    return AnalysisResult(
        segments=segments,
        styles=tuple(styles),
        empty_frames=empty_frames,
    )


def load_ledger(path: Path, deleted_path: Path | None = None) -> EditedLedger:
    """载入已剪台账（``data/ledger/edited.json``）。文件不存在返回空台账。

    :param deleted_path: 平台侧删除账（``data/ledger/deleted.jsonl``）——
        **D-3**。给了就一并载入，「发过但已删」的款不再被 R5 硬剔除。
    """
    entries: dict[str, dict[str, Any]] = {}
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            entries = {str(k): v for k, v in payload.items() if isinstance(v, dict)}

    hashes, sku_counts = _load_deletions(deleted_path)
    return EditedLedger(
        entries=entries,
        deleted_hashes=frozenset(hashes),
        deleted_sku_counts=sku_counts,
    )


def _load_deletions(
    path: Path | None,
) -> tuple[set[str], dict[str, int]]:
    """读平台侧删除账（**D-3**）→ ``(成片 hash 集合, 款号→删除次数)``。

    账本不存在（还没删过任何条）返回空 —— **不是错误**。
    """
    hashes: set[str] = set()
    sku_counts: dict[str, int] = {}
    if path is None or not path.exists():
        return hashes, sku_counts

    from liveclip.ledger import read_jsonl

    for row in read_jsonl(path):
        # ⚠️ **两个 hash 都收** —— 删除账可能记的是**成片** hash，
        # 而上传幂等键用的是**原片** hash（ADR-015 决策 5）。
        # 烧帧后两者不同 ⇒ 只认一个会让「发过但已删」解除不了拦截。
        for field_name in ("source_sha256", "clip_sha256"):
            digest = str(row.get(field_name, "") or "")
            if digest:
                hashes.add(digest)
        sku = str(row.get("style_code", "") or "")
        if sku:
            sku_counts[sku] = sku_counts.get(sku, 0) + 1
    return hashes, sku_counts


def record_selections(
    results: Sequence[PreselectResult],
    path: Path,
    *,
    session_id: str = "",
) -> Path:
    """记录「本场选中了哪些款」（供下次降权用）。

    **与「剪成功记账」是两件事**：

    | 记什么 | 何时记 | 用来做什么 |
    |---|---|---|
    | ``selected_count`` | **预选择确认后**（本函数） | 下次给该款降权 |
    | ``edited_count`` | **smartedit 成功后**（package.py） | R5 硬去重 |

    「上次选中的款下次降权」是**软信号**（用户 2026-12-08 定）——
    降权不是排除，所以**选中时就该记**，不必等剪成功：
    选了但没剪成（如剪辑失败），下次也不该再优先选它。

    **不覆盖已有条目** —— 台账可能有 ``sku``（人工补的）等字段，
    这里只增 ``selected_count`` 与相关字段。

    :param results: 选中的段
    :param path: 台账文件
    :param session_id: 场次 ID
    """
    entries: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                entries = {k: v for k, v in loaded.items() if isinstance(v, dict)}
        except (OSError, json.JSONDecodeError):
            entries = {}

    for result in results:
        segment = result.segment
        key = segment.ledger_key
        existing = entries.get(key, {})

        try:
            selected_count = int(existing.get("selected_count", 0))
        except (TypeError, ValueError):
            selected_count = 0

        existing["selected_count"] = selected_count + 1
        existing.setdefault("edited_count", 0)
        existing["last_selected_at"] = _today()
        if session_id:
            existing["source_session"] = session_id
        # 款号已知就记上 —— 降权靠它
        if segment.style_code and not existing.get("sku"):
            existing["sku"] = segment.style_code
        entries[key] = existing

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def _today() -> str:
    """今天的日期（ISO）。"""
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%d")
