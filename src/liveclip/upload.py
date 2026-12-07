"""上传环节的幂等账本与逐条记录（spec §3.5 / §3.6）。

这一层只管「状态与判定」，不含浏览器自动化实现。上传实现可替换
（spec §4.1「上传实现可替换」），所以账本必须独立于任何 Playwright 细节。

三个不可让步的性质：

1. **幂等键 = 成片文件 hash + 账号**。已上传过 → 拒绝再次上传。
   上传是写操作，重试 = 可能重复发布（spec §3.4）。
2. **逐条记录**：哪条、什么时间、结果、平台返回的视频 ID。
   只记批次成败是不够的（spec §3.6：部分成功是最危险的状态）。
3. **失败即停剩余条目**：由人决定是否续传，不自动跳过失败条继续发。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any
from enum import StrEnum
from pathlib import Path

__all__ = [
    "UploadBlocked",
    "UploadLedger",
    "UploadRecord",
    "UploadStatus",
]


class UploadStatus(StrEnum):
    """单条上传的结果状态。"""

    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class UploadBlocked(RuntimeError):
    """请求的上传违反幂等或红线约束，调用方必须停下。"""


@dataclass(frozen=True, slots=True)
class UploadRecord:
    """一条上传记录。

    :param style_code: 款号
    :param clip_sha256: 成片 hash —— 幂等键的一半
    :param account: 账号 —— 幂等键的另一半
    :param status: 结果状态
    :param platform_video_id: 平台返回的视频 ID，成功时应有值
    :param message: 描述
    :param updated_at: 时间戳（ISO 8601）
    """

    style_code: str
    clip_sha256: str
    account: str
    status: UploadStatus
    platform_video_id: str = ""
    message: str = ""
    updated_at: str = ""

    @property
    def key(self) -> tuple[str, str]:
        """幂等键：(款号, hash+账号)。"""
        return (self.style_code, f"{self.clip_sha256}:{self.account}")

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "clip_sha256": self.clip_sha256,
            "account": self.account,
            "status": self.status.value,
            "platform_video_id": self.platform_video_id,
            "message": self.message,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> UploadRecord:
        return cls(
            style_code=str(payload["style_code"]),
            clip_sha256=str(payload["clip_sha256"]),
            account=str(payload["account"]),
            status=UploadStatus(str(payload["status"])),
            platform_video_id=str(payload.get("platform_video_id", "")),
            message=str(payload.get("message", "")),
            updated_at=str(payload.get("updated_at", "")),
        )


@dataclass(frozen=True, slots=True)
class UploadLedger:
    """上传账本。

    :param records: 全部记录
    """

    records: tuple[UploadRecord, ...] = field(default_factory=tuple)

    def find(self, style_code: str, clip_sha256: str, account: str) -> UploadRecord | None:
        key = (style_code, f"{clip_sha256}:{account}")
        for r in self.records:
            if r.key == key:
                return r
        return None

    def already_uploaded(self, style_code: str, clip_sha256: str, account: str) -> bool:
        """是否已成功上传过（幂等检查）。"""
        record = self.find(style_code, clip_sha256, account)
        return record is not None and record.status is UploadStatus.SUCCEEDED

    def assert_not_uploaded(self, style_code: str, clip_sha256: str, account: str) -> None:
        """幂等闸门：已上传过则抛 :class:`UploadBlocked`。

        这是**零自动重试**策略的落地：上传器在动手前必须先过这一关，
        任何重试路径都不允许绕过。
        """
        if self.already_uploaded(style_code, clip_sha256, account):
            raise UploadBlocked(
                f"款 {style_code} (hash {clip_sha256[:12]}…, 账号 {account}) 已上传过，拒绝重复上传"
            )

    def succeeded(self) -> tuple[UploadRecord, ...]:
        return tuple(r for r in self.records if r.status is UploadStatus.SUCCEEDED)

    def failed(self) -> tuple[UploadRecord, ...]:
        return tuple(r for r in self.records if r.status is UploadStatus.FAILED)

    def pending(self) -> tuple[UploadRecord, ...]:
        return tuple(r for r in self.records if r.status is UploadStatus.PENDING)

    def with_record(self, record: UploadRecord) -> UploadLedger:
        """返回追加了一条记录的新账本（同键则替换）。"""
        kept = [r for r in self.records if r.key != record.key]
        kept.append(record)
        return UploadLedger(records=tuple(kept))

    def to_dict(self) -> dict[str, object]:
        return {"records": [r.to_dict() for r in self.records]}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> UploadLedger:
        rows: list[Any] = list(payload.get("records", []) or [])
        return cls(records=tuple(UploadRecord.from_dict(r) for r in rows))

    @classmethod
    def load(cls, path: Path) -> UploadLedger:
        """从 JSON 读取账本；文件不存在返回空账本。"""
        if not path.exists():
            return cls()
        payload = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(payload)

    def save(self, path: Path) -> Path:
        """写回 JSON。

        注意：**每次写操作后都要立刻落盘**，不能攒到最后。
        因为「部分成功」时进程可能随时中断，账本落后于实际状态 = 无法回答
        「哪几条已经发出去了」（spec §3.6）。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path


def plan_upload_batch(
    ledger: UploadLedger,
    items: Sequence[tuple[str, str]],
    account: str,
) -> tuple[list[tuple[str, str]], list[UploadRecord]]:
    """规划本批要上传的条目。

    :param ledger: 当前账本
    :param items: ``(款号, 成片 hash)`` 列表
    :param account: 目标账号
    :return: ``(可上传列表, 被阻断的记录列表)``

    被阻断的条目**不是**跳过继续发，而是整个批次应当停下等人工决策。
    """
    uploadable: list[tuple[str, str]] = []
    blocked: list[UploadRecord] = []
    seen: set[str] = set()

    for style_code, clip_sha256 in items:
        if style_code in seen:
            blocked.append(
                UploadRecord(
                    style_code=style_code,
                    clip_sha256=clip_sha256,
                    account=account,
                    status=UploadStatus.FAILED,
                    message="同一批次内款号重复",
                )
            )
            continue
        seen.add(style_code)

        existing = ledger.find(style_code, clip_sha256, account)
        if existing is not None and existing.status is UploadStatus.SUCCEEDED:
            blocked.append(existing)
            continue
        uploadable.append((style_code, clip_sha256))

    return uploadable, blocked


def build_records(
    results: Iterable[tuple[str, str, bool, str, str]],
    account: str,
) -> tuple[UploadRecord, ...]:
    """把上传器的逐条结果转成记录。

    :param results: ``(款号, hash, 是否成功, 平台视频 ID, 描述)`` 五元组
    """
    records: list[UploadRecord] = []
    for style_code, clip_sha256, ok, video_id, message in results:
        records.append(
            UploadRecord(
                style_code=style_code,
                clip_sha256=clip_sha256,
                account=account,
                status=UploadStatus.SUCCEEDED if ok else UploadStatus.FAILED,
                platform_video_id=video_id,
                message=message,
            )
        )
    return tuple(records)
