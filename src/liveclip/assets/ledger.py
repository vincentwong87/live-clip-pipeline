"""资产台账 —— JSONL append-only 审计层（ADR-046，全局跨场）。

**台账 ≠ 资产本体**：只记「资产怎么变的」（谁确认、依据是什么、改了哪个本体文件），
**不复制词库内容**（ADR-046 决策 1：避免与 STD-005 双轨漂移）。

落盘：``<root>/assets/ledger.jsonl``（默认 ``data/assets/ledger.jsonl``），每行一条
JSON，**append-only、绝不重写/覆盖历史行**。

纯 stdlib（json / pathlib / datetime / hashlib），不 import 任何业务模块。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

__all__ = [
    "ACTIONS",
    "ASSET_TYPES",
    "PROCESSED_ACTIONS",
    "LedgerError",
    "LedgerRecord",
    "append_record",
    "candidate_id_for",
    "content_fingerprint",
    "is_processed",
    "ledger_path",
    "make_record",
    "normalize_word",
    "now_iso",
    "read_records",
]

#: ``asset_type`` 枚举（ADR-047 决策 4 定死；只覆盖「可迭代 + 仅收集」资产）。
ASSET_TYPES: tuple[str, ...] = (
    "term",
    "asr_mapping",
    "selling_class",
    "category_field",
    "expression",
)

#: 台账 ``action`` 枚举（ADR-046 决策 3 + ADR-047 决策 3）。
ACTIONS: tuple[str, ...] = ("confirm", "reject", "edit", "revert")

#: 视为「已处理」的动作（collector 指纹去重时跳过）。
#: ``edit`` 也是「生效（经修改）」⇒ 同样算已处理；``revert`` 不单独计入——
#: 常规 revert 前必有 confirm/edit，历史 confirm/edit 仍使其判「已处理」、不重新推荐。
PROCESSED_ACTIONS: tuple[str, ...] = ("confirm", "reject", "edit")

#: 归一化时剥离的首尾标点/空白（词面指纹用）
_EDGE_PUNCT = " \t\r\n，。！？、；：,.!?;:·\"'“”‘’()（）[]【】《》<>「」『』—–-…~～`*"


class LedgerError(RuntimeError):
    """台账读写 / 校验失败。"""


@dataclass(frozen=True, slots=True)
class LedgerRecord:
    """一条资产变更记录（ADR-046 schema，字段名定死）。"""

    ts: str
    asset_type: str
    fingerprint: str  # 完整键 "<asset_type>:<内容指纹>"（与候选 candidate_id 一致）
    action: str
    word: str
    semantic: str
    evidence: str
    confirmed_by: str
    changed_file: str

    def to_dict(self) -> dict[str, str]:
        return {
            "ts": self.ts,
            "asset_type": self.asset_type,
            "fingerprint": self.fingerprint,
            "action": self.action,
            "word": self.word,
            "semantic": self.semantic,
            "evidence": self.evidence,
            "confirmed_by": self.confirmed_by,
            "changed_file": self.changed_file,
        }

    @classmethod
    def from_dict(cls, data: Any) -> LedgerRecord:
        if not isinstance(data, dict):
            raise LedgerError("台账记录必须是 JSON 对象")
        required = (
            "ts",
            "asset_type",
            "fingerprint",
            "action",
            "word",
            "semantic",
            "evidence",
            "confirmed_by",
            "changed_file",
        )
        missing = [key for key in required if key not in data]
        if missing:
            raise LedgerError(f"台账记录缺字段：{', '.join(missing)}")
        return cls(
            ts=str(data["ts"]),
            asset_type=str(data["asset_type"]),
            fingerprint=str(data["fingerprint"]),
            action=str(data["action"]),
            word=str(data["word"]),
            semantic=str(data["semantic"]),
            evidence=str(data["evidence"]),
            confirmed_by=str(data["confirmed_by"]),
            changed_file=str(data["changed_file"]),
        )


def normalize_word(word: str) -> str:
    """词面归一化：NFC + 去全部空白 + 去首尾标点（指纹/比对用）。"""
    text = unicodedata.normalize("NFC", str(word))
    text = re.sub(r"\s+", "", text)
    return text.strip(_EDGE_PUNCT)


def content_fingerprint(word: str) -> str:
    """内容指纹 = 归一化词面的 sha1 前 8 位（稳定哈希）。"""
    normalized = normalize_word(word)
    if not normalized:
        raise LedgerError("词面为空，无法计算指纹")
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:8]


def candidate_id_for(asset_type: str, word: str) -> str:
    """机器键 candidate_id = ``<asset_type>:<内容指纹>``。"""
    if asset_type not in ASSET_TYPES:
        raise LedgerError(f"非法 asset_type：{asset_type!r}（允许：{' / '.join(ASSET_TYPES)}）")
    return f"{asset_type}:{content_fingerprint(word)}"


def now_iso() -> str:
    """当前本地时间 ISO8601（带时区偏移，秒精度）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def ledger_path(root: Path) -> Path:
    """台账落点：``<root>/assets/ledger.jsonl``（全局跨场，不在 sessions 内聚）。"""
    return root / "assets" / "ledger.jsonl"


def make_record(
    *,
    asset_type: str,
    word: str,
    action: str,
    semantic: str,
    evidence: str = "",
    confirmed_by: str = "cli",
    changed_file: str = "",
    fingerprint: str | None = None,
    ts: str | None = None,
) -> LedgerRecord:
    """造一条台账记录（校验 asset_type / action 枚举 + 自动补指纹/时间）。"""
    if asset_type not in ASSET_TYPES:
        raise LedgerError(f"非法 asset_type：{asset_type!r}（允许：{' / '.join(ASSET_TYPES)}）")
    if action not in ACTIONS:
        raise LedgerError(f"非法 action：{action!r}（允许：{' / '.join(ACTIONS)}）")
    full_fp = fingerprint or f"{asset_type}:{content_fingerprint(word)}"
    return LedgerRecord(
        ts=ts or now_iso(),
        asset_type=asset_type,
        fingerprint=full_fp,
        action=action,
        word=word,
        semantic=semantic,
        evidence=evidence,
        confirmed_by=confirmed_by,
        changed_file=changed_file,
    )


def append_record(path: Path, record: LedgerRecord) -> None:
    """追加一条记录（append-only：单行 JSON + 换行，一次 write 落盘，不读全量不改写）。"""
    if record.asset_type not in ASSET_TYPES:
        raise LedgerError(f"非法 asset_type：{record.asset_type!r}")
    if record.action not in ACTIONS:
        raise LedgerError(f"非法 action：{record.action!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(record.to_dict(), ensure_ascii=False) + "\n").encode("utf-8")
    # O_APPEND + 单次 os.write：单行一次写入（单机单进程，不搞锁）
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        written = 0
        while written < len(line):
            written += os.write(fd, line[written:])
    finally:
        os.close(fd)


def read_records(path: Path) -> list[LedgerRecord]:
    """读全部台账记录（文件不存在 ⇒ 空 list；损坏行 ⇒ 报错，不静默丢历史）。"""
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LedgerError(f"读台账失败 {path}：{exc}") from exc
    records: list[LedgerRecord] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise LedgerError(f"台账第 {lineno} 行不是合法 JSON：{exc}") from exc
        try:
            records.append(LedgerRecord.from_dict(payload))
        except LedgerError as exc:
            raise LedgerError(f"台账第 {lineno} 行非法：{exc}") from exc
    return records


def is_processed(records: list[LedgerRecord], asset_type: str, fingerprint: str) -> bool:
    """指纹去重：该 ``(asset_type, 指纹)`` 是否已有 confirm / reject / edit 记录。

    历史语义：遍历全部记录、命中任一 ``PROCESSED_ACTIONS`` 即判已处理。
    ``revert`` 不单独计入——常规 revert 前必有 confirm/edit，回退后仍判「已处理」
    （不让被否掉的候选反复重新推荐）。

    :param fingerprint: 内容指纹（8 位）或完整 ``<asset_type>:<指纹>`` 均可
    """
    if asset_type not in ASSET_TYPES:
        raise LedgerError(f"非法 asset_type：{asset_type!r}")
    full = fingerprint if ":" in fingerprint else f"{asset_type}:{fingerprint}"
    for record in records:
        if record.asset_type != asset_type or record.action not in PROCESSED_ACTIONS:
            continue
        if record.fingerprint in (full, fingerprint):
            return True
    return False
