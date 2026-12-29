"""纯函数：**dense 话题单元 减 违禁句区间**（ADR-062 决策 3，规则优先）。

职责（ADR-062）：开价承担两个职责、拆开处理 ——

| 职责 | 谁做 | 说明 |
|---|---|---|
| **合规不漏**（开价话术必须被剔除） | **规则**（``opening_cut.scan_banned_words``） | 圈出违禁句区间，硬剪 |
| **内容边界**（话术到哪结束、之后回没回讲卖点） | **LLM**（``analyze`` 找 dense） | 开价话术天然不标 dense；开价后回讲卖点的内容被保住 |

本模块是「合并口径」的纯函数实现（无 IO、无 LLM）：

- **规则优先**：最终单元 = ``dense_ranges`` **减去** 违禁句区间；
- 与违禁句重叠的 dense ⇒ **剪掉重叠部分**（剩下的碎片保留；碎片短于
  ``min_piece_seconds`` 丢弃）；
- 整个 dense 被违禁句覆盖率 100%（无剩余碎片）⇒ **丢弃**，但**不静默丢** ——
  ``trace`` 逐条记录每段 dense 原始区间、保留碎片、被剪掉的部分、动作
  （``kept`` / ``trimmed`` / ``dropped``），写进 ``dense_final.json`` 的留痕；
- 时间口径：输入 dense 与违禁句区间都必须是**同一轴的全场绝对秒**
  （analyze 已把句时间戳换算到容器轴、dense 相对段起点秒 ⇒ 编排层加段起点
  还原成全场绝对秒后再调本函数）。

下游消费方（subcopy / scoring / trim15）通过 :func:`dense_source_path` 取权威源：
有 ``segments/dense_final.json`` 就用它（快手链路），否则退回
``segments/analysis_llm.json``（TikTok 链路，行为不变）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = [
    "ANALYSIS_NAME",
    "DENSE_FINAL_NAME",
    "dense_ranges_minus_banned",
    "dense_source_path",
    "merge_intervals",
    "subtract_intervals",
]

#: 合并产物文件名（``work/<unit_dir>/segments/dense_final.json``）
DENSE_FINAL_NAME = "dense_final.json"
#: A-2b 原始产物（TikTok 链路仍是权威源；快手链路只作合并输入）
ANALYSIS_NAME = "analysis_llm.json"

Interval = tuple[float, float]


def dense_source_path(seg_dir: Path) -> Path:
    """下游读 dense 的权威源：有 ``dense_final.json`` 用它，否则 ``analysis_llm.json``。"""
    final = seg_dir / DENSE_FINAL_NAME
    if final.exists():
        return final
    return seg_dir / ANALYSIS_NAME


def merge_intervals(intervals: Sequence[Interval]) -> tuple[Interval, ...]:
    """区间并集（去重叠/相邻合并，按起点升序）。忽略 ``end <= start`` 的退化区间。"""
    cleaned = sorted((float(s), float(e)) for s, e in intervals if float(e) > float(s))
    merged: list[list[float]] = []
    for start, end in cleaned:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return tuple((round(s, 3), round(e, 3)) for s, e in merged)


def subtract_intervals(
    start: float,
    end: float,
    banned: Sequence[Interval],
) -> tuple[Interval, ...]:
    """从 ``[start, end]`` 减去 ``banned``（先做并集）→ 保留碎片（升序）。"""
    if end <= start:
        return ()
    pieces: list[Interval] = []
    cursor = float(start)
    for b_start, b_end in merge_intervals(banned):
        if b_end <= cursor:
            continue
        if b_start >= end:
            break
        if b_start > cursor:
            pieces.append((cursor, min(b_start, end)))
        cursor = max(cursor, b_end)
        if cursor >= end:
            break
    if cursor < end:
        pieces.append((cursor, end))
    return tuple((round(s, 3), round(e, 3)) for s, e in pieces if e > s)


def dense_ranges_minus_banned(
    dense_ranges: Sequence[Any],
    banned_intervals: Sequence[Interval],
    *,
    min_piece_seconds: float = 0.5,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """**dense 减违禁句**（规则优先）+ 留痕。

    :param dense_ranges: 每项 ``{"start": 绝对秒, "end": 绝对秒, "selling_points": [...]}``
    :param banned_intervals: 违禁句区间（全场绝对秒，``(start, end)``）
    :param min_piece_seconds: 剪后碎片下限（秒）—— 短于此的碎片不保留（避免毫秒残渣）
    :return: ``(kept_ranges, trace)``

        - ``kept_ranges``：保留的 dense（绝对秒，``selling_points`` 原样随 dense 走）；
        - ``trace``：逐条输入 dense 的处理记录（``action`` = kept / trimmed / dropped）。
    """
    merged_banned = merge_intervals(banned_intervals)
    kept: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    for row in dense_ranges:
        if not isinstance(row, Mapping):
            continue
        try:
            start = float(row.get("start", 0.0) or 0.0)
            end = float(row.get("end", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if end <= start:
            continue
        raw_points = row.get("selling_points") or []
        if isinstance(raw_points, str):
            raw_points = [raw_points]
        points = [str(p).strip() for p in raw_points if str(p).strip()]
        pieces_all = subtract_intervals(start, end, merged_banned)
        pieces_keep = [(s, e) for s, e in pieces_all if (e - s) >= min_piece_seconds]
        # 被剪掉的区间 = 原始区间 − 保留碎片（含「太短被丢弃的碎片」）
        cut_away: list[Interval] = []
        if not pieces_keep:
            cut_away = [(round(start, 3), round(end, 3))]
            action = "dropped"
        else:
            cursor = start
            for s, e in pieces_keep:
                if s > cursor + 1e-6:
                    cut_away.append((round(cursor, 3), round(s, 3)))
                cursor = e
            if cursor < end - 1e-6:
                cut_away.append((round(cursor, 3), round(end, 3)))
            action = "trimmed" if cut_away else "kept"
            for s, e in pieces_keep:
                kept.append(
                    {
                        "start": round(s, 3),
                        "end": round(e, 3),
                        "selling_points": list(points),
                    }
                )
        trace.append(
            {
                "original": {
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "selling_points": list(points),
                },
                "action": action,
                "kept_pieces": [[round(s, 3), round(e, 3)] for s, e in pieces_keep],
                "cut_away": [[s, e] for s, e in cut_away],
            }
        )
    kept.sort(key=lambda r: (float(r["start"]), float(r["end"])))
    return kept, trace
