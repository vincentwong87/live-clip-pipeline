"""候选收集器测试（``src/liveclip/assets/collector.py``，ADR-047 决策 7）。

输入：``<root>/work/<unit_id>/recut/scoring/unmatched_words.json``
输出：``<root>/assets/candidates/<sid>/candidates.json``
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from liveclip.assets.collector import (
    CollectorError,
    candidates_path,
    collect_candidates,
    main,
    scoring_unmatched_path,
)
from liveclip.assets.ledger import (
    LedgerError,
    append_record,
    content_fingerprint,
    ledger_path,
    make_record,
)
from liveclip.core.errors import EXIT_FAILED, EXIT_OK

SID = "s1"


def _setup(root: Path, words: list[Any]) -> Path:
    source = scoring_unmatched_path(root, SID)
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    return source


def test_collect_candidates_normal_aggregation(tmp_path: Path) -> None:
    """正常聚合：2 条 → emitted==2，seq 1/2，字段齐全，落盘 JSON 与返回值一致。"""
    root = tmp_path / "data"
    _setup(root, [{"word": "压皱的处理", "count": 3}, {"word": "很隆重", "count": 1}])

    result = collect_candidates(root, SID)

    assert result.session_id == SID
    assert result.total_input == 2
    assert result.emitted == 2
    assert result.skipped_processed == 0
    assert result.skipped_duplicate == 0
    assert result.candidates_path == candidates_path(root, SID)

    first, second = result.candidates
    assert first["word"] == "压皱的处理"
    assert first["count"] == 3
    assert first["seq"] == 1
    assert second["word"] == "很隆重"
    assert second["seq"] == 2

    for cand in result.candidates:
        word = str(cand["word"])
        fp = content_fingerprint(word)
        assert cand["id"] == f"term:{fp}"
        assert cand["candidate_id"] == f"term:{fp}"
        assert cand["asset_type"] == "term"
        assert cand["fingerprint"] == fp
        assert cand["suggested_action"] == "term"
        assert cand["source"] == "scoring/unmatched_words.json"
        assert cand["status"] == "pending"
        assert str(cand["count"]) in str(cand["evidence"])

    on_disk = json.loads(result.candidates_path.read_text(encoding="utf-8"))
    assert on_disk == [dict(cand) for cand in result.candidates]


def test_collect_candidates_merges_duplicates_within_session(tmp_path: Path) -> None:
    """同词（仅空白/首尾标点差异）两条 → 合并 1 条、count 累加、skipped_duplicate==1。"""
    root = tmp_path / "data"
    _setup(
        root,
        [
            {"word": "压皱的处理", "count": 2},
            {"word": " 「压皱的处理」 ", "count": 3},
        ],
    )

    result = collect_candidates(root, SID)

    assert result.total_input == 2
    assert result.emitted == 1
    assert result.skipped_duplicate == 1
    cand = result.candidates[0]
    assert cand["word"] == "压皱的处理"
    assert cand["count"] == 5


@pytest.mark.parametrize("action", ["confirm", "reject", "edit"])
def test_collect_candidates_skips_ledger_processed(tmp_path: Path, action: str) -> None:
    """台账已有 confirm/reject/edit → 不再产出该词、skipped_processed==1。"""
    root = tmp_path / "data"
    _setup(root, [{"word": "压皱的处理", "count": 3}, {"word": "很隆重", "count": 1}])
    append_record(
        ledger_path(root),
        make_record(asset_type="term", word="压皱的处理", action=action, semantic="s"),
    )

    result = collect_candidates(root, SID)

    assert result.skipped_processed == 1
    assert result.emitted == 1
    assert [c["word"] for c in result.candidates] == ["很隆重"]


def test_collect_candidates_revert_still_recommends(tmp_path: Path) -> None:
    """只有 revert 记录 → 不算已处理 → 仍会产出。"""
    root = tmp_path / "data"
    _setup(root, [{"word": "压皱的处理", "count": 3}])
    append_record(
        ledger_path(root),
        make_record(asset_type="term", word="压皱的处理", action="revert", semantic="s"),
    )

    result = collect_candidates(root, SID)

    assert result.skipped_processed == 0
    assert result.emitted == 1


def test_collect_candidates_idempotent_rerun(tmp_path: Path) -> None:
    """同输入重跑 → 结果一致（不重复堆候选）。"""
    root = tmp_path / "data"
    _setup(root, [{"word": "压皱的处理", "count": 3}, {"word": "很隆重", "count": 1}])

    first = collect_candidates(root, SID)
    first_text = first.candidates_path.read_text(encoding="utf-8")
    second = collect_candidates(root, SID)

    assert second.candidates == first.candidates
    assert second.emitted == first.emitted
    assert second.candidates_path.read_text(encoding="utf-8") == first_text


def test_collect_candidates_preserves_order_skips_empty_and_ignores_non_dict(
    tmp_path: Path,
) -> None:
    """保序；空词跳过且不计入 emitted；非 dict 元素忽略不崩。"""
    root = tmp_path / "data"
    _setup(
        root,
        [
            {"word": "甲", "count": 5},
            {"word": "   ", "count": 9},
            {"word": "乙", "count": 3},
            "not-a-dict",
            {"word": "丙", "count": 1},
        ],
    )

    result = collect_candidates(root, SID)

    assert result.emitted == 3
    assert [c["word"] for c in result.candidates] == ["甲", "乙", "丙"]
    assert [c["seq"] for c in result.candidates] == [1, 2, 3]


def test_collect_candidates_missing_source_raises(tmp_path: Path) -> None:
    with pytest.raises(CollectorError):
        collect_candidates(tmp_path / "data", SID)


@pytest.mark.parametrize(
    "body",
    ["not json", json.dumps({"word": "x"})],
    ids=["invalid-json", "root-not-array"],
)
def test_collect_candidates_bad_source_raises(tmp_path: Path, body: str) -> None:
    root = tmp_path / "data"
    source = scoring_unmatched_path(root, SID)
    source.parent.mkdir(parents=True)
    source.write_text(body, encoding="utf-8")
    with pytest.raises(CollectorError):
        collect_candidates(root, SID)


def test_collect_candidates_corrupted_ledger_raises(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _setup(root, [{"word": "压皱的处理", "count": 3}])
    ledger = ledger_path(root)
    ledger.parent.mkdir(parents=True)
    ledger.write_text("not json\n", encoding="utf-8")
    with pytest.raises(LedgerError):
        collect_candidates(root, SID)


def test_collect_candidates_failure_does_not_write_empty_list(tmp_path: Path) -> None:
    """失败时不生成/不覆盖 candidates.json。"""
    root = tmp_path / "data"
    out = candidates_path(root, SID)

    with pytest.raises(CollectorError):
        collect_candidates(root, SID)
    assert not out.exists()

    out.parent.mkdir(parents=True)
    out.write_text('[{"sentinel": true}]', encoding="utf-8")
    _setup(root, [{"word": "压皱的处理", "count": 3}])
    ledger = ledger_path(root)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("corrupt\n", encoding="utf-8")
    with pytest.raises(LedgerError):
        collect_candidates(root, SID)
    assert out.read_text(encoding="utf-8") == '[{"sentinel": true}]'


def test_collector_cli_ok_and_missing_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "data"
    _setup(root, [{"word": "压皱的处理", "count": 3}])
    code = main(["--root", str(root), "--session", SID])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "候选清单" in captured.out

    code = main(["--root", str(root), "--session", "nosuchsession"])
    captured = capsys.readouterr()
    assert code == EXIT_FAILED
    assert "错误" in captured.err
