"""资产台账测试（``src/liveclip/assets/ledger.py``，ADR-046）。

纯 stdlib，全部用 ``tmp_path``，不碰真实 ``data/``。

覆盖：
- 词面归一化 / 指纹 / candidate_id
- make_record / LedgerRecord（默认、显式字段、非法枚举、往返、缺字段）
- append_record / read_records（append-only、自动建目录、损坏行报行号）
- is_processed（confirm/reject/edit 算已处理、revert 不算、指纹两种写法、跨类型不串）
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from liveclip.assets.ledger import (
    ASSET_TYPES,
    LedgerError,
    LedgerRecord,
    append_record,
    candidate_id_for,
    content_fingerprint,
    is_processed,
    ledger_path,
    make_record,
    normalize_word,
    read_records,
)

# ── 3.1 词面归一化 / 指纹 / candidate_id ─────────────────────────────────


def test_normalize_word_nfc_whitespace_and_edge_punctuation() -> None:
    """NFC 归一；去全部空白（含全角空格/换行/制表符）；去首尾标点；中间标点保留。"""
    assert normalize_word("e\u0301") == normalize_word("é")
    assert normalize_word(" 四 经\t绞\u3000罗\n") == "四经绞罗"
    assert normalize_word("「压皱的处理」") == "压皱的处理"
    assert normalize_word("四经，绞罗") == "四经，绞罗"


def test_content_fingerprint_stable_and_normalized() -> None:
    """稳定 8 位十六进制；空白/首尾标点差异同指纹；归一后为空抛 LedgerError。"""
    fp = content_fingerprint("压皱的处理")
    assert re.fullmatch(r"[0-9a-f]{8}", fp)
    assert fp == content_fingerprint("压皱的处理")
    assert content_fingerprint(" 「压皱 的处理」 ") == fp

    with pytest.raises(LedgerError):
        content_fingerprint("  。")


def test_candidate_id_for_term_and_invalid_asset_type() -> None:
    expected = "term:" + content_fingerprint("压皱的处理")
    assert candidate_id_for("term", "压皱的处理") == expected
    with pytest.raises(LedgerError):
        candidate_id_for("bogus", "压皱的处理")


# ── 3.2 make_record / LedgerRecord ────────────────────────────────────────


def test_make_record_defaults() -> None:
    """补全 ts（非空 ISO）、fingerprint=term:<8位>、默认 confirmed_by/evidence/changed_file。"""
    record = make_record(asset_type="term", word="x", action="confirm", semantic="s")
    assert record.ts
    datetime.fromisoformat(record.ts)
    assert record.fingerprint == "term:" + content_fingerprint("x")
    assert re.fullmatch(r"term:[0-9a-f]{8}", record.fingerprint)
    assert record.confirmed_by == "cli"
    assert record.evidence == ""
    assert record.changed_file == ""


def test_make_record_explicit_fingerprint_and_ts_preserved() -> None:
    record = make_record(
        asset_type="term",
        word="x",
        action="confirm",
        semantic="s",
        fingerprint="term:12345678",
        ts="2026-01-01T00:00:00+08:00",
    )
    assert record.fingerprint == "term:12345678"
    assert record.ts == "2026-01-01T00:00:00+08:00"


def test_make_record_invalid_enums_raise() -> None:
    with pytest.raises(LedgerError):
        make_record(asset_type="bogus", word="x", action="confirm", semantic="s")
    with pytest.raises(LedgerError):
        make_record(asset_type="term", word="x", action="bogus", semantic="s")


def test_record_to_dict_from_dict_roundtrip() -> None:
    record = make_record(
        asset_type="term",
        word="压皱的处理",
        action="confirm",
        semantic="新增术语",
        evidence="scoring 未命中词",
        changed_file="docs/standards/005-fabric-glossary.md",
    )
    assert LedgerRecord.from_dict(record.to_dict()) == record


def test_from_dict_non_dict_raises() -> None:
    with pytest.raises(LedgerError):
        LedgerRecord.from_dict(["not", "a", "dict"])


def test_from_dict_missing_required_field_mentions_name() -> None:
    payload = make_record(asset_type="term", word="x", action="confirm", semantic="s").to_dict()
    for field_name in (
        "ts",
        "asset_type",
        "fingerprint",
        "action",
        "word",
        "semantic",
        "evidence",
        "confirmed_by",
        "changed_file",
    ):
        broken = dict(payload)
        broken.pop(field_name)
        with pytest.raises(LedgerError) as exc_info:
            LedgerRecord.from_dict(broken)
        assert field_name in str(exc_info.value)


# ── 3.3 append_record / read_records ──────────────────────────────────────


def test_read_records_missing_file_returns_empty(tmp_path: Path) -> None:
    assert read_records(tmp_path / "assets" / "ledger.jsonl") == []


def test_append_record_creates_parent_dirs(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "nested" / "ledger.jsonl"
    append_record(path, make_record(asset_type="term", word="x", action="confirm", semantic="s"))
    assert path.exists()
    assert len(read_records(path)) == 1


def test_append_record_is_append_only(tmp_path: Path) -> None:
    """append 3 条后再 append 第 4 条 → 前 3 行字节完全不变。"""
    path = tmp_path / "ledger.jsonl"
    for i in range(3):
        append_record(
            path,
            make_record(asset_type="term", word=f"词{i}", action="confirm", semantic=f"s{i}"),
        )
    before_lines = path.read_text(encoding="utf-8").splitlines()
    assert len(before_lines) == 3
    append_record(
        path,
        make_record(asset_type="term", word="词3", action="confirm", semantic="s3"),
    )
    text = path.read_text(encoding="utf-8")
    after_lines = text.splitlines()
    assert len(after_lines) == 4
    assert before_lines == after_lines[:3]
    assert len(read_records(path)) == 4
    # 每行都是独立合法 JSON
    for line in after_lines:
        assert isinstance(json.loads(line), dict)


def test_append_record_rejects_invalid_enum_record(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    valid = make_record(asset_type="term", word="x", action="confirm", semantic="s")
    with pytest.raises(LedgerError):
        append_record(path, replace(valid, asset_type="bogus"))
    with pytest.raises(LedgerError):
        append_record(path, replace(valid, action="bogus"))
    assert not path.exists()


def test_read_records_skips_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    record = make_record(asset_type="term", word="x", action="confirm", semantic="s")
    line = json.dumps(record.to_dict(), ensure_ascii=False)
    path.write_text(f"\n{line}\n   \n{line}\n", encoding="utf-8")
    assert len(read_records(path)) == 2


def test_read_records_invalid_json_reports_line_number(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    record = make_record(asset_type="term", word="x", action="confirm", semantic="s")
    first = json.dumps(record.to_dict(), ensure_ascii=False)
    path.write_text(f"{first}\nnot json\n", encoding="utf-8")
    with pytest.raises(LedgerError) as exc_info:
        read_records(path)
    assert "第 2 行" in str(exc_info.value)


def test_read_records_missing_field_reports_line_number(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    record = make_record(asset_type="term", word="x", action="confirm", semantic="s")
    broken = record.to_dict()
    broken.pop("word")
    path.write_text(json.dumps(broken, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(LedgerError) as exc_info:
        read_records(path)
    assert "第 1 行" in str(exc_info.value)


def test_ledger_path_layout(tmp_path: Path) -> None:
    assert ledger_path(tmp_path) == tmp_path / "assets" / "ledger.jsonl"


# ── 3.4 is_processed ──────────────────────────────────────────────────────


@pytest.mark.parametrize("action", ["confirm", "reject", "edit"])
def test_is_processed_true_for_processed_actions(action: str) -> None:
    fp = content_fingerprint("压皱的处理")
    records = [
        make_record(asset_type="term", word="压皱的处理", action=action, semantic="s"),
    ]
    assert is_processed(records, "term", fp) is True


def test_is_processed_false_for_revert_only_or_empty() -> None:
    fp = content_fingerprint("压皱的处理")
    revert_only = [
        make_record(asset_type="term", word="压皱的处理", action="revert", semantic="s"),
    ]
    assert is_processed(revert_only, "term", fp) is False
    assert is_processed([], "term", fp) is False


def test_is_processed_accepts_short_or_full_fingerprint() -> None:
    fp = content_fingerprint("压皱的处理")
    records = [make_record(asset_type="term", word="压皱的处理", action="confirm", semantic="s")]
    assert is_processed(records, "term", fp) is True
    assert is_processed(records, "term", f"term:{fp}") is True


def test_is_processed_does_not_cross_asset_types() -> None:
    fp = content_fingerprint("压皱的处理")
    records = [make_record(asset_type="term", word="压皱的处理", action="confirm", semantic="s")]
    assert "asr_mapping" in ASSET_TYPES
    assert is_processed(records, "asr_mapping", fp) is False
    assert is_processed(records, "selling_class", f"term:{fp}") is False


def test_is_processed_invalid_asset_type_raises() -> None:
    with pytest.raises(LedgerError):
        is_processed([], "bogus", "deadbeef")
