"""``liveclip.benchmark.label`` 单测 —— 三层读写 / 坏行容错 / 解析 / 中断续标。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from liveclip.benchmark.label import (
    GoldError,
    L1Answer,
    build_label_items,
    gold_layer_dir,
    label_session,
    load_gold,
    parse_bool,
    parse_correct_word,
    parse_issues,
    parse_l1_input,
    parse_l3_decision,
    parse_usable,
    write_gold,
)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _reader(answers: list[str]) -> Callable[[str], str]:
    it = iter(answers)

    def read(prompt: str) -> str:
        try:
            return next(it)
        except StopIteration as exc:
            raise AssertionError(f"测试输入用尽：{prompt}") from exc

    return read


def _silent(_msg: str) -> None:
    pass


def test_gold_roundtrip_three_layers(tmp_path: Path) -> None:
    version_dir = tmp_path / "benchmark" / "v1"
    l1 = [{"group_id": 7, "keep": "keep", "tier": "推荐", "annotator": "me", "annotated_at": "t"}]
    l3 = [{"word": "真丝", "decision": "收", "annotator": "me", "annotated_at": "t"}]
    l2 = [
        {
            "group_id": 7,
            "title_usable": "可用",
            "desc_usable": "需改",
            "selling_usable": "不可用",
            "issues": ["夸大"],
            "annotator": "me",
            "annotated_at": "t",
        }
    ]
    for layer, rows in (("L1", l1), ("L3", l3), ("L2", l2)):
        write_gold(version_dir, layer, rows, session_id="s1")
        assert (gold_layer_dir(version_dir, "s1") / f"{layer}.json").is_file()
        assert load_gold(version_dir, layer, "s1") == rows
        # 兼容直接传场次 gold 目录
        assert load_gold(gold_layer_dir(version_dir, "s1"), layer) == rows


def test_load_gold_missing_and_corrupt_return_empty(tmp_path: Path) -> None:
    version_dir = tmp_path / "benchmark" / "v1"
    assert load_gold(version_dir, "L1", "s1") == []
    path = gold_layer_dir(version_dir, "s1") / "L1.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    assert load_gold(version_dir, "L1", "s1") == []
    path.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    assert load_gold(version_dir, "L1", "s1") == []


def test_load_gold_skips_bad_rows_and_last_write_wins(tmp_path: Path) -> None:
    version_dir = tmp_path / "benchmark" / "v1"
    rows: list[Any] = [
        {"group_id": 1, "keep": "keep", "tier": "推荐"},
        {"group_id": "2", "keep": "keep"},  # group_id 非 int → 跳过
        {"group_id": 3, "keep": "maybe"},  # keep 非法 → 跳过
        "not-a-dict",
        {"group_id": 4, "keep": "drop", "tier": "不要"},
        {"group_id": 1, "keep": "drop", "tier": "不要"},  # 同 key 后写覆盖
    ]
    _write_json(gold_layer_dir(version_dir, "s1") / "L1.json", rows)
    loaded = load_gold(version_dir, "L1", "s1")
    assert [(r["group_id"], r["keep"]) for r in loaded] == [(1, "drop"), (4, "drop")]

    _write_json(
        gold_layer_dir(version_dir, "s1") / "L3.json",
        [
            {"word": "真丝", "decision": "收"},
            {"word": "", "decision": "收"},
            {"word": "假词", "decision": "???"},
            {"word": "香云纱", "decision": "不收"},
        ],
    )
    assert [r["word"] for r in load_gold(version_dir, "L3", "s1")] == ["真丝", "香云纱"]


def test_gold_invalid_layer_raises(tmp_path: Path) -> None:
    with pytest.raises(GoldError):
        load_gold(tmp_path, "L9", "s1")
    with pytest.raises(GoldError):
        write_gold(tmp_path, "L9", [], session_id="s1")


def test_write_gold_multi_session_requires_session_id(tmp_path: Path) -> None:
    version_dir = tmp_path / "benchmark" / "v1"
    (version_dir / "gold" / "s1").mkdir(parents=True)
    (version_dir / "gold" / "s2").mkdir(parents=True)
    with pytest.raises(GoldError, match="session_id"):
        write_gold(version_dir, "L1", [])


def test_parse_l1_input() -> None:
    assert parse_l1_input("k1") == L1Answer(kind="record", keep="keep", tier="推荐")
    assert parse_l1_input("k2") == L1Answer(kind="record", keep="keep", tier="可用")
    assert parse_l1_input("k3") == L1Answer(kind="record", keep="keep", tier="不要")
    assert parse_l1_input("K") == L1Answer(kind="record", keep="keep", tier="可用")
    assert parse_l1_input("keep 1") == L1Answer(kind="record", keep="keep", tier="推荐")
    drop = parse_l1_input("d")
    assert (
        drop is not None and drop.kind == "record" and drop.keep == "drop" and drop.tier == "不要"
    )
    assert (parse_l1_input("s") or drop).kind == "skip"
    assert (parse_l1_input("") or drop).kind == "skip"
    assert (parse_l1_input("q") or drop).kind == "quit"
    assert parse_l1_input("zzz") is None


def test_parse_l3_l2_helpers() -> None:
    assert parse_l3_decision("y") == "收"
    assert parse_l3_decision("n") == "不收"
    assert parse_l3_decision("") == "skip"
    assert parse_l3_decision("q") == "quit"
    assert parse_l3_decision("???") is None
    assert parse_correct_word("", "四经绞罗") == "四经绞罗"
    assert parse_correct_word("四经角踝", "四经绞罗") == "四经角踝"
    assert parse_bool("y") is True
    assert parse_bool("n") is False
    assert parse_usable("1") == "可用"
    assert parse_usable("2") == "需改"
    assert parse_usable("3") == "不可用"
    assert parse_usable("s") == "skip"
    assert parse_usable("q") == "quit"
    assert parse_usable("x") is None
    assert parse_issues("错字，夸大、卖点不成立") == ["错字", "夸大", "卖点不成立"]
    assert parse_issues(" ") == []


def test_label_session_l1_interrupt_and_resume(tmp_path: Path) -> None:
    root = tmp_path
    recut = root / "recut" / "s1"
    _write_json(
        recut / "scoring" / "quality_score.json",
        {
            "scores": [
                {"group_id": 4, "final_score": 70.0, "verdict": "✅ 自动放行", "duration": 30.0},
                {"group_id": 7, "final_score": 75.03, "verdict": "✅ 自动放行", "duration": 82.9},
                {"group_id": 9, "final_score": 60.0, "verdict": "⚠️ 需人看", "duration": 12.0},
                {"group_id": 11, "final_score": 73.0, "verdict": "✅ 自动放行", "duration": 20.0},
            ]
        },
    )
    version_dir = root / "benchmark" / "v1"
    items, source = build_label_items(version_dir, "L1", "s1")
    assert [it.payload["group_id"] for it in items] == [7, 11, 4, 9]  # 按 final_score 降序
    assert source is not None and source.endswith("quality_score.json")

    # 第一轮：标 2 条后 q 退出（中断）⇒ 已标已落盘
    stats1 = label_session(
        version_dir,
        "L1",
        "s1",
        annotator="tester",
        input_fn=_reader(["k1", "d", "q"]),
        print_fn=_silent,
    )
    assert stats1.total_items == 4
    assert stats1.newly_labeled == 2
    rows = load_gold(version_dir, "L1", "s1")
    assert [(r["group_id"], r["keep"], r["tier"]) for r in rows] == [
        (7, "keep", "推荐"),
        (11, "drop", "不要"),
    ]
    assert all(r["annotator"] == "tester" and r["annotated_at"] for r in rows)

    # 第二轮续标：已标的跳过，从 4 开始；一条跳过 + 一条标注
    stats2 = label_session(
        version_dir,
        "L1",
        "s1",
        annotator="tester",
        input_fn=_reader(["s", "k2"]),
        print_fn=_silent,
    )
    assert stats2.already_labeled == 2
    assert stats2.newly_labeled == 1
    assert stats2.skipped == 1
    rows = load_gold(version_dir, "L1", "s1")
    assert [(r["group_id"], r["keep"], r["tier"]) for r in rows] == [
        (7, "keep", "推荐"),
        (11, "drop", "不要"),
        (9, "keep", "可用"),
    ]

    # 第三轮：只剩 1 条
    stats3 = label_session(version_dir, "L1", "s1", input_fn=_reader(["k3"]), print_fn=_silent)
    assert stats3.already_labeled == 3 and stats3.newly_labeled == 1
    assert len(load_gold(version_dir, "L1", "s1")) == 4


def test_label_session_l3_flow(tmp_path: Path) -> None:
    recut = tmp_path / "recut" / "s1"
    _write_json(
        recut / "scoring" / "unmatched_words.json",
        [{"word": "505米的一个中段", "count": 1}, {"word": "上面的工艺", "count": 2}],
    )
    version_dir = tmp_path / "benchmark" / "v1"
    stats = label_session(
        version_dir,
        "L3",
        "s1",
        input_fn=_reader(["y", "505米缎", "y", "n", "n"]),
        print_fn=_silent,
    )
    assert stats.newly_labeled == 2
    rows = load_gold(version_dir, "L3", "s1")
    assert rows[0]["word"] == "505米的一个中段"
    assert rows[0]["decision"] == "收" and rows[0]["correct_word"] == "505米缎"
    assert rows[0]["asr_wrong"] is True
    assert rows[1]["word"] == "上面的工艺"
    assert rows[1]["decision"] == "不收" and rows[1]["asr_wrong"] is False


def test_label_session_l2_flow_and_missing_source(tmp_path: Path) -> None:
    recut = tmp_path / "recut" / "s1"
    _write_json(
        recut / "match" / "copy.json",
        [
            {
                "style_index": 7,
                "title": "简单盘扣",
                "description": "后侧海浪感",
                "basis": [{"claim": "简单盘扣"}, {"claim": "505米缎"}],
                "hashtags": ["香云纱"],
            }
        ],
    )
    version_dir = tmp_path / "benchmark" / "v1"
    stats = label_session(
        version_dir,
        "L2",
        "s1",
        input_fn=_reader(["1", "2", "3", "错字，夸大"]),
        print_fn=_silent,
    )
    assert stats.newly_labeled == 1
    rows = load_gold(version_dir, "L2", "s1")
    assert rows[0]["group_id"] == 7
    assert rows[0]["title_usable"] == "可用"
    assert rows[0]["desc_usable"] == "需改"
    assert rows[0]["selling_usable"] == "不可用"
    assert rows[0]["issues"] == ["错字", "夸大"]

    # 无文案产物 ⇒ 0 项，不报错、不写文件
    empty_dir = tmp_path / "benchmark" / "v2"
    stats_empty = label_session(empty_dir, "L2", "s2", print_fn=_silent)
    assert stats_empty.total_items == 0
    assert stats_empty.source is None
    assert not (empty_dir / "gold" / "s2" / "L2.json").exists()


def test_label_session_eof_treated_as_quit_and_keeps_written_rows(tmp_path: Path) -> None:
    recut = tmp_path / "recut" / "s1"
    _write_json(
        recut / "scoring" / "quality_score.json",
        {"scores": [{"group_id": 1, "final_score": 2.0}, {"group_id": 2, "final_score": 1.0}]},
    )
    version_dir = tmp_path / "benchmark" / "v1"
    answers = iter(["k1"])

    def eof_reader(prompt: str) -> str:
        try:
            return next(answers)
        except StopIteration as exc:
            raise EOFError from exc

    stats = label_session(version_dir, "L1", "s1", input_fn=eof_reader, print_fn=_silent)
    assert stats.newly_labeled == 1
    rows = load_gold(version_dir, "L1", "s1")
    assert [r["group_id"] for r in rows] == [1]
