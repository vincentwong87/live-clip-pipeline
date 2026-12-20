"""dense 卖点锚定纯计算单测（``src/liveclip/dense_anchor.py``）—— 核心是精剪预估时长。

scoring dense 风格的 ``duration_fit`` 输入 = ``dense_estimated_seconds``；
trim15concat 实剪用同一个 ``anchor_dense_subclauses``（再叠加 15s 地板）。
本文件钉住预估时长的边界：

- strict 命中 → 子句前后延伸到句末标点；
- 多个卖点落同一子句 → 区间并集不重复计时；
- 不同子句（字级停顿 >300ms 断开）→ 各自时长求和；
- 组区间吸附阈值：子句与组交集 <50% 丢弃、≥50% 保留；
- 无字级时间戳 → 退化为整句锚定；
- 无卖点/无命中 → 0.0；
- 预估不过 15s 地板（``dense_pick_sentences`` 才过地板）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from liveclip.dense_anchor import (
    DenseSentence,
    TimedChar,
    dense_estimated_seconds,
    dense_pick_sentences,
)


def _uniform_chars(text: str, *, start_ms: int = 0, step_ms: int = 500) -> tuple[TimedChar, ...]:
    return tuple(
        TimedChar(char=ch, start_ms=start_ms + i * step_ms, end_ms=start_ms + (i + 1) * step_ms)
        for i, ch in enumerate(text)
    )


def _chars_from_spans(text: str, spans: tuple[tuple[int, int], ...]) -> tuple[TimedChar, ...]:
    assert len(text) == len(spans)
    return tuple(
        TimedChar(char=ch, start_ms=start_ms, end_ms=end_ms)
        for ch, (start_ms, end_ms) in zip(text, spans, strict=True)
    )


def _group(*words: str) -> Any:
    return SimpleNamespace(selling_points=list(words))


def test_dense_estimated_seconds_strict_hit_extends_to_sentence_end() -> None:
    sentence = DenseSentence(
        start=0.0,
        end=3.5,
        text="这是真丝面料。",
        chars=_uniform_chars("这是真丝面料。"),
    )
    estimate = dense_estimated_seconds(
        group=_group("真丝"),
        sentences=(sentence,),
        group_start=0.0,
        group_end=3.5,
    )
    assert estimate == 3.5


def test_dense_estimated_seconds_merges_overlapping_subclauses() -> None:
    """两个卖点落同一子句 → 并集只计一次（不是 3.5 + 3.5）。"""
    sentence = DenseSentence(
        start=0.0,
        end=3.5,
        text="真丝面料很好。",
        chars=_uniform_chars("真丝面料很好。"),
    )
    estimate = dense_estimated_seconds(
        group=_group("真丝", "面料"),
        sentences=(sentence,),
        group_start=0.0,
        group_end=3.5,
    )
    assert estimate == 3.5


def test_dense_estimated_seconds_sums_separate_subclauses() -> None:
    """字级停顿 >300ms 断成两个子句 → 时长求和（2.0s + 2.0s）。"""
    text = "真丝面料盘扣工艺"
    spans = (
        (0, 500),
        (500, 1000),
        (1000, 1500),
        (1500, 2000),
        (2400, 2900),
        (2900, 3400),
        (3400, 3900),
        (3900, 4400),
    )
    sentence = DenseSentence(start=0.0, end=4.4, text=text, chars=_chars_from_spans(text, spans))
    estimate = dense_estimated_seconds(
        group=_group("真丝", "盘扣"),
        sentences=(sentence,),
        group_start=0.0,
        group_end=4.4,
    )
    assert estimate == pytest.approx(4.0)


def test_dense_estimated_seconds_group_overlap_threshold() -> None:
    """子句主体在组内（≥50%）才保留：0.4 丢弃 → 0.0；0.5 保留 → 10.0。"""
    text = "零一二三四五六七八九"
    sentence = DenseSentence(
        start=0.0,
        end=10.0,
        text=text,
        chars=_uniform_chars(text, step_ms=1000),
    )
    dropped = dense_estimated_seconds(
        group=_group("五六"),
        sentences=(sentence,),
        group_start=6.0,
        group_end=12.0,
    )
    kept = dense_estimated_seconds(
        group=_group("五六"),
        sentences=(sentence,),
        group_start=5.0,
        group_end=12.0,
    )
    assert dropped == 0.0
    assert kept == 10.0


def test_dense_estimated_seconds_without_char_timestamps_falls_back_to_sentence() -> None:
    sentence = DenseSentence(start=10.0, end=16.0, text="真丝面料很好", chars=None)
    estimate = dense_estimated_seconds(
        group=_group("真丝"),
        sentences=(sentence,),
        group_start=0.0,
        group_end=20.0,
    )
    assert estimate == 6.0


def test_dense_estimated_seconds_no_hit_returns_zero() -> None:
    sentence = DenseSentence(
        start=0.0,
        end=3.5,
        text="这是真丝面料。",
        chars=_uniform_chars("这是真丝面料。"),
    )
    assert (
        dense_estimated_seconds(
            group=_group(),
            sentences=(sentence,),
            group_start=0.0,
            group_end=3.5,
        )
        == 0.0
    )
    assert (
        dense_estimated_seconds(
            group=_group("不存在的词"),
            sentences=(sentence,),
            group_start=0.0,
            group_end=3.5,
        )
        == 0.0
    )


def test_dense_estimated_seconds_ignores_floor_but_dense_pick_applies_it() -> None:
    """预估时长不过 15s 地板；``dense_pick_sentences(min_out_seconds=15.0)`` 才丢弃。"""
    sentence = DenseSentence(
        start=0.0,
        end=3.5,
        text="这是真丝面料。",
        chars=_uniform_chars("这是真丝面料。"),
    )
    group = _group("真丝")
    estimate = dense_estimated_seconds(
        group=group,
        sentences=(sentence,),
        group_start=0.0,
        group_end=3.5,
    )
    assert estimate == 3.5

    floored = dense_pick_sentences(
        group=group,
        sentences=(sentence,),
        group_start=0.0,
        group_end=3.5,
        min_out_seconds=15.0,
    )
    assert floored.parts == ()
    assert floored.selling_points_hit == ()

    unfloored = dense_pick_sentences(
        group=group,
        sentences=(sentence,),
        group_start=0.0,
        group_end=3.5,
        min_out_seconds=0.0,
    )
    assert unfloored.parts == ((0.0, 3.5),)
    assert unfloored.selling_points_hit == ("真丝",)
