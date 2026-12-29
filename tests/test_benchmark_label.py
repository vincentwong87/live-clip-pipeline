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
    assert parse_l1_input("1") == L1Answer(kind="record", keep="keep", tier="推荐")
    assert parse_l1_input("2") == L1Answer(kind="record", keep="keep", tier="可用")
    assert parse_l1_input("3") == L1Answer(kind="record", keep="keep", tier="不要")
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


# ── L4 精剪对错层（ADR-054）─────────────────────────────────────────────────


def _make_l4_fixture(root: Path) -> Path:
    recut = root / "recut" / "s1"
    trimmed = recut / "trimmed"
    trimmed.mkdir(parents=True)
    (trimmed / "group07_精剪.mp4").write_bytes(b"fake")
    (trimmed / "group08_精剪.mp4").write_bytes(b"fake")
    _write_json(
        trimmed / "trim_report.json",
        {
            "rows": [
                {
                    "group": 7,
                    "status": "ok",
                    "duration": 15.1,
                    "selling_points_hit": ["a", "b", "c"],
                    "parts": [[1.0, 4.5], [10.0, 12.0]],
                },
                {
                    "group": 8,
                    "status": "ok",
                    "duration": 34.6,
                    "selling_points_hit": ["d"],
                    "parts": [[20.0, 30.0]],
                },
            ]
        },
    )
    neg = trimmed / "_negative"
    neg.mkdir()
    (neg / "group07_neg_truncated.mp4").write_bytes(b"fake-neg")
    return recut


def test_l4_build_items_and_negative_offset(tmp_path: Path) -> None:
    _make_l4_fixture(tmp_path)
    version_dir = tmp_path / "benchmark" / "v1"
    items, source = build_label_items(version_dir, "L4", "s1")
    assert [it.payload["group_id"] for it in items] == [7, 8, 1007]
    assert items[0].key == "7"
    display0 = dict(items[0].display)
    assert display0["video"] == "trimmed/group07_精剪.mp4"
    assert display0["duration"] == "15.1s"
    assert display0["selling_points_hit"] == "3"
    assert display0["parts"] == "1.0-4.5 | 10.0-12.0"
    assert display0["negative"] == "否"
    neg_display = dict(items[2].display)
    assert neg_display["negative"] == "是"
    assert neg_display["source_group"] == "7"
    assert neg_display["video"] == "trimmed/_negative/group07_neg_truncated.mp4"
    assert source is not None and source.endswith("trim_report.json")


def test_l4_build_items_empty_when_no_trimmed(tmp_path: Path) -> None:
    version_dir = tmp_path / "benchmark" / "v1"
    items, source = build_label_items(version_dir, "L4", "s1")
    assert items == []
    assert source is not None and source.endswith("trim_report.json")


def test_l4_gold_normalize_and_bad_rows(tmp_path: Path) -> None:
    version_dir = tmp_path / "benchmark" / "v1"
    good = {
        "group_id": 7,
        "selling_complete": "完整",
        "no_chitchat": True,
        "no_wrong_style": True,
        "no_overlap": True,
        "verdict": "对",
        "annotator": "me",
        "annotated_at": "t",
    }
    bad: list[Any] = [
        {**good, "group_id": "8"},  # group_id 非 int
        {**good, "group_id": 9, "selling_complete": "齐全"},  # 枚举非法
        {**good, "group_id": 10, "no_chitchat": "y"},  # bool 非 bool
        {**good, "group_id": 11, "verdict": "也许"},  # verdict 非法
        {**good, "group_id": 7, "selling_complete": "缺失", "verdict": "错"},  # 同 key 后写覆盖
    ]
    write_gold(version_dir, "L4", [good, bad[0], *bad[1:]], session_id="s1")
    rows = load_gold(version_dir, "L4", "s1")
    assert len(rows) == 1
    assert rows[0]["group_id"] == 7
    assert rows[0]["selling_complete"] == "缺失"
    assert rows[0]["verdict"] == "错"


def test_label_session_l4_flow(tmp_path: Path) -> None:
    _make_l4_fixture(tmp_path)
    version_dir = tmp_path / "benchmark" / "v1"
    stats = label_session(
        version_dir,
        "L4",
        "s1",
        input_fn=_reader(["1", "y", "y", "y", "1", "s", "3", "n", "y", "n", "2"]),
        print_fn=_silent,
    )
    assert stats.total_items == 3
    assert stats.newly_labeled == 2
    assert stats.skipped == 1
    rows = load_gold(version_dir, "L4", "s1")
    by_gid = {r["group_id"]: r for r in rows}
    assert by_gid[7]["selling_complete"] == "完整"
    assert by_gid[7]["no_chitchat"] is True
    assert by_gid[7]["verdict"] == "对"
    assert by_gid[1007]["selling_complete"] == "缺失"
    assert by_gid[1007]["no_chitchat"] is False
    assert by_gid[1007]["no_overlap"] is False
    assert by_gid[1007]["verdict"] == "错"
    assert 8 not in by_gid


# ── CSV 批量标（导出 → 填 → 导回）───────────────────────────────────────────


def _fill_csv_rows(path: Path, fill: Callable[[dict[str, str]], dict[str, str]]) -> None:
    import csv

    lines = path.read_text(encoding="utf-8-sig").splitlines()
    comment = lines[0]
    reader = list(csv.DictReader(lines[1:]))
    fields = list(reader[0].keys())
    for row in reader:
        row.update(fill(row))
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        fh.write(comment + "\n")
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(reader)


def test_csv_export_import_l3_roundtrip(tmp_path: Path) -> None:
    from liveclip.benchmark.label import export_items_csv, import_gold_csv

    recut = tmp_path / "recut" / "s1"
    _write_json(
        recut / "scoring" / "unmatched_words.json",
        [
            {"word": "真丝", "count": 3},
            {"word": "噪声词", "count": 1},
            {"word": "待定词", "count": 2},
        ],
    )
    version_dir = tmp_path / "benchmark" / "v1"
    csv_path = tmp_path / "l3.csv"

    exported = export_items_csv(version_dir, "L3", "s1", csv_path)
    assert exported == 3
    raw = csv_path.read_text(encoding="utf-8-sig").splitlines()
    assert raw[0].startswith("#") and "decision" in raw[0]
    assert raw[1] == "word,count,decision,correct_word,asr_wrong"

    def fill(row: dict[str, str]) -> dict[str, str]:
        if row["word"] == "真丝":
            return {"decision": "收", "correct_word": "真丝缎", "asr_wrong": "y"}
        if row["word"] == "噪声词":
            return {"decision": "不收", "asr_wrong": "n"}
        return {"decision": "也许"}  # 坏行：枚举非法

    _fill_csv_rows(csv_path, fill)
    result = import_gold_csv(version_dir, "L3", "s1", csv_path)
    assert result.imported == 2
    assert result.skipped_empty == 0
    assert len(result.errors) == 1 and "第 5 行" in result.errors[0]
    rows = {r["word"]: r for r in load_gold(version_dir, "L3", "s1")}
    assert rows["真丝"]["decision"] == "收"
    assert rows["真丝"]["correct_word"] == "真丝缎"
    assert rows["真丝"]["asr_wrong"] is True
    assert rows["噪声词"]["decision"] == "不收"
    assert rows["噪声词"]["asr_wrong"] is False
    assert all(r["annotator"] == "csv" and r["annotated_at"] for r in rows.values())

    # 再导出：已标 2 条跳过，只剩未标的「待定词」；blank 标注行导入时跳过
    csv2 = tmp_path / "l3-2.csv"
    assert export_items_csv(version_dir, "L3", "s1", csv2) == 1
    result2 = import_gold_csv(version_dir, "L3", "s1", csv2)
    assert result2.imported == 0 and result2.skipped_empty == 1 and result2.errors == ()


def test_csv_import_l4_and_bad_values(tmp_path: Path) -> None:
    from liveclip.benchmark.label import export_items_csv, import_gold_csv

    _make_l4_fixture(tmp_path)
    version_dir = tmp_path / "benchmark" / "v1"
    csv_path = tmp_path / "l4.csv"
    assert export_items_csv(version_dir, "L4", "s1", csv_path) == 3

    def fill(row: dict[str, str]) -> dict[str, str]:
        if row["group_id"] == "7":
            return {
                "selling_complete": "完整",
                "no_chitchat": "y",
                "no_wrong_style": "y",
                "no_overlap": "y",
                "verdict": "对",
            }
        if row["group_id"] == "1007":
            return {
                "selling_complete": "缺失",
                "no_chitchat": "n",
                "no_wrong_style": "y",
                "no_overlap": "y",
                "verdict": "错",
            }
        return {
            "selling_complete": "完整",
            "no_chitchat": "maybe",
            "no_wrong_style": "y",
            "no_overlap": "y",
            "verdict": "对",
        }

    _fill_csv_rows(csv_path, fill)
    result = import_gold_csv(version_dir, "L4", "s1", csv_path)
    assert result.imported == 2
    assert len(result.errors) == 1 and "no_chitchat" in result.errors[0]
    rows = {r["group_id"]: r for r in load_gold(version_dir, "L4", "s1")}
    assert rows[7]["verdict"] == "对"
    assert rows[1007]["selling_complete"] == "缺失"
    assert rows[1007]["no_chitchat"] is False


def test_csv_export_import_l1_roundtrip_and_bad_values(tmp_path: Path) -> None:
    from liveclip.benchmark.label import export_items_csv, import_gold_csv

    recut = tmp_path / "recut" / "s1"
    _write_json(
        recut / "scoring" / "quality_score.json",
        {
            "scores": [
                {
                    "group_id": 7,
                    "final_score": 88.5,
                    "verdict": "可用",
                    "duration": 30.0,
                    "group_range": "10-40",
                    "strong_hits": ["真丝"],
                },
                {"group_id": 8, "final_score": 60.0, "verdict": "可用"},
                {"group_id": 9, "final_score": 50.0, "verdict": "可用"},
                {"group_id": 10, "final_score": 40.0, "verdict": "可用"},
                {"group_id": 11, "final_score": 30.0, "verdict": "可用"},
            ]
        },
    )
    version_dir = tmp_path / "benchmark" / "v1"
    csv_path = tmp_path / "l1.csv"

    assert export_items_csv(version_dir, "L1", "s1", csv_path) == 5
    raw = csv_path.read_text(encoding="utf-8-sig").splitlines()
    assert raw[0].startswith("#") and "keep" in raw[0]
    assert raw[1].endswith("keep,tier")

    def fill(row: dict[str, str]) -> dict[str, str]:
        gid = row["group_id"]
        if gid == "7":
            return {"keep": "保留", "tier": "推荐"}
        if gid == "8":
            return {"keep": "DROP", "tier": ""}
        if gid == "9":
            return {"keep": "k", "tier": ""}
        if gid == "10":
            return {"keep": "maybe", "tier": ""}
        return {"keep": "d", "tier": "乱写"}

    _fill_csv_rows(csv_path, fill)
    result = import_gold_csv(version_dir, "L1", "s1", csv_path)
    assert result.imported == 3
    assert result.skipped_empty == 0
    assert len(result.errors) == 2
    assert any("keep 非法" in e for e in result.errors)
    assert any("tier 非法" in e for e in result.errors)
    rows = {r["group_id"]: r for r in load_gold(version_dir, "L1", "s1")}
    assert rows[7]["keep"] == "keep" and rows[7]["tier"] == "推荐"
    assert rows[8]["keep"] == "drop" and rows[8]["tier"] == "不要"
    assert rows[9]["keep"] == "keep" and rows[9]["tier"] == "可用"
    assert 10 not in rows and 11 not in rows
    assert all(r["annotator"] == "csv" and r["annotated_at"] for r in rows.values())


def test_csv_export_import_l2_roundtrip_and_bad_values(tmp_path: Path) -> None:
    from liveclip.benchmark.label import export_items_csv, import_gold_csv

    recut = tmp_path / "recut" / "s1"
    _write_json(
        recut / "match" / "copy.json",
        [
            {
                "style_index": 1,
                "title": "香云纱真丝上衣",
                "description": "描述一",
                "selling_points": ["真丝", "手工"],
                "hashtags": ["#香云纱", "#真丝"],
            },
            {
                "group_id": 2,
                "title": "款二",
                "description": "描述二",
                "basis": [{"claim": "卖点A"}],
                "hashtags": [],
            },
            {"group_id": 3, "title": "款三"},
            {"group_id": 4, "title": "款四"},
        ],
    )
    version_dir = tmp_path / "benchmark" / "v1"
    csv_path = tmp_path / "l2.csv"

    assert export_items_csv(version_dir, "L2", "s1", csv_path) == 4
    raw = csv_path.read_text(encoding="utf-8-sig").splitlines()
    assert raw[1] == (
        "group_id,title,description,selling,hashtags,title_usable,desc_usable,selling_usable,issues"
    )

    def fill(row: dict[str, str]) -> dict[str, str]:
        gid = row["group_id"]
        if gid == "1":
            return {
                "title_usable": "可用",
                "desc_usable": "需改",
                "selling_usable": "不可用",
                "issues": "夸大，与画面不符",
            }
        if gid == "2":
            return {
                "title_usable": "1",
                "desc_usable": "2",
                "selling_usable": "3",
                "issues": "错字、逻辑性",
            }
        if gid == "3":
            return {
                "title_usable": "可用",
                "desc_usable": "乱写",
                "selling_usable": "可用",
                "issues": "",
            }
        return {
            "title_usable": "可用",
            "desc_usable": "可用",
            "selling_usable": "可用",
            "issues": "",
        }

    _fill_csv_rows(csv_path, fill)
    result = import_gold_csv(version_dir, "L2", "s1", csv_path)
    assert result.imported == 3
    assert result.skipped_empty == 0
    assert len(result.errors) == 1 and "desc_usable 非法" in result.errors[0]
    rows = {r["group_id"]: r for r in load_gold(version_dir, "L2", "s1")}
    assert rows[1]["title_usable"] == "可用"
    assert rows[1]["desc_usable"] == "需改"
    assert rows[1]["selling_usable"] == "不可用"
    assert rows[1]["issues"] == ["夸大", "与画面不符"]
    assert rows[2]["title_usable"] == "可用"
    assert rows[2]["desc_usable"] == "需改"
    assert rows[2]["selling_usable"] == "不可用"
    assert rows[2]["issues"] == ["错字", "逻辑性"]
    assert rows[4]["issues"] == []
    assert 3 not in rows
    assert all(r["annotator"] == "csv" and r["annotated_at"] for r in rows.values())
