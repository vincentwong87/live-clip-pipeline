"""款边界识别与切分计划（spec 环节 2，V1a-2）。

**方向已改**（ADR-011）：款边界不再来自「人工款清单时间轴」，
而是由**画面空档检测**得出 —— 边界 = 空档期的两端，空档期本身进 ``unmatched/``。

为什么改（ADR-011 备选与否决理由）：
「人工款清单时间轴」路线 —— 用户能给出款号与起止时间，就能直接
``ffmpeg -ss -to`` 切完，流水线在环节 2 空转。流水线存在的意义正是
**替用户识别边界**。

**保留的数据结构**（ADR-011 代价表：「数据结构可复用；款清单录入入口应废弃。
具体删改交 03/04」）：
:class:`StyleSegment` / :class:`StyleLedger` / :class:`SegmentPlan` 保留，
但 ``style_code`` 现在**允许为空** —— spec §3.3 环节 2 明确：
「匹配关闭或整体失败时款号为空不算失败」（ADR-007）。

**废弃的部分**：``load_ledger`` / ``save_ledger`` / ``segments_from_rows``
—— 人工录入款清单的入口。保留它们会让人误以为仍支持「人工给款号+起止」这条
已被否决的路线。

判据（spec §3.3 环节 2）：
- **硬失败**：整场识别不出任何款；款清单为空
- **警告**：单款时长 <5min 或 >20min（只警告，不阻断）
- 判据：每款片段起止落在回放时间轴内、不重叠；缺口全部进 ``unmatched/``
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "MAX_STYLE_SECONDS",
    "MIN_STYLE_SECONDS",
    "SegmentError",
    "SegmentPlan",
    "SegmentPlanBuilder",
    "StyleLedger",
    "StyleSegment",
    "load_ledger",
    "load_plan",
    "save_ledger",
    "save_plan",
    "segment_key",
    "segments_from_rows",
]

#: 单款时长下界（秒）—— 低于此值记为警告
MIN_STYLE_SECONDS = 5 * 60
#: 单款时长上界（秒）—— 高于此值记为警告
MAX_STYLE_SECONDS = 20 * 60


class SegmentError(ValueError):
    """切分结果本身不合法（空清单、时间越界、重叠）。"""


@dataclass(frozen=True, slots=True)
class StyleSegment:
    """一个款在回放时间轴上的区间。

    :param style_code: 款号。**允许为空** —— 阶段一只识别边界不识别款号，
        款号由匹配步骤（ADR-007）后处理补上
    :param start: 起始秒，闭区间
    :param end: 结束秒，开区间
    :param title: 款名，可为空
    """

    style_code: str
    start: float
    end: float
    title: str = ""

    @property
    def duration(self) -> float:
        """时长（秒）。"""
        return self.end - self.start

    @property
    def has_style_code(self) -> bool:
        """是否已归属到具体款。"""
        return bool(self.style_code)

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "duration": round(self.duration, 3),
            "title": self.title,
        }


@dataclass(frozen=True, slots=True)
class StyleLedger:
    """一场回放的切分结果。

    :param replay_id: 平台回放 ID（幂等键的一半）
    :param total_duration: 回放总时长（秒）
    :param segments: 按 start 升序排列的款区间
    :param workspace_id: 租户标识（ADR-003 决策 3 挂载点 2）。
        **结构预留，不是功能** —— V1 恒为 ``default``。
        存在的意义是：将来加租户维度时，历史 segment json 不用回填
    """

    replay_id: str
    total_duration: float
    segments: tuple[StyleSegment, ...] = field(default_factory=tuple)
    workspace_id: str = "default"

    def gaps(self) -> list[tuple[float, float]]:
        """返回未被任何款覆盖的时间段（**缺口**）。

        环节 2 的判据要求「缺口全部进 unmatched/」。开头与结尾的缺口也算。
        """
        result: list[tuple[float, float]] = []
        cursor = 0.0
        for seg in self.segments:
            if seg.start > cursor:
                result.append((cursor, seg.start))
            cursor = max(cursor, seg.end)
        if cursor < self.total_duration:
            result.append((cursor, self.total_duration))
        return [(round(a, 3), round(b, 3)) for a, b in result if b - a > 0.05]

    def covered_seconds(self) -> float:
        """被款区间覆盖的总秒数。"""
        return round(sum(seg.duration for seg in self.segments), 3)

    @property
    def unmatched_count(self) -> int:
        """缺口数量（spec §3.2 要求报告显式列出失败款数）。"""
        return len(self.gaps())

    def to_dict(self) -> dict[str, object]:
        return {
            "replay_id": self.replay_id,
            "total_duration": round(self.total_duration, 3),
            "workspace_id": self.workspace_id,
            "segments": [s.to_dict() for s in self.segments],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> StyleLedger:
        raw_segments: list[Any] = list(payload.get("segments", []) or [])
        segments = tuple(
            StyleSegment(
                style_code=str(item.get("style_code", "")),
                start=float(item["start"]),
                end=float(item["end"]),
                title=str(item.get("title", "")),
            )
            for item in raw_segments
        )
        return cls(
            replay_id=str(payload["replay_id"]),
            total_duration=float(payload["total_duration"]),
            segments=segments,
            workspace_id=str(payload.get("workspace_id", "default")),
        )


@dataclass(frozen=True, slots=True)
class SegmentPlan:
    """切分计划：哪些款要切、哪些有警告、哪些时间段落进 unmatched。

    :param ledger: 通过校验的切分结果
    :param unmatched: 未覆盖时间段（缺口）
    :param warnings: 警告条目（不阻断）
    :param l1_metrics: 每段的 L1 原值（ADR-002 决策 1：原值落盘，不算加权分）
    """

    ledger: StyleLedger
    unmatched: tuple[tuple[float, float], ...]
    warnings: tuple[str, ...] = ()
    l1_metrics: dict[str, dict[str, object]] = field(default_factory=dict)

    @property
    def style_codes(self) -> tuple[str, ...]:
        """款号列表。**未归属的段款号为空串**（不是 None）。"""
        return tuple(s.style_code for s in self.ledger.segments)

    @property
    def confirmed_count(self) -> int:
        """已归属到具体款的段数。"""
        return sum(1 for s in self.ledger.segments if s.has_style_code)

    def to_dict(self) -> dict[str, object]:
        return {
            "ledger": self.ledger.to_dict(),
            "unmatched": [{"start": a, "end": b} for a, b in self.unmatched],
            "warnings": list(self.warnings),
            "l1_metrics": self.l1_metrics,
        }


class SegmentPlanBuilder:
    """切分结果的校验与计划生成。

    校验规则（硬失败 = 抛 :class:`SegmentError`）：

    1. 清单为空 → 硬失败（spec §3.3 环节 2：整场识别不出任何款）
    2. 区间越界（``start < 0`` 或 ``end > total_duration``）→ 硬失败
    3. 任一区间 ``end <= start`` → 硬失败
    4. 区间重叠 → 硬失败

    **款号重复仍是硬失败**：阶段一款号恒为空，不会重复；
    同款多段的情形（STD-003 §2）产生在**匹配步骤**（ADR-007），
    由匹配步骤自己去合并，不在切分环节拦。
    """

    def __init__(
        self,
        replay_id: str,
        total_duration: float,
        *,
        workspace_id: str = "default",
    ) -> None:
        self._replay_id = replay_id
        self._total_duration = float(total_duration)
        self._workspace_id = workspace_id

    def build(
        self,
        segments: Iterable[StyleSegment],
        *,
        l1_metrics: dict[str, dict[str, object]] | None = None,
    ) -> SegmentPlan:
        """校验并生成切分计划。

        :param segments: 候选款区间
        :param l1_metrics: 每段的 L1 原值
        """
        items = sorted(segments, key=lambda s: (s.start, s.end))

        if not items:
            raise SegmentError("款清单为空：整场识别不出任何款（spec §3.3 环节 2 硬失败）")

        seen: set[str] = set()
        for seg in items:
            if not seg.style_code:
                continue  # 未归属的段款号为空，不参与重复检查
            if seg.style_code in seen:
                raise SegmentError(f"款号重复: {seg.style_code}")
            seen.add(seg.style_code)

        for seg in items:
            if seg.start < 0:
                raise SegmentError(f"片段起始时间为负: {seg.start}")
            if seg.end > self._total_duration + 0.05:
                raise SegmentError(
                    f"片段结束时间 {seg.end} 超出回放时长 {self._total_duration}"
                )
            if seg.end <= seg.start:
                raise SegmentError(f"片段区间非法: [{seg.start}, {seg.end})")

        for prev, cur in itertools.pairwise(items):
            if cur.start < prev.end - 0.05:
                raise SegmentError(
                    f"片段区间重叠: [{prev.start}, {prev.end}) 与 [{cur.start}, {cur.end})"
                )

        ledger = StyleLedger(
            replay_id=self._replay_id,
            total_duration=self._total_duration,
            segments=tuple(items),
            workspace_id=self._workspace_id,
        )

        warnings: list[str] = []
        for index, seg in enumerate(items):
            label = seg.style_code or f"片段{index + 1}"
            if seg.duration < MIN_STYLE_SECONDS:
                warnings.append(
                    f"{label} 时长 {seg.duration:.1f}s < {MIN_STYLE_SECONDS}s，偏离预期"
                )
            elif seg.duration > MAX_STYLE_SECONDS:
                warnings.append(
                    f"{label} 时长 {seg.duration:.1f}s > {MAX_STYLE_SECONDS}s，偏离预期"
                )

        return SegmentPlan(
            ledger=ledger,
            unmatched=tuple(ledger.gaps()),
            warnings=tuple(warnings),
            l1_metrics=dict(l1_metrics or {}),
        )


def load_plan(path: Path) -> SegmentPlan:
    """从 JSON 文件读回切分计划。

    文件格式与 :meth:`SegmentPlan.to_dict` 一致。
    """
    if not path.exists():
        raise SegmentError(f"切分计划文件不存在: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SegmentError(f"切分计划 JSON 解析失败: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise SegmentError(f"切分计划根节点必须是对象: {path}")
    return SegmentPlan(
        ledger=StyleLedger.from_dict(payload.get("ledger", {})),
        unmatched=tuple(
            (float(item["start"]), float(item["end"]))
            for item in payload.get("unmatched", []) or []
        ),
        warnings=tuple(str(w) for w in payload.get("warnings", []) or []),
        l1_metrics=dict(payload.get("l1_metrics", {}) or {}),
    )


def save_plan(plan: SegmentPlan, path: Path) -> Path:
    """把切分计划写盘，返回写入路径。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(plan.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def segment_key(index: int) -> str:
    """片段标识（用于文件名与 L1 指标键）。

    段号从 1 起，两位补零，与抽帧的 ``f_%04d.jpg`` 风格一致。
    """
    return f"seg{index:02d}"


# ══════════════════════════════════════════════════════════════════════════
# 兼容层：已废弃的「人工款清单录入」入口
# ══════════════════════════════════════════════════════════════════════════
#
# ADR-011 否决了「人工款清单时间轴」作为边界来源（用户能给出起止就能直接切完，
# 流水线在环节 2 空转）。但这三个函数**保留为兼容层**：
#   - 既有测试断言依赖它们（测试断言不许 AI 改 —— STD-002 §5）
#   - 人工兜底录入仍有价值（Q1 的 D 方案），只是不再是**主路径**
#
# 主路径是 :func:`liveclip.gap.detect_gaps` → :func:`liveclip.gap.segments_from_gaps`。


def load_ledger(path: Path) -> StyleLedger:
    """从 JSON 文件读取款清单（**兼容层**，非主路径）。

    文件格式::

        {
          "replay_id": "...",
          "total_duration": 3600.0,
          "segments": [{"style_code": "A001", "start": 0, "end": 600, "title": "..."}]
        }
    """
    if not path.exists():
        raise SegmentError(f"款清单文件不存在: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SegmentError(f"款清单 JSON 解析失败: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise SegmentError(f"款清单根节点必须是对象: {path}")
    return StyleLedger.from_dict(payload)


def save_ledger(ledger: StyleLedger, path: Path) -> None:
    """把款清单写回 JSON 文件（**兼容层**，用于人工兜底录入后的落盘）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(ledger.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def segments_from_rows(rows: Sequence[dict[str, object]]) -> list[StyleSegment]:
    """把「行式」数据转成 :class:`StyleSegment` 列表（**兼容层**）。

    人工兜底录入（Q1 的 D 方案）常以表格形式给出，这里做最小字段校验。
    """
    out: list[StyleSegment] = []
    for index, row in enumerate(rows, start=1):
        try:
            out.append(
                StyleSegment(
                    style_code=str(row["style_code"]).strip(),
                    start=float(row["start"]),  # type: ignore[arg-type]
                    end=float(row["end"]),  # type: ignore[arg-type]
                    title=str(row.get("title", "")).strip(),
                )
            )
        except KeyError as exc:
            raise SegmentError(f"第 {index} 行缺少必需字段: {exc}") from exc
        except (TypeError, ValueError) as exc:
            raise SegmentError(f"第 {index} 行字段类型错误: {exc}") from exc
    return out
