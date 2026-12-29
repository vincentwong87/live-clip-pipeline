"""快手切段：按**静音 gap** 切段（ADR-062 决策 2，供 analyze 逐段调 LLM）。

**为什么需要**：``analyze`` 是**逐段调 LLM**（ADR-034 决策 1），需要「段」输入。
TikTok 链路的段来自 A-1 prescreen（粗切段 = 画面空档）；快手上没有 prescreen，
补这个轻量切段步骤 —— **只切段、不淘汰**（短片段淘汰已由入口 gate +
``short_clip_gate`` 承担）。

切段口径（**复用既有 gap 原语**，不新写检测逻辑）：

- **静音 gap**：ASR 相邻句之间的静音区间 ``[前句.end, 后句.start]``
  （转写句时间戳 = 音频轴；若存在 ``<raw>.timeline.json`` 由调用方先换算到容器轴）。
  间隔 ≥ ``min_gap_seconds`` 才算一个「空档」；
- **切分逻辑复用** :func:`liveclip.gap.segments_from_gaps`（与 A-1/segment 同源）：
  空档两端即段边界，空档本身不属于任何段；相邻两段都短于 ``min_segment_seconds``
  时合并（假阳性缓解，防切出一堆碎片）；
- **无 gap 的短回放退化为单段**（``gaps=()`` ⇒ ``segments_from_gaps`` 返回
  ``[(0, total_duration)]``），不强制切。

本模块是**纯函数**（无 IO、无 LLM）。
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from liveclip.gap import Gap, segments_from_gaps

__all__ = [
    "SegmentBoundary",
    "asr_silence_gaps",
    "parse_transcript_rows",
    "segment_by_silence",
]

#: 静音 gap 的信号名（写进 :class:`~liveclip.gap.Gap.signal`，仅留痕）
SILENCE_SIGNAL = "asr_silence"


@dataclass(frozen=True, slots=True)
class SegmentBoundary:
    """一个切段的边界（全场绝对秒，1 起序号）。"""

    index: int
    start: float
    end: float
    #: 本段之前的静音 gap 时长（秒；首段 0.0）
    gap_before: float = 0.0
    #: 段内句数
    sentence_count: int = 0

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


def parse_transcript_rows(sentences: Sequence[Any]) -> list[dict[str, Any]]:
    """转写 ``sentences[]`` → 规整后的 ``[{index, start, end, text}]``（按时间升序）。

    文本优先 ``text_corrected``（与 analyze / opening_cut 同口径）。
    """
    rows: list[dict[str, Any]] = []
    for position, row in enumerate(sentences, start=1):
        if not isinstance(row, Mapping):
            continue
        try:
            start = float(row.get("start", 0.0) or 0.0)
            end = float(row.get("end", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        rows.append(
            {
                "index": int(row.get("index", position) or position),
                "start": start,
                "end": end,
                "text": str(row.get("text_corrected") or row.get("text") or ""),
            }
        )
    rows.sort(key=lambda r: (r["start"], r["index"]))
    return rows


def asr_silence_gaps(
    sentences: Sequence[Any],
    *,
    min_gap_seconds: float,
) -> tuple[Gap, ...]:
    """ASR 句间静音 gap（≥ ``min_gap_seconds``）→ :class:`~liveclip.gap.Gap` 列表。

    静音区间 = ``[前句.end, 后句.start]``（相邻两句之间的无语音段）。
    句间重叠 / 紧贴（``后句.start <= 前句.end``）⇒ 不是静音，跳过。
    """
    if min_gap_seconds <= 0:
        raise ValueError(f"min_gap_seconds 必须为正：{min_gap_seconds}")
    rows = parse_transcript_rows(sentences)
    gaps: list[Gap] = []
    for prev, nxt in itertools.pairwise(rows):
        start = float(prev["end"])
        end = float(nxt["start"])
        if end - start >= min_gap_seconds:
            gaps.append(
                Gap(
                    start=start,
                    end=end,
                    mean_motion=0.0,
                    max_motion=0.0,
                    signal=SILENCE_SIGNAL,
                )
            )
    return tuple(gaps)


def segment_by_silence(
    sentences: Sequence[Any],
    *,
    total_duration: float,
    min_gap_seconds: float,
    min_segment_seconds: float = 30.0,
) -> tuple[SegmentBoundary, ...]:
    """按静音 gap 切段 → 段边界列表（复用 :func:`segments_from_gaps`）。

    :param sentences: ``transcript.json`` 的 ``sentences[]``（已换算到目标时间轴）
    :param total_duration: 回放总时长（秒，与句时间戳同轴）
    :param min_gap_seconds: 句间静音 ≥ 本值 ⇒ 断段
    :param min_segment_seconds: 相邻两段都短于本值 ⇒ 合并（防碎片）
    :return: 段边界（>=1 段；无 gap ⇒ 整条单段）
    """
    rows = parse_transcript_rows(sentences)
    duration = float(total_duration or 0.0)
    if duration <= 0:
        duration = max((float(r["end"]) for r in rows), default=0.0)
    if duration <= 0:
        return ()
    gaps = asr_silence_gaps(rows, min_gap_seconds=min_gap_seconds)
    bounds = segments_from_gaps(
        gaps,
        total_duration=duration,
        min_style_seconds=min_segment_seconds,
    )
    out: list[SegmentBoundary] = []
    for index, (start, end) in enumerate(bounds, start=1):
        if end <= start:
            continue
        in_seg = [r for r in rows if float(r["start"]) < end and float(r["end"]) > start]
        gap_before = 0.0
        if out:
            gap_before = max(0.0, start - out[-1].end)  # 合并后可含 gap，仅留痕实际间隔
        out.append(
            SegmentBoundary(
                index=index,
                start=round(float(start), 3),
                end=round(float(end), 3),
                gap_before=round(gap_before, 3),
                sentence_count=len(in_seg),
            )
        )
    # 合并导致序号可能不连续？重新编号保证 1..N
    return tuple(
        SegmentBoundary(
            index=i,
            start=b.start,
            end=b.end,
            gap_before=b.gap_before,
            sentence_count=b.sentence_count,
        )
        for i, b in enumerate(out, start=1)
    )
