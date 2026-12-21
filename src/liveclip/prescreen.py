"""A-1 本地预筛：分级判定（硬淘汰 / 软标记 / 保留）+ 淘汰清单（ADR-024）。

**位置**：粗切段之后、A-2（ASR + LLM 内容理解）之前。作用 = 用**零成本本地信号**
把「明显废段」淘汰掉，降低 ASR / LLM 的调用量与耗时、降低风控（ADR-019 决策 2）。

**纯本地计算，零模型调用、零云端调用、零付费。**

---

## 为什么是「分级」而不是「打分」（ADR-024 决策 2）

打分加权 + 配额截断是「预选排序 score 函数」的活（spec 阶段 4）。A-1 只做**过滤**：
把两者混成一个会互相污染（打分的权重还没校准，ADR-012/P-12）。⇒ A-1 **不打分、不配额**。

| 分级 | 动作 | 含义 |
|---|---|---|
| **硬淘汰** | 软删除（移 ``_rejected/``） | 明显废段 —— 极端情况才拦 |
| **软标记** | 标注 + **继续走 A-2** | 可疑段 —— 最多多一次 A-2 调用 |
| **保留** | 直接过 | 正常段 |

## 核心原则：宁漏勿杀（ADR-024 代价表）

**误杀丢的是款，漏杀只多花一点 A-2 调用钱。** ⇒

- 硬淘汰阈值**刻意从严**（只拦极端：整段黑屏、整段纯色、时长极短）
- 软标记阈值**可以松**（静止讲解只是可疑，不淘汰）

## 四信号（ADR-024 决策 1）

| # | 信号 | 来源 | 硬淘汰 / 软标记 |
|---|---|---|---|
| 1 | 运动量（帧间差分） | **复用** :class:`liveclip.preselect.MotionSamples` | 硬：静止占比超阈｜软：静止占比中等 |
| 2 | 空镜（静止 + 低信息） | 复用 ``static_seconds_in`` + **新增** :mod:`liveclip.lowinfo` | 硬：低信息占比超阈｜软：低信息占比中等 |
| 3 | 段时长（起止差） | 复用 | 硬：极短｜软：偏短 |
| 4 | 款边界重叠（段区间 ∩ 款边界） | 复用 match 结果（**可选**） | **只软标记，永不硬淘汰** |

⚠️ **款边界重叠只软标记**（ADR-024「最可能错的地方」第 2 点）——
match 的款归属本身可能不准，硬淘汰会误杀。

纯计算模块：只收裸对象与数值，不 import 其他 liveclip 模块（plan §3.1）。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "Decision",
    "LowInfoOf",
    "LowInfoView",
    "PrescreenConfig",
    "PrescreenReport",
    "PrescreenResult",
    "RejectCode",
    "ResolutionOf",
    "ResolutionView",
    "SegmentView",
    "StaticRatioOf",
    "StyleBoundary",
    "prescreen",
]


# ══════════════════════════════════════════════════════════════════════════
# 判定分级
# ══════════════════════════════════════════════════════════════════════════


class Decision:
    """分级判定结果。**常量用字符串**，便于直接落 JSON 供人工阅读。"""

    #: 硬淘汰 —— 明显废段，移入 ``_rejected/``（软删除）
    REJECTED = "rejected"
    #: 软标记 —— 可疑段，**标注后继续走 A-2**，不淘汰
    FLAGGED = "flagged"
    #: 保留 —— 正常段，直接过
    KEPT = "kept"

    @staticmethod
    def all() -> tuple[str, ...]:
        return (Decision.REJECTED, Decision.FLAGGED, Decision.KEPT)


class RejectCode:
    """硬淘汰 / 软标记的原因编号。

    ⚠️ **编号与 1.0 的 ``RejectReason``（R1–R6）刻意不同** —— 1.0 是
    「打分+配额」链路的剔除理由（基于 chat 分析内容），2.0 A-1 是**纯本地信号**
    的预筛理由。两套编号的判据源、阈值、后果都不同，混用会让「淘汰清单」
    里的原因无法解释。

    命名规则：``P`` = 硬淘汰（Pre-screen Reject），``F`` = 软标记（Flag）。
    """

    # ── 硬淘汰（P*）──────────────────────────────────────────────────
    #: 整段低信息（黑场 / 纯色）占比超阈
    P_LOW_INFO = "P1"
    #: 整段静止（连续静止段累计）占比超阈
    P_STATIC = "P2"
    #: 段时长极短
    P_TOO_SHORT = "P3"
    #: 分辨率低于主流（2.1 B-1：HLS ABR 低分辨率片段，进开拍会被拉变形）
    P_LOW_RESOLUTION = "P4"

    # ── 软标记（F*）──────────────────────────────────────────────────
    #: 静止讲解嫌疑（静止占比中等）
    F_STATIC = "F1"
    #: 低信息嫌疑（低信息占比中等）
    F_LOW_INFO = "F2"
    #: 段时长偏短（边缘）
    F_SHORT = "F3"
    #: 段区间与款边界重叠（款归属可疑）
    F_STYLE_OVERLAP = "F4"

    @staticmethod
    def all() -> tuple[str, ...]:
        return (
            RejectCode.P_LOW_INFO,
            RejectCode.P_STATIC,
            RejectCode.P_TOO_SHORT,
            RejectCode.P_LOW_RESOLUTION,
            RejectCode.F_STATIC,
            RejectCode.F_LOW_INFO,
            RejectCode.F_SHORT,
            RejectCode.F_STYLE_OVERLAP,
        )


#: 原因编号 → 中文说明（供报告与 CLI 展示）
REASON_TEXT: dict[str, str] = {
    RejectCode.P_LOW_INFO: "低信息（黑场/纯色）占比超阈",
    RejectCode.P_STATIC: "静止占比超阈",
    RejectCode.P_TOO_SHORT: "段时长极短",
    RejectCode.P_LOW_RESOLUTION: "分辨率低于主流",
    RejectCode.F_STATIC: "静止讲解嫌疑（静止占比偏高）",
    RejectCode.F_LOW_INFO: "低信息嫌疑（黑场/纯色占比偏高）",
    RejectCode.F_SHORT: "段时长偏短（边缘）",
    RejectCode.F_STYLE_OVERLAP: "段区间与款边界重叠（款归属可疑）",
}


# ══════════════════════════════════════════════════════════════════════════
# 输入数据结构
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class SegmentView:
    """被判定的一个片段（**粗切段级** —— A-1 跑在 chat 之前，没有更细的粒度）。

    :param index: 段序号（1 起）
    :param start: 起始秒（全场绝对秒）
    :param end: 结束秒（全场绝对秒）
    :param label: 人类可读标签（落盘目录名等）
    :param style_code: 款号（可为空 —— A-1 跑在 match 之前，通常为空）
    """

    index: int
    start: float
    end: float
    label: str = ""
    style_code: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass(frozen=True, slots=True)
class StyleBoundary:
    """一个款边界区间（**可选信号** —— match 跑过才有）。

    :param start: 起始秒
    :param end: 结束秒
    :param style_code: 款号
    """

    start: float
    end: float
    style_code: str = ""


@dataclass(frozen=True, slots=True)
class LowInfoView:
    """低信息采样的**只读视图**（避免核心模块依赖 :mod:`liveclip.lowinfo` 的具体类型）。

    ⚠️ 用**数据视图**而不是具体类 —— ADR-024 的四信号要求「可独立替换的
    度量函数」，核心判定层不该被某个采集实现绑死（ADR-024 决策 1）。

    :param dark_ratio: 给定区间的暗帧占比（0–1，采样点计数）
    :param flat_ratio: 给定区间的纯色帧占比（0–1，采样点计数）
    :param dead_ratio: 给定区间内**连续低信息画面**的时长占比（0–1）
    :param dead_windows: 连续低信息区间的起止（供人工复核「哪里废了」）
    """

    dark_ratio: float = 0.0
    flat_ratio: float = 0.0
    dead_ratio: float = 0.0
    dead_windows: tuple[tuple[float, float], ...] = ()

    @property
    def ratio(self) -> float:
        """低信息占比（判定用）。

        ⚠️ **用 ``dead_ratio``（连续死画面时长占比）而不是采样点占比** ——
        「1 帧黑闪」与「40s 连续黑屏」在采样点计数上可能只差几个点，
        但对下游的意义天差地别。判定「整段废掉」要的是**连续时长**。

        采样点占比（``dark_ratio`` / ``flat_ratio``）**只作参考值落进清单**，
        供人工复核时看「暗帧多不多」「纯色帧多不多」。
        """
        return self.dead_ratio


@dataclass(frozen=True, slots=True)
class ResolutionView:
    """一段的分辨率视图（**只读数据视图** —— 核心模块不依赖 :mod:`liveclip.resolution` 的具体类型）。

    :param width: 该段主导分辨率宽（px）
    :param height: 该段主导分辨率高（px）
    :param available: 段内**有没有关键帧样本**；False ⇒ 该判据跳过（不误杀）
    """

    width: int = 0
    height: int = 0
    available: bool = False


#: 静止占比度量函数 —— ``f(segment) -> 0..1``
#:
#: **刻意用回调而非具体类型**（ADR-024 决策 1：四信号「可独立替换」）：
#: 实现方用 :meth:`liveclip.preselect.MotionSamples.static_seconds_in`，
#: 核心判定层不该知道运动量是怎么采来的。
StaticRatioOf = Callable[[SegmentView], float]

#: 低信息占比度量函数 —— ``f(segment) -> LowInfoView``
LowInfoOf = Callable[[SegmentView], "LowInfoView"]

#: 分辨率度量函数 —— ``f(segment) -> ResolutionView``（2.1 B-1：P4 判据）
ResolutionOf = Callable[[SegmentView], "ResolutionView"]


@dataclass(frozen=True, slots=True)
class PrescreenConfig:
    """A-1 的判定阈值。

    ⚠️ **这些值是业务判据**（STD-002：改这个值等于改产品定义），但 ADR-024
    明确「阈值不落 ADR，03 实测调参」⇒ 落在 ``config.toml`` 的
    ``[steps.prescreen]`` 段，**改值不改代码**。

    全部默认值按「**宁漏勿杀**」取保守值（实测依据见
    ``docs/research/010-prescreen-signal-distribution.md``）。

    :param dark_threshold: 暗帧判定的平均亮度上限（``YAVG < 此值`` 算暗帧）
    :param flat_threshold: 纯色帧判定的对比度上限（``YMAX-YMIN < 此值`` 算纯色）
    :param dead_min_run_seconds: 连续低信息画面的最短时长（秒）
    :param reject_low_info_ratio: 硬淘汰的低信息占比阈值
    :param flag_low_info_ratio: 软标记的低信息占比阈值
    :param reject_static_ratio: 硬淘汰的静止占比阈值
    :param flag_static_ratio: 软标记的静止占比阈值
    :param reject_min_seconds: 硬淘汰的段时长下界（秒）
    :param flag_min_seconds: 软标记的段时长下界（秒）
    :param flag_style_overlap: 款边界重叠是否软标记
    :param reject_low_resolution: 分辨率低于主流是否硬淘汰（P4；2.1 B-1 开关）
    """

    dark_threshold: float = 30.0
    flat_threshold: float = 15.0
    dead_min_run_seconds: float = 3.0
    reject_low_info_ratio: float = 0.90
    flag_low_info_ratio: float = 0.50
    reject_static_ratio: float = 0.90
    flag_static_ratio: float = 0.50
    reject_min_seconds: float = 15.0
    flag_min_seconds: float = 60.0
    flag_style_overlap: bool = True
    reject_low_resolution: bool = True


@dataclass(frozen=True, slots=True)
class PrescreenResult:
    """单段的判定结果。

    :param index: 段序号
    :param start: 起始秒
    :param end: 结束秒
    :param label: 段标签
    :param decision: :class:`Decision` 三态之一
    :param reasons: 命中的原因编号（**软标记可多条**，硬淘汰只记第一条）
    :param signals: 该段的信号原值（供人工复核）
    """

    index: int
    start: float
    end: float
    label: str
    decision: str
    reasons: tuple[str, ...] = ()
    signals: dict[str, float] = field(default_factory=dict)

    @property
    def rejected(self) -> bool:
        return self.decision == Decision.REJECTED

    @property
    def flagged(self) -> bool:
        return self.decision == Decision.FLAGGED

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def reason_text(self) -> str:
        """人类可读的原因说明。"""
        if not self.reasons:
            return "保留"
        return "；".join(REASON_TEXT.get(code, code) for code in self.reasons)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "start": self.start,
            "end": self.end,
            "duration": round(self.duration, 3),
            "label": self.label,
            "decision": self.decision,
            "reasons": list(self.reasons),
            "reason_text": self.reason_text(),
            "signals": {k: round(v, 6) for k, v in self.signals.items()},
        }


@dataclass(frozen=True, slots=True)
class PrescreenReport:
    """A-1 的整体结论 —— **淘汰清单是「误杀可发现」的唯一途径**（ADR-024 决策 4）。

    :param results: 每段的判定结果
    :param source: 数据来源说明（回放 ID 等）
    :param thresholds: 本次用的阈值（**写进清单** —— 换阈值重跑要能对照）
    """

    results: tuple[PrescreenResult, ...] = ()
    source: str = ""
    thresholds: dict[str, float] = field(default_factory=dict)

    @property
    def kept(self) -> tuple[PrescreenResult, ...]:
        return tuple(r for r in self.results if r.decision == Decision.KEPT)

    @property
    def flagged(self) -> tuple[PrescreenResult, ...]:
        return tuple(r for r in self.results if r.decision == Decision.FLAGGED)

    @property
    def rejected(self) -> tuple[PrescreenResult, ...]:
        return tuple(r for r in self.results if r.decision == Decision.REJECTED)

    @property
    def kept_count(self) -> int:
        return len(self.kept)

    @property
    def flagged_count(self) -> int:
        return len(self.flagged)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)

    @property
    def total_count(self) -> int:
        return len(self.results)

    @property
    def reject_rate(self) -> float:
        """硬淘汰率（0–1）。**实测，不预设**（spec §9.3 A-1 判据）。"""
        if not self.results:
            return 0.0
        return self.rejected_count / len(self.results)

    def reason_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for result in self.results:
            for code in result.reasons:
                counts[code] = counts.get(code, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "summary": {
                "total": self.total_count,
                "kept": self.kept_count,
                "flagged": self.flagged_count,
                "rejected": self.rejected_count,
                "reject_rate": round(self.reject_rate, 4),
                "reason_counts": self.reason_counts(),
            },
            "thresholds": self.thresholds,
            "segments": [r.to_dict() for r in self.results],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent) + "\n"


# ══════════════════════════════════════════════════════════════════════════
# 判定主逻辑
# ══════════════════════════════════════════════════════════════════════════


def prescreen(
    segments: Sequence[SegmentView],
    *,
    static_ratio_of: StaticRatioOf,
    low_info_of: LowInfoOf,
    style_boundaries: Sequence[StyleBoundary] = (),
    resolution_of: ResolutionOf | None = None,
    main_resolution: tuple[int, int] | None = None,
    config: PrescreenConfig | None = None,
    source: str = "",
) -> PrescreenReport:
    """对每段做分级判定。

    ⚠️ **两个信号度量函数以回调传入**，不是具体类型 ——
    ADR-024 决策 1 要求四信号「可独立替换」。核心判定层不该知道
    运动量是怎么采来的、低信息是怎么算的。

    :param segments: 待判定片段
    :param static_ratio_of: ``f(segment) -> float`` —— 静止占比（0–1）。
        实现方用 :meth:`liveclip.preselect.MotionSamples.static_seconds_in`。
    :param low_info_of: ``f(segment) -> LowInfoView`` —— 低信息占比。
    :param style_boundaries: 款边界区间（可选 —— match 跑过才有）。
        **缺失时该信号整体跳过**，不报错。
    :param resolution_of: ``f(segment) -> ResolutionView`` —— 段分辨率（可选；
        2.1 B-1 的 P4 判据）。**缺失 / 段内无样本 ⇒ 该判据跳过**（宁漏勿杀）
    :param main_resolution: 全场主流分辨率 ``(width, height)``；**缺失
        （关键帧 <2）⇒ P4 判据整体跳过**
    :param config: 阈值（默认全用 :class:`PrescreenConfig` 的默认值）
    :param source: 数据来源说明（写进清单）
    :return: 判定报告
    """
    cfg = config or PrescreenConfig()
    results: list[PrescreenResult] = []

    for segment in segments:
        results.append(
            _judge(
                segment,
                static_ratio_of=static_ratio_of,
                low_info_of=low_info_of,
                style_boundaries=style_boundaries,
                resolution_of=resolution_of,
                main_resolution=main_resolution,
                config=cfg,
            )
        )

    thresholds: dict[str, float] = {
        "dark_threshold": cfg.dark_threshold,
        "flat_threshold": cfg.flat_threshold,
        "reject_low_info_ratio": cfg.reject_low_info_ratio,
        "flag_low_info_ratio": cfg.flag_low_info_ratio,
        "reject_static_ratio": cfg.reject_static_ratio,
        "flag_static_ratio": cfg.flag_static_ratio,
        "reject_min_seconds": cfg.reject_min_seconds,
        "flag_min_seconds": cfg.flag_min_seconds,
    }
    if main_resolution is not None:
        thresholds["main_width"] = float(main_resolution[0])
        thresholds["main_height"] = float(main_resolution[1])

    return PrescreenReport(
        results=tuple(results),
        source=source,
        thresholds=thresholds,
    )


def _judge(
    segment: SegmentView,
    *,
    static_ratio_of: StaticRatioOf,
    low_info_of: LowInfoOf,
    style_boundaries: Sequence[StyleBoundary],
    resolution_of: ResolutionOf | None,
    main_resolution: tuple[int, int] | None,
    config: PrescreenConfig,
) -> PrescreenResult:
    """单段的分级判定。

    **判据顺序固定**：硬淘汰先判（时长 → 分辨率 → 低信息 → 静止），再判软标记。

    硬淘汰**只记第一条**原因（最先命中的最能解释「为什么剔」，
    与 1.0 ``_reject_reason`` 同一约定）；软标记可记多条。
    """
    duration = segment.duration
    static_ratio = float(static_ratio_of(segment))
    low_info = low_info_of(segment)
    low_ratio = low_info.ratio
    overlap = _overlaps_style(segment, style_boundaries)
    resolution = resolution_of(segment) if resolution_of is not None else None

    signals: dict[str, float] = {
        "duration": duration,
        "static_ratio": static_ratio,
        "dark_ratio": low_info.dark_ratio,
        "flat_ratio": low_info.flat_ratio,
        "low_info_ratio": low_ratio,
        "style_overlap_count": float(len(overlap)),
    }
    if resolution is not None and resolution.available:
        signals["width"] = float(resolution.width)
        signals["height"] = float(resolution.height)

    # ── 硬淘汰（P*）──────────────────────────────────────────────────
    # 顺序：时长 → 分辨率 → 低信息 → 静止。
    # ⚠️ **时长排第一** —— 时长是最硬的客观事实（段本身就是这么切出来的），
    # 先判它可以省掉后面的信号计算。
    if duration < config.reject_min_seconds:
        return _result(
            segment,
            Decision.REJECTED,
            (RejectCode.P_TOO_SHORT,),
            signals,
        )
    # P4 分辨率低于主流（2.1 B-1）—— 硬淘汰。**高度 = 编码高度 height**
    # （源是竖屏 h>w 编码、无旋转；横屏源分片 h 短也会被剔，符合
    # 「横屏混进竖屏是坏片」的预期）。
    # 开关关 / 无回调 / 主流不可得 / 段内无样本 ⇒ 该判据跳过（宁漏勿杀）。
    if (
        config.reject_low_resolution
        and resolution is not None
        and main_resolution is not None
        and resolution.available
        and resolution.height < main_resolution[1]
    ):
        return _result(
            segment,
            Decision.REJECTED,
            (RejectCode.P_LOW_RESOLUTION,),
            signals,
        )
    if low_ratio > config.reject_low_info_ratio:
        return _result(
            segment,
            Decision.REJECTED,
            (RejectCode.P_LOW_INFO,),
            signals,
        )
    if static_ratio > config.reject_static_ratio:
        return _result(
            segment,
            Decision.REJECTED,
            (RejectCode.P_STATIC,),
            signals,
        )

    # ── 软标记（F*）──────────────────────────────────────────────────
    flags: list[str] = []
    if static_ratio > config.flag_static_ratio:
        flags.append(RejectCode.F_STATIC)
    if low_ratio > config.flag_low_info_ratio:
        flags.append(RejectCode.F_LOW_INFO)
    if duration < config.flag_min_seconds:
        flags.append(RejectCode.F_SHORT)
    # 款边界重叠**只软标记，永不硬淘汰**（ADR-024「最可能错的地方」第 2 点）
    if config.flag_style_overlap and overlap:
        flags.append(RejectCode.F_STYLE_OVERLAP)

    if flags:
        return _result(segment, Decision.FLAGGED, tuple(flags), signals)
    return _result(segment, Decision.KEPT, (), signals)


def _result(
    segment: SegmentView,
    decision: str,
    reasons: tuple[str, ...],
    signals: dict[str, float],
) -> PrescreenResult:
    return PrescreenResult(
        index=segment.index,
        start=segment.start,
        end=segment.end,
        label=segment.label,
        decision=decision,
        reasons=reasons,
        signals=signals,
    )


def _overlaps_style(
    segment: SegmentView,
    boundaries: Sequence[StyleBoundary],
) -> tuple[StyleBoundary, ...]:
    """段区间与款边界的重叠。

    **返回重叠的款边界**。空序列 ⇒ 该信号整体跳过（match 没跑过）。
    """
    if not boundaries:
        return ()
    hits: list[StyleBoundary] = []
    for boundary in boundaries:
        overlap = min(segment.end, boundary.end) - max(segment.start, boundary.start)
        if overlap > 0:
            hits.append(boundary)
    return tuple(hits)


def load_report(path: Path) -> PrescreenReport:
    """读回淘汰清单（供下游读「哪些段被软删了」）。

    :raises ValueError: 文件不存在或结构不合法
    """
    if not path.exists():
        raise ValueError(f"淘汰清单不存在：{path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    return _report_from_dict(payload)


def _report_from_dict(payload: dict[str, Any]) -> PrescreenReport:
    """从 JSON 还原报告。

    ⚠️ 只还原**判定结论与信号**，不还原原始采样 —— 清单是给人和下游读结论的，
    不是给下游重算的。采样在原始数据里，不在清单里。
    """
    results: list[PrescreenResult] = []
    for item in payload.get("segments", []) or []:
        results.append(
            PrescreenResult(
                index=int(item["index"]),
                start=float(item["start"]),
                end=float(item["end"]),
                label=str(item.get("label", "")),
                decision=str(item["decision"]),
                reasons=tuple(str(r) for r in item.get("reasons", []) or []),
                signals={str(k): float(v) for k, v in (item.get("signals") or {}).items()},
            )
        )
    return PrescreenReport(
        results=tuple(results),
        source=str(payload.get("source", "")),
        thresholds={str(k): float(v) for k, v in (payload.get("thresholds") or {}).items()},
    )
