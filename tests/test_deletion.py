"""平台侧删除回填（**D-3**）测试。

对应 spec §2.7 D-3、§3.5「平台侧删除必须回填账本」、§3.6 部分成功。

**D-3 的全部意义**：删除回填后，「**发过但已删**」≠「发过」——
R5 不该硬剔除它，上传幂等也不该拦它。
"""

from __future__ import annotations

import json
from pathlib import Path

from liveclip.ledger import (
    DeletionRecord,
    append_jsonl,
    deletion_records,
    read_jsonl,
)
from liveclip.preselect import EditedLedger, load_ledger


def _write_edited(path: Path, payload: dict[str, dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_deletion_record_roundtrip() -> None:
    row = DeletionRecord(
        style_code="101-25C23",
        clip_sha256="a" * 64,
        account="acct",
        deleted_at="2026-12-09T00:00:00+00:00",
        reason="字幕烧错词",
        platform_video_id="v123",
    )
    payload = row.to_dict()
    assert payload["style_code"] == "101-25C23"
    assert payload["clip_sha256"] == "a" * 64
    assert payload["account"] == "acct"
    assert payload["deleted_at"] == "2026-12-09T00:00:00+00:00"
    assert payload["reason"] == "字幕烧错词"
    assert payload["platform_video_id"] == "v123"

    restored = DeletionRecord.from_dict(payload)
    assert restored == row


def test_append_jsonl_is_append_only(tmp_path: Path) -> None:
    """append-only —— 追加**不覆盖**已有行。"""
    path = tmp_path / "deleted.jsonl"
    append_jsonl(path, {"clip_sha256": "a" * 64, "account": "acct"})
    append_jsonl(path, {"clip_sha256": "b" * 64, "account": "acct"})

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["clip_sha256"] == "a" * 64


def test_same_deletion_can_be_recorded_twice(tmp_path: Path) -> None:
    """**不校验幂等** —— 删了又发又删是合法历史，每次都记。"""
    path = tmp_path / "deleted.jsonl"
    for _ in range(2):
        append_jsonl(
            path,
            {
                "style_code": "A001",
                "clip_sha256": "c" * 64,
                "account": "acct",
                "deleted_at": "2026-12-09T00:00:00+00:00",
                "reason": "重复",
            },
        )
    records = deletion_records(path)
    assert len(records) == 2


def test_deleted_clip_is_not_counted_as_edited(tmp_path: Path) -> None:
    """⚠️ **D-3 的 R5 联动**：「发过但已删」不再算「已剪过」。

    按款号判（ADR-013 决策 6 Step 2）—— 台账记了 ``sku``，删除账记了同款号。
    """
    edited = tmp_path / "edited.json"
    _write_edited(
        edited,
        {
            "20261207@0.000": {
                "edited_count": 1,
                "sku": "769-25069",
                "clip_sha256": "d" * 64,
            }
        },
    )
    deleted = tmp_path / "deleted.jsonl"
    append_jsonl(
        deleted,
        {"style_code": "769-25069", "clip_sha256": "d" * 64, "account": "acct"},
    )

    ledger = load_ledger(edited, deleted)
    assert isinstance(ledger, EditedLedger)
    assert ledger.edited_count_for_sku("769-25069") == 0
    assert ledger.edited_count("20261207@0.000") == 0


def test_not_deleted_still_counts_as_edited(tmp_path: Path) -> None:
    """没删过的照旧算「已剪过」 —— 联动不能过度放宽。"""
    edited = tmp_path / "edited.json"
    _write_edited(
        edited,
        {
            "20261207@0.000": {
                "edited_count": 1,
                "sku": "769-25069",
                "clip_sha256": "d" * 64,
            }
        },
    )
    deleted = tmp_path / "deleted.jsonl"
    append_jsonl(
        deleted,
        {"style_code": "OTHER-SKU", "clip_sha256": "e" * 64, "account": "acct"},
    )

    ledger = load_ledger(edited, deleted)
    assert ledger.edited_count_for_sku("769-25069") == 1


def test_missing_deleted_ledger_is_not_an_error(tmp_path: Path) -> None:
    """删除账不存在（还没删过任何条）→ 不报错。"""
    edited = tmp_path / "edited.json"
    _write_edited(edited, {"k": {"edited_count": 1, "sku": "S1"}})

    ledger = load_ledger(edited, tmp_path / "nope.jsonl")
    assert ledger.edited_count_for_sku("S1") == 1


def test_read_jsonl_ignores_bad_lines(tmp_path: Path) -> None:
    """坏行跳过 —— 账本是 append-only，有人手改过不该整个不可读。"""
    path = tmp_path / "deleted.jsonl"
    path.write_text(
        '{"clip_sha256": "a"}\n{坏行\n{"clip_sha256": "b"}\n',
        encoding="utf-8",
    )
    rows = read_jsonl(path)
    assert len(rows) == 2
