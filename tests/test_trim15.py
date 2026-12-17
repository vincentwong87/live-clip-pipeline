"""15s 精剪单测（``trim15.py``）—— 命中判据两级 + 去重叠 + 句边界吸附。

**纯函数层** —— 不碰 ffmpeg / 真实视频 / 网络。
覆盖：
- ``match_level``：2 严格子串 / 1 宽松（按中文助词切段后各段都在句里）/ 0 不命中；
  重点用例「转述不是摘抄」（``四锦角踝的一个面料`` vs ``四锦角踝的面料``）
- ``split_trim_ranges``：重叠窗口 ⇒ 互不重叠；相邻不重叠不拆；被覆盖的窗口剔除
- ``merge_trim_ranges``：重叠/相邻合并（min_gap 可控）
- ``plan_trim_windows`` + ``_snap_start`` / ``_snap_end``：窗口吸附句边界、软上限截断
"""

from __future__ import annotations

import itertools

from liveclip.trim15 import (
    SellingPointTrim,
    _snap_end,
    _snap_start,
    match_level,
    merge_trim_ranges,
    plan_trim_windows,
    split_trim_ranges,
)

SENTENCES: list[tuple[float, float, str]] = [
    (0.0, 4.0, "a"),
    (4.0, 8.0, "b"),
    (8.0, 12.0, "c"),
    (12.0, 16.0, "d"),
]


def _trim(start: float, end: float, word: str = "卖点") -> SellingPointTrim:
    return SellingPointTrim(
        word=word,
        start=start,
        end=end,
        hit_count=1,
        covered_sentences=1,
        matched=True,
        source_start=start,
        source_end=end,
    )


# ── match_level：两级命中判据 ────────────────────────────────────────────


def test_match_level_strict_substring_returns_two() -> None:
    assert match_level("四锦角踝的面料", "这件衣服是四锦角踝的面料做的") == 2


def test_match_level_loose_paraphrase_returns_one() -> None:
    """转述不是摘抄：「四锦角踝的一个面料」严格不命中、宽松命中。"""
    text = "四锦角踝的一个面料真的很好"
    assert match_level("四锦角踝的面料", text) == 1
    assert "四锦角踝的面料" not in text


def test_match_level_requires_all_segments_in_loose_mode() -> None:
    assert match_level("四锦角踝的面料", "四锦角踝的做工") == 0


def test_match_level_no_hit_returns_zero() -> None:
    assert match_level("四锦角踝的面料", "今天天气不错") == 0


def test_match_level_splits_on_any_punctuation_and_conjunction() -> None:
    # 「、」与「和」都是切分点；两个片段都出现 ⇒ 宽松命中
    assert match_level("面料、做工", "这块面料和做工都不错") == 1


def test_match_level_ignores_short_segments() -> None:
    # 切出来的单字段太短被忽略，整词又不在句里 ⇒ 0
    assert match_level("美的", "好美") == 0


# ── split_trim_ranges：去重叠 ────────────────────────────────────────────


def test_split_trim_ranges_identical_windows_yield_single_range() -> None:
    trims = [_trim(0.0, 8.0), _trim(0.0, 8.0), _trim(0.0, 8.0)]
    assert split_trim_ranges(trims, SENTENCES) == ((0.0, 8.0),)


def test_split_trim_ranges_overlapping_windows_become_disjoint() -> None:
    trims = [_trim(0.0, 8.0), _trim(4.0, 12.0)]
    parts = split_trim_ranges(trims, SENTENCES)
    assert parts == ((0.0, 8.0), (8.0, 12.0))
    for (_start_a, end_a), (start_b, _end_b) in itertools.pairwise(parts):
        assert end_a <= start_b


def test_split_trim_ranges_fully_covered_window_dropped() -> None:
    trims = [_trim(0.0, 12.0), _trim(4.0, 8.0)]
    assert split_trim_ranges(trims, SENTENCES) == ((0.0, 12.0),)


def test_split_trim_ranges_adjacent_windows_are_not_split() -> None:
    trims = [_trim(0.0, 8.0), _trim(8.0, 12.0)]
    assert split_trim_ranges(trims, SENTENCES) == ((0.0, 8.0), (8.0, 12.0))


def test_split_trim_ranges_ignores_empty_or_inverted_windows() -> None:
    assert split_trim_ranges([_trim(5.0, 5.0), _trim(8.0, 4.0)], SENTENCES) == ()


# ── merge_trim_ranges：合并重叠/相邻 ────────────────────────────────────


def test_merge_trim_ranges_merges_overlap_and_adjacent() -> None:
    trims = [_trim(10.0, 20.0), _trim(0.0, 10.0), _trim(15.0, 25.0)]
    assert merge_trim_ranges(trims) == ((0.0, 25.0),)


def test_merge_trim_ranges_respects_min_gap() -> None:
    trims = [_trim(0.0, 10.0), _trim(12.0, 20.0)]
    assert merge_trim_ranges(trims) == ((0.0, 10.0), (12.0, 20.0))
    assert merge_trim_ranges(trims, min_gap=2.0) == ((0.0, 20.0),)


def test_merge_trim_ranges_ignores_empty_windows() -> None:
    assert merge_trim_ranges([_trim(5.0, 5.0)]) == ()


# ── _snap_start / _snap_end：句边界吸附 ─────────────────────────────────


def test_snap_start_and_end_inside_sentence() -> None:
    sentences = [(0.0, 4.0, "a"), (4.0, 8.0, "b"), (8.0, 12.0, "c")]
    assert _snap_start(sentences, 5.0) == 4.0  # 落句内 ⇒ 句首
    assert _snap_end(sentences, 5.0) == 8.0  # 落句内 ⇒ 句尾


def test_snap_start_and_end_in_gap() -> None:
    sentences = [(0.0, 4.0, "a"), (10.0, 14.0, "b")]
    assert _snap_start(sentences, 6.0) == 10.0  # 句间空隙 ⇒ 下一句句首
    assert _snap_end(sentences, 6.0) == 4.0  # 句间空隙 ⇒ 前一句句尾


# ── plan_trim_windows ────────────────────────────────────────────────────


def test_plan_trim_windows_snaps_to_sentence_boundaries() -> None:
    sentences = [
        (0.0, 4.0, "四经绞罗面料好"),
        (4.0, 8.0, "随便聊聊"),
        (8.0, 12.0, "这个做工很好"),
        (12.0, 16.0, "谢谢"),
        (16.0, 20.0, "再见"),
    ]
    plan = plan_trim_windows(
        [("四经绞罗", 0.0, 20.0)], sentences, window_seconds=15.0, max_seconds=30.0
    )
    assert len(plan.trims) == 1
    trim = plan.trims[0]
    assert trim.word == "四经绞罗"
    assert trim.start == 0.0  # 句首
    assert trim.end == 16.0  # raw 终点 15 落句内 ⇒ 吸到该句句尾 16
    assert trim.matched is True
    assert trim.truncated is False
    assert 0.0 <= trim.start < trim.end <= 20.0


def test_plan_trim_windows_truncates_at_max_seconds() -> None:
    sentences = [(0.0, 4.0, "四经绞罗面料好"), (4.0, 8.0, "随便聊聊"), (8.0, 12.0, "这个做工很好")]
    plan = plan_trim_windows(
        [("四经绞罗", 0.0, 12.0)], sentences, window_seconds=15.0, max_seconds=5.0
    )
    trim = plan.trims[0]
    assert trim.truncated is True
    assert trim.end == 5.0
    assert trim.duration == 5.0


def test_plan_trim_windows_respects_search_range() -> None:
    sentences = [
        (0.0, 4.0, "四经绞罗"),
        (4.0, 5.0, "别的"),
        (8.0, 12.0, "四经绞罗又出现"),
    ]
    plan = plan_trim_windows(
        [("四经绞罗", 8.0, 12.0)], sentences, window_seconds=15.0, max_seconds=30.0
    )
    trim = plan.trims[0]
    assert trim.start == 8.0
    assert trim.end == 12.0


def test_plan_trim_windows_without_sentences_leaves_empty_window() -> None:
    plan = plan_trim_windows([("词", 100.0, 120.0)], SENTENCES, window_seconds=15.0)
    trim = plan.trims[0]
    assert trim.start == trim.end == 100.0
    assert trim.matched is False
    assert trim.hit_count == 0
    assert trim.covered_sentences == 0
