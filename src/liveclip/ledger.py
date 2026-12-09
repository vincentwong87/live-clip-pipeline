"""账本：三本 append-only JSONL 记录。

STD-003 §1：账本 = 本地 **append-only** 记录文件，只记**平台再生不出来的事实** ——
这个款剪过没有、这条审核结论是什么、这条发过没有。**不是商品主数据**（那是飞书表）。

plan §5.2：**格式统一用 JSONL，不用 JSON 数组。** append-only 语义下，
JSON 数组必须「读全量 → 追加 → 整体重写」，不是原子操作，中断或并发会丢数据；
JSONL 是单次 ``O_APPEND`` 写入，原子且可 ``grep`` / ``git diff`` / 手工追加。

| 文件 | 记录什么 | 幂等键 |
|---|---|---|
| ``sku_clips.jsonl`` | 款级出片记录 | ``(sku, clip_sha256)`` |
| ``review.jsonl`` | 人工审核结论 | ``(sku, clip_sha256)`` |
| ``upload.jsonl`` | 上传结果 | ``(clip_sha256, account)`` |

**查重与幂等键全部以款为单位**（STD-003 §3 推论 1）：色与码不进账本、不进幂等键。

ADR-003 决策 3 挂载点 2：每条记录带 ``workspace_id``。**这是结构预留，不是功能** ——
V1 恒为 ``default``，不写任何校验。

纯计算模块：不写文件、不调模型；落盘由调用方决定。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "ClipRecord",
    "DeletionRecord",
    "DuplicateAlert",
    "ReviewRecord",
    "UploadRecord",
    "clip_records",
    "deletion_records",
    "duplicate_alerts",
    "read_jsonl",
    "review_records",
    "upload_records",
    "write_jsonl",
]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """读 JSONL。**忽略坏行** —— 账本是 append-only，坏行说明有人手改过。

    静默跳过而不是抛异常：账本的历史数据不能因为最后一行写坏了就整个不可读。
    """
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            rows.append(payload)
    return rows


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> Path:
    """把记录写成 JSONL（**整体覆盖**）。

    ⚠️ **只用于新建或整体重写场景**。追加单条记录应该用 ``append_jsonl`` ——
    本函数是"读全量 → 追加 → 整体重写"，不是原子操作。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    path.write_text(body, encoding="utf-8")
    return path


def append_jsonl(path: Path, row: dict[str, Any]) -> Path:
    """追加**单条**记录到 JSONL —— 原子 ``O_APPEND`` 写。

    这是账本唯一的正常写入方式。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


@dataclass(frozen=True, slots=True)
class ClipRecord:
    """款级出片记录（``ledger/sku_clips.jsonl``）。

    :param sku: 款号（款式编号，STD-003）
    :param clip_sha256: 成片内容 hash
    :param replay_id: 来源回放 ID
    :param created_at: 出片时间（ISO 8601）
    :param workspace_id: 租户标识（ADR-003 决策 3 挂载点 2）
    """

    sku: str
    clip_sha256: str
    replay_id: str
    created_at: str
    workspace_id: str = "default"

    @property
    def key(self) -> tuple[str, str]:
        """幂等键 ``(sku, clip_sha256)``。"""
        return (self.sku, self.clip_sha256)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "clip_sha256": self.clip_sha256,
            "replay_id": self.replay_id,
            "created_at": self.created_at,
            "workspace_id": self.workspace_id,
        }

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> ClipRecord:
        return cls(
            sku=str(row.get("sku", "")),
            clip_sha256=str(row.get("clip_sha256", "")),
            replay_id=str(row.get("replay_id", "")),
            created_at=str(row.get("created_at", "")),
            workspace_id=str(row.get("workspace_id", "default")),
        )


@dataclass(frozen=True, slots=True)
class ReviewRecord:
    """人工审核结论（``ledger/review.jsonl``）。

    **append-only，已存在的结论不得改写**（spec §3.5）。
    """

    sku: str
    clip_sha256: str
    approved: bool
    note: str
    decided_at: str
    workspace_id: str = "default"

    @property
    def key(self) -> tuple[str, str]:
        """幂等键 ``(sku, clip_sha256)``。"""
        return (self.sku, self.clip_sha256)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "clip_sha256": self.clip_sha256,
            "approved": self.approved,
            "note": self.note,
            "decided_at": self.decided_at,
            "workspace_id": self.workspace_id,
        }

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> ReviewRecord:
        return cls(
            sku=str(row.get("sku", "")),
            clip_sha256=str(row.get("clip_sha256", "")),
            approved=bool(row.get("approved", False)),
            note=str(row.get("note", "")),
            decided_at=str(row.get("decided_at", "")),
            workspace_id=str(row.get("workspace_id", "default")),
        )


@dataclass(frozen=True, slots=True)
class UploadRecord:
    """上传结果（``ledger/upload.jsonl``）。

    :param platform_video_id: 平台返回的视频 ID。**成功必填** ——
        spec §3.3 环节 5：「回读视频列表确认视频存在才算成功」
    """

    sku: str
    clip_sha256: str
    account: str
    ok: bool
    platform_video_id: str
    message: str
    updated_at: str
    workspace_id: str = "default"

    @property
    def key(self) -> tuple[str, str]:
        """幂等键 ``(clip_sha256, account)``。"""
        return (self.clip_sha256, self.account)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "clip_sha256": self.clip_sha256,
            "account": self.account,
            "ok": self.ok,
            "platform_video_id": self.platform_video_id,
            "message": self.message,
            "updated_at": self.updated_at,
            "workspace_id": self.workspace_id,
        }

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> UploadRecord:
        return cls(
            sku=str(row.get("sku", "")),
            clip_sha256=str(row.get("clip_sha256", "")),
            account=str(row.get("account", "")),
            ok=bool(row.get("ok", False)),
            platform_video_id=str(row.get("platform_video_id", "")),
            message=str(row.get("message", "")),
            updated_at=str(row.get("updated_at", "")),
            workspace_id=str(row.get("workspace_id", "default")),
        )


@dataclass(frozen=True, slots=True)
class DeletionRecord:
    """平台侧删除记录（``ledger/deleted.jsonl``）—— **D-3**。

    **删除是唯一发生在流水线之外的纠错动作**（spec §3.6）：用户在 TikTok
    后台手工删掉不合格的成片，流水线这边**必须**留痕，否则：

    - 查重（R5）与上传幂等会把「发过但已删」的款永久当成「发过」⇒ 好款被跳过
    - 「删了多少条、为什么删」无处可查 ⇒ 失去校准 AI 质检判据的唯一真实数据

    **append-only**：每条删除都追加一行，**不校验幂等** ——
    同一条成片被删多次（删了又发又删）是合法历史，每次都记。

    :param style_code: 款号。**允许为空**（款号未补时）
    :param clip_sha256: 被删**成片**的 hash（待发布文件）
    :param source_sha256: 被删内容对应的**开拍原片** hash。
        ⚠️ **上传幂等键用的是它**（ADR-015 决策 5：键 = ``(source_sha256, account)``）
        ⇒ 烧帧后成片 hash 与原片 hash 不同，**只记成片 hash 会让删除回填
        解除不了上传拦截**。两个都记，上传侧两个都收。
    :param account: 账号（**V1 只跑大账号**，字段已预留）
    :param deleted_at: 删除时间（ISO 8601）
    :param reason: 删除原因（人给，AI 不自定）
    :param platform_video_id: 被删视频的平台 ID（能拿到就填）
    """

    style_code: str
    clip_sha256: str
    account: str
    deleted_at: str
    source_sha256: str = ""
    reason: str = ""
    platform_video_id: str = ""

    @property
    def key(self) -> tuple[str, str]:
        """对账键：``(原片 hash, 账号)`` —— 与上传账本同口径。

        ⚠️ **优先用原片 hash** —— 上传幂等键就是它。
        没有原片 hash 时退回成片 hash（早期记录）。
        """
        digest = self.source_sha256 or self.clip_sha256
        return (digest, self.account)

    def to_dict(self) -> dict[str, Any]:
        return {
            "style_code": self.style_code,
            "clip_sha256": self.clip_sha256,
            "source_sha256": self.source_sha256,
            "account": self.account,
            "deleted_at": self.deleted_at,
            "reason": self.reason,
            "platform_video_id": self.platform_video_id,
        }

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> DeletionRecord:
        return cls(
            style_code=str(row.get("style_code", "")),
            clip_sha256=str(row.get("clip_sha256", "")),
            account=str(row.get("account", "")),
            deleted_at=str(row.get("deleted_at", "")),
            source_sha256=str(row.get("source_sha256", "")),
            reason=str(row.get("reason", "")),
            platform_video_id=str(row.get("platform_video_id", "")),
        )


@dataclass(frozen=True, slots=True)
class DuplicateAlert:
    """重复款提醒（spec §3.7）。

    **提醒级 / 强提醒级，不阻断** —— 跨场重复是常态，
    把它当错误拦掉是过度设计（spec §3.7）。

    :param sku: 款号
    :param clip_count: 该款累计出片数
    :param last_uploaded_at: 上次上传时间（ISO 8601），未上传过则为空串
    :param days_since_upload: 距上次上传的天数，未上传过则 None
    :param strong: 是否强提醒（距上次上传 < ``min_gap_days``）
    """

    sku: str
    clip_count: int
    last_uploaded_at: str
    days_since_upload: float | None
    strong: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "clip_count": self.clip_count,
            "last_uploaded_at": self.last_uploaded_at,
            "days_since_upload": self.days_since_upload,
            "strong": self.strong,
        }


def clip_records(path: Path) -> list[ClipRecord]:
    """读出片记录。"""
    return [ClipRecord.from_dict(r) for r in read_jsonl(path)]


def review_records(path: Path) -> list[ReviewRecord]:
    """读审核结论。"""
    return [ReviewRecord.from_dict(r) for r in read_jsonl(path)]


def upload_records(path: Path) -> list[UploadRecord]:
    """读上传记录。"""
    return [UploadRecord.from_dict(r) for r in read_jsonl(path)]


def deletion_records(path: Path) -> list[DeletionRecord]:
    """读平台侧删除记录（**D-3**）。"""
    return [DeletionRecord.from_dict(r) for r in read_jsonl(path)]


def duplicate_alerts(
    *,
    sku: str,
    clips: Sequence[ClipRecord],
    uploads: Sequence[UploadRecord],
    min_clip_count: int = 3,
    min_gap_days: float | None = None,
    now: str | None = None,
) -> DuplicateAlert | None:
    """算出某款的重复提醒。

    **两条判据**（spec §3.7，阈值进 config）：

    | 判据 | 阈值 | 强度 |
    |---|---|---|
    | 累计出片数 | 同款 ≥ ``min_clip_count`` | 提醒 |
    | 时间间隔 | 距上次上传 < ``min_gap_days`` | **强提醒** |

    :param sku: 款号
    :param clips: 全部出片记录
    :param uploads: 全部上传记录
    :param min_clip_count: 累计出片数阈值
    :param min_gap_days: 时间间隔阈值（天）。**None = 不启用** ——
        首跑无基线，只记录间隔天数分布，第二场起启用（台账 T18）
    :param now: 当前时间（ISO 8601）。None 时不算时间间隔
    :return: 提醒。**不满足任何判据时返回 None**（不阻断）
    """
    own_clips = [c for c in clips if c.sku == sku]
    own_uploads = [
        u for u in uploads if u.sku == sku and u.ok and u.updated_at
    ]
    latest = max((u.updated_at for u in own_uploads), default="")

    days_since: float | None = None
    strong = False
    if min_gap_days is not None and latest and now:
        days_since = _days_between(latest, now)
        strong = days_since < min_gap_days

    count_alert = len(own_clips) >= min_clip_count
    if not count_alert and not strong:
        return None

    return DuplicateAlert(
        sku=sku,
        clip_count=len(own_clips),
        last_uploaded_at=latest,
        days_since_upload=days_since,
        strong=strong,
    )


def _days_between(earlier: str, later: str) -> float:
    """两个 ISO 8601 时间戳之间的天数。解析失败返回 0.0（保守地当作"刚发生过"）。"""
    from datetime import datetime

    try:
        a = datetime.fromisoformat(earlier)
        b = datetime.fromisoformat(later)
    except ValueError:
        return 0.0
    if a.tzinfo is None and b.tzinfo is not None:
        a = a.replace(tzinfo=b.tzinfo)
    elif b.tzinfo is None and a.tzinfo is not None:
        b = b.replace(tzinfo=a.tzinfo)
    return max((b - a).total_seconds() / 86400.0, 0.0)


@dataclass(frozen=True, slots=True)
class LedgerPaths:
    """三本账的路径。

    :param root: 账本目录
    :param workspace_id: 租户标识
    """

    root: Path
    workspace_id: str = "default"

    @property
    def clips(self) -> Path:
        """出片账。"""
        return self.root / "sku_clips.jsonl"

    @property
    def reviews(self) -> Path:
        """审核结论账。"""
        return self.root / "review.jsonl"

    @property
    def uploads(self) -> Path:
        """上传账。"""
        return self.root / "upload.jsonl"

    @property
    def deletions(self) -> Path:
        """平台侧删除账（**D-3**）—— append-only JSONL。"""
        return self.root / "deleted.jsonl"
