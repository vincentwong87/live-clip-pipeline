"""上传环节的幂等账本与逐条记录（spec §3.5 / §3.6）。

这一层只管「状态与判定」，不含浏览器自动化实现。上传实现可替换
（spec §4.1「上传实现可替换」），所以账本必须独立于任何 Playwright 细节。

三个不可让步的性质：

1. **幂等键 = 成片文件 hash + 账号**。已上传过 → **强提醒 + 用户选择**
   （**D-2**，2026-12-09 改）：不再抛异常硬拒绝，而是返回可判定的结果 +
   提醒文案，由调用方决定。**默认行为仍是不上传** —— 只是从「抛异常」
   变成「停下等人决策」。
2. **逐条记录**：哪条、什么时间、结果、平台返回的视频 ID。
   只记批次成败是不够的（spec §3.6：部分成功是最危险的状态）。
3. **失败即停剩余条目**：由人决定是否续传，不自动跳过失败条继续发。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

__all__ = [
    "UploadBatchPlan",
    "UploadBlocked",
    "UploadLedger",
    "UploadRecord",
    "UploadStatus",
    "UploadWarning",
    "plan_upload_batch",
]


class UploadStatus(StrEnum):
    """单条上传的结果状态。"""

    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class UploadBlocked(RuntimeError):
    """请求的上传违反**硬红线**约束，调用方必须停下。

    ⚠️ **不再用于「已上传过」**（**D-2**，2026-12-09）——
    spec §3.5：「已上传过 → **强提醒 + 用户选择**，不硬拒绝」。
    「已上传过」现在走 :class:`UploadWarning` + ``plan_upload_batch`` 的
    ``warned`` 列表；本异常只留给真正的红线违规（如批次内款号重复）。
    """


@dataclass(frozen=True, slots=True)
class UploadWarning:
    """一条**强提醒**（不阻断整个批次，但要人决策）。

    :param style_code: 款号
    :param clip_sha256: 成片 hash
    :param account: 账号
    :param message: 提醒文案（**含要人做的选择**）
    :param existing: 触发提醒的旧记录（已上传过的那条），无则 None
    :param requires_confirmation: True = 上传前**必须**有人明确选择「仍然上传」

    ⚠️ **「发过但已删」不算已上传过**（**D-3**）—— 平台侧删除回填后，
    这条不再进 ``warned``，可以正常上传。
    """

    style_code: str
    clip_sha256: str
    account: str
    message: str
    existing: UploadRecord | None = None
    requires_confirmation: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "clip_sha256": self.clip_sha256,
            "account": self.account,
            "message": self.message,
            "requires_confirmation": self.requires_confirmation,
            "existing_video_id": (
                self.existing.platform_video_id if self.existing else ""
            ),
        }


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

    def already_uploaded(
        self,
        style_code: str,
        clip_sha256: str,
        account: str,
        *,
        deleted_hashes: frozenset[str] = frozenset(),
    ) -> bool:
        """是否已成功上传过（幂等检查）。

        ⚠️ **「发过但已删」≠「发过」**（**D-3**）—— 若该成片 hash 在平台侧
        删除账本里（``ledger/deleted.jsonl``），**不算已上传过**：
        用户在后台删了就是想重发，硬拦会卡死（spec §2.7 D-3 / §3.5）。

        :param deleted_hashes: 平台侧已删除的成片 hash 集合
        """
        if clip_sha256 and clip_sha256 in deleted_hashes:
            return False
        record = self.find(style_code, clip_sha256, account)
        return record is not None and record.status is UploadStatus.SUCCEEDED

    def upload_warning(
        self,
        style_code: str,
        clip_sha256: str,
        account: str,
        *,
        deleted_hashes: frozenset[str] = frozenset(),
    ) -> UploadWarning | None:
        """「已上传过」的**可判定结果 + 提醒文案**（**D-2**）。

        **不再抛异常** —— spec §3.5：「已上传过 → 强提醒 + 用户选择，
        不硬拒绝」。账本只记「我们发过」，**不知道平台侧是否已手工删除**
        （删除回填落地后这个不确定性才收窄，见 D-3）。

        :return: ``None`` = 没上传过，可正常上传；
            否则返回带提醒文案的 :class:`UploadWarning`（**默认仍不上传**）。
        """
        if not self.already_uploaded(
            style_code, clip_sha256, account, deleted_hashes=deleted_hashes
        ):
            return None

        record = self.find(style_code, clip_sha256, account)
        video_id = record.platform_video_id if record else ""
        return UploadWarning(
            style_code=style_code,
            clip_sha256=clip_sha256,
            account=account,
            message=(
                f"款 {style_code} (hash {clip_sha256[:12]}…, 账号 {account}) "
                f"已上传过{f'（平台视频 ID {video_id}）' if video_id else ''}。"
                "⚠️ 请选择：「仍然上传」/「跳过」/「先在平台后台确认是否已删」。"
                "**默认不上传**。"
            ),
            existing=record,
            requires_confirmation=True,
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


@dataclass(frozen=True, slots=True)
class UploadBatchPlan:
    """一批上传的规划结果。

    :param uploadable: 可以上传的条目
    :param warned: **强提醒**条目（已上传过）—— 不阻断批次，但要人决策
    :param blocked: **硬阻断**条目（批次内款号重复等红线违规）

    ⚠️ **三态分开**（**D-2**，2026-12-09）：「已上传过」不再是硬阻断，
    也不是「跳过继续发」—— 它进 ``warned``，**等���人明确选择**。
    """

    uploadable: tuple[tuple[str, str], ...] = ()
    warned: tuple[UploadWarning, ...] = ()
    blocked: tuple[UploadRecord, ...] = ()

    @property
    def needs_decision(self) -> bool:
        """有需要人决策的条目 ⇒ 停下。"""
        return bool(self.warned)

    def to_dict(self) -> dict[str, object]:
        return {
            "uploadable": [list(item) for item in self.uploadable],
            "warned": [w.to_dict() for w in self.warned],
            "blocked": [r.to_dict() for r in self.blocked],
        }


def plan_upload_batch(
    ledger: UploadLedger,
    items: Sequence[tuple[str, str]],
    account: str,
    *,
    allow_reupload: bool = False,
    deleted_hashes: frozenset[str] = frozenset(),
) -> UploadBatchPlan:
    """规划本批要上传的条目。

    :param ledger: 当前账本
    :param items: ``(款号, 成片 hash)`` 列表
    :param account: 目标账号
    :param allow_reupload: **用户明确选择重发**的显式开关。
        True ⇒ 已上传过的条目直接进 ``uploadable``（**跳过强提醒**）。
        **默认 False —— 默认行为仍是不上传**（spec §3.5「已上传过 → 强提醒 +
        用户选择」，P-7）。
    :param deleted_hashes: 平台侧已删除的成片 hash 集合（**D-3**）——
        「发过但已删」**不算已上传过**，不触发强提醒。
    :return: :class:`UploadBatchPlan`（uploadable / warned / blocked 三态分开）

    ⚠️ **warned 不阻断、也不跳过** —— 批次应当停下等人决策，
    但它**不是**违规（不像 ``blocked``）。
    """
    uploadable: list[tuple[str, str]] = []
    warned: list[UploadWarning] = []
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

        warning = ledger.upload_warning(
            style_code, clip_sha256, account, deleted_hashes=deleted_hashes
        )
        if warning is not None:
            if allow_reupload:
                # 用户明确选择重发 —— 跳过提醒，直接进可上传列表
                uploadable.append((style_code, clip_sha256))
            else:
                warned.append(warning)
            continue

        uploadable.append((style_code, clip_sha256))

    return UploadBatchPlan(
        uploadable=tuple(uploadable),
        warned=tuple(warned),
        blocked=tuple(blocked),
    )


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
