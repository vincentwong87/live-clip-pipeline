"""按款切分（spec 环节 2，V1a）。

Q1 建议默认值 = **A 直播脚本为主 + D 人工输入兜底**。所以本模块的核心数据结构
是「款清单时间轴」：款号 + 起止时间 + 标题。人工录入与脚本解析产出同一种结构，
下游环节不关心来源。

节目标准（spec §3.3 环节 2）：
- 硬失败：整场识别不出任何款；款清单为空
- 警告：单款时长 <5min 或 >20min
- 判据：每款片段起止时间落在回放时间轴内、不重叠；缺口全部进 ``unmatched/``

幂等键（spec §3.5）：回放 ID + 款号；重跑时覆盖（此环节无人工产物）。
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any
from pathlib import Path

__all__ = [
    "MAX_STYLE_SECONDS",
    "MIN_STYLE_SECONDS",
    "SegmentError",
    "SegmentPlan",
    "SegmentPlanBuilder",
    "StyleLedger",
    "StyleSegment",
]

#: 单款时长下界（秒）—— 低于此值记为警告
MIN_STYLE_SECONDS = 5 * 60
#: 单款时长上界（秒）—— 高于此值记为警告
MAX_STYLE_SECONDS = 20 * 60


class SegmentError(ValueError):
    """款清单本身不合法（空清单、时间越界、重叠）。"""


@dataclass(frozen=True, slots=True)
class StyleSegment:
    """一个款号在回放时间轴上的区间。

    :param style_code: 款号（同一场回放内唯一）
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
    """一场回放的完整款清单。

    :param replay_id: 平台回放 ID（幂等键的一半）
    :param total_duration: 回放总时长（秒）
    :param segments: 按 start 升序排列的款区间
    """

    replay_id: str
    total_duration: float
    segments: tuple[StyleSegment, ...] = field(default_factory=tuple)

    def gaps(self) -> list[tuple[float, float]]:
        """返回未被任何款覆盖的时间段。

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

    def to_dict(self) -> dict[str, object]:
        return {
            "replay_id": self.replay_id,
            "total_duration": round(self.total_duration, 3),
            "segments": [s.to_dict() for s in self.segments],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> StyleLedger:
        raw_segments: list[Any] = list(payload.get("segments", []) or [])
        segments = tuple(
            StyleSegment(
                style_code=str(item["style_code"]),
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
        )


@dataclass(frozen=True, slots=True)
class SegmentPlan:
    """切分计划：哪些款要切、哪些有警告、哪些时间段落进 unmatched。

    :param ledger: 通过校验的款清单
    :param unmatched: 未覆盖时间段
    :param warnings: 警告条目（不阻断）
    """

    ledger: StyleLedger
    unmatched: tuple[tuple[float, float], ...]
    warnings: tuple[str, ...] = ()

    @property
    def style_codes(self) -> tuple[str, ...]:
        return tuple(s.style_code for s in self.ledger.segments)

    def to_dict(self) -> dict[str, object]:
        return {
            "ledger": self.ledger.to_dict(),
            "unmatched": [{"start": a, "end": b} for a, b in self.unmatched],
            "warnings": list(self.warnings),
        }


class SegmentPlanBuilder:
    """款清单校验与切分计划生成。

    校验规则（硬失败 = 抛 :class:`SegmentError`）：

    1. 清单为空 → 硬失败
    2. 款号重复 → 硬失败
    3. 任一区间越界（``start < 0`` 或 ``end > total_duration``）→ 硬失败
    4. 任一区间 ``end <= start`` → 硬失败
    5. 区间重叠 → 硬失败
    """

    def __init__(self, replay_id: str, total_duration: float) -> None:
        self._replay_id = replay_id
        self._total_duration = float(total_duration)

    def build(self, segments: Iterable[StyleSegment]) -> SegmentPlan:
        """校验并生成切分计划。"""
        items = sorted(segments, key=lambda s: (s.start, s.end))

        if not items:
            raise SegmentError("款清单为空：整场识别不出任何款（spec §3.3 环节 2 硬失败）")

        seen: set[str] = set()
        for seg in items:
            if not seg.style_code:
                raise SegmentError("存在款号为空的条目")
            if seg.style_code in seen:
                raise SegmentError(f"款号重复: {seg.style_code}")
            seen.add(seg.style_code)

        for seg in items:
            if seg.start < 0:
                raise SegmentError(f"款 {seg.style_code} 起始时间为负: {seg.start}")
            if seg.end > self._total_duration + 0.05:
                raise SegmentError(
                    f"款 {seg.style_code} 结束时间 {seg.end} 超出回放时长 {self._total_duration}"
                )
            if seg.end <= seg.start:
                raise SegmentError(f"款 {seg.style_code} 区间非法: [{seg.start}, {seg.end})")

        for prev, cur in itertools.pairwise(items):
            if cur.start < prev.end - 0.05:
                raise SegmentError(
                    f"款区间重叠: {prev.style_code} [{prev.start}, {prev.end}) "
                    f"与 {cur.style_code} [{cur.start}, {cur.end})"
                )

        ledger = StyleLedger(
            replay_id=self._replay_id,
            total_duration=self._total_duration,
            segments=tuple(items),
        )

        warnings: list[str] = []
        for seg in items:
            if seg.duration < MIN_STYLE_SECONDS:
                warnings.append(
                    f"款 {seg.style_code} 时长 {seg.duration:.1f}s < {MIN_STYLE_SECONDS}s，偏离预期"
                )
            elif seg.duration > MAX_STYLE_SECONDS:
                warnings.append(
                    f"款 {seg.style_code} 时长 {seg.duration:.1f}s > {MAX_STYLE_SECONDS}s，偏离预期"
                )

        return SegmentPlan(
            ledger=ledger,
            unmatched=tuple(ledger.gaps()),
            warnings=tuple(warnings),
        )


# ── 款清单读写 ──────────────────────────────────────────────────────────────


def load_ledger(path: Path) -> StyleLedger:
    """从 JSON 文件读取款清单。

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
    """把款清单写回 JSON 文件（用于人工兜底录入后的落盘）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(ledger.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def segments_from_rows(rows: Sequence[dict[str, object]]) -> list[StyleSegment]:
    """把「行式」数据转成 :class:`StyleSegment` 列表。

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
