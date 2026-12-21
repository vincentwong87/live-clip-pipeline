"""上传环节的幂等账本与逐条记录（spec §3.5 / §3.6）。

这一层只管「状态与判定」，不含浏览器自动化实现。上传实现可替换
（spec §4.1「上传实现可替换」），所以账本必须独立于任何 Playwright 细节。

三个不可让步的性质：

1. **幂等键 = 开拍原片 hash + 账号**（ADR-015 决策 5）。已上传过 →
   **强提醒 + 用户选择**（**D-2**，2026-12-09 改）：不再抛异常硬拒绝，
   而是返回可判定的结果 + 提醒文案，由调用方决定。**默认行为仍是不上传** ——
   只是从「抛异常」变成「停下等人决策」。
2. **逐条记录**：哪条、什么时间、结果、平台返回的视频 ID。
   只记批次成败是不够的（spec §3.6：部分成功是最危险的状态）。
3. **失败即停剩余条目**：由人决定是否续传，不自动跳过失败条继续发。

⚠️ **款号不是幂等键的一部分** —— 款号是元数据。同一文件挂错款号不该被判成两条
（ADR-015 决策 5）。待发布文件的 hash 记在 ``published_sha256``，**只记不判**
（封面会迭代，用产物 hash 判重会导致重复发布）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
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
    "assign_schedule_slots",
    "plan_upload_batch",
]


class UploadStatus(StrEnum):
    """单条上传的结果状态。"""

    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    #: **已点发布，回读未确认**（ADR-015 决策 6）。
    #:
    #: ⚠️ **必须参与重复拦截** —— 回读失败若记 ``FAILED``/``PENDING``，
    #: 重跑会**重发已发出的视频**（spec §3.6「部分成功是最危险的状态」）。
    #: 提醒文案与 ``SUCCEEDED`` 不同：**可能已发布，先去后台确认，不要直接重发**。
    SUBMITTED_UNVERIFIED = "submitted_unverified"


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

    :param style_code: 款号（**仅供人看**，不参与判重）
    :param source_sha256: 开拍原片 hash —— 幂等键的一半
    :param account: 账号
    :param message: 提醒文案（**含要人做的选择**）
    :param existing: 触发提醒的旧记录（已上传过的那条），无则 None
    :param requires_confirmation: True = 上传前**必须**有人明确选择「仍然上传」

    ⚠️ **「发过但已删」不算已上传过**（**D-3**）—— 平台侧删除回填后，
    这条不再进 ``warned``，可以正常上传。
    """

    style_code: str
    source_sha256: str
    account: str
    message: str
    existing: UploadRecord | None = None
    requires_confirmation: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "source_sha256": self.source_sha256,
            "account": self.account,
            "message": self.message,
            "requires_confirmation": self.requires_confirmation,
            "existing_video_id": (self.existing.platform_video_id if self.existing else ""),
            "existing_status": (self.existing.status.value if self.existing else ""),
        }


@dataclass(frozen=True, slots=True)
class UploadRecord:
    """一条上传记录。

    :param style_code: 款号。**普通字段，不是幂等键的一部分**
        （ADR-015 决策 5：同一文件挂错款号不该被判成两条）
    :param source_sha256: **开拍原片** hash —— 幂等键的一半。

        ⚠️ **不是待发布文件的 hash** —— 封面会持续迭代，用产物 hash 判重
        会导致「换一次封面 ⇒ 判没发过 ⇒ 重复发布」（不可逆）。
        产物 hash 记在 ``published_sha256``，只作追溯，不参与判重。
    :param account: 账号 —— 幂等键的另一半
    :param status: 结果状态
    :param platform_video_id: 平台返回的视频 ID，成功时应有值
    :param published_sha256: 待发布文件 hash（只记不判）
    :param scheduled_at: **计划发布时间**（ISO 8601 字符串，空 = 立即发布/未定时）。
        「预约中」是派生值（``pending + scheduled_at > 当前时间``），**不存状态**
        （ADR-042 决策 9）。
    :param title: **发布标题**（caption 首行）。⚠️ **对账回填的匹配键** ——
        作品列表链接文本 = 标题 + 描述 + hashtags 拼接，**不含款号** ⇒
        账本不存 title 就没法把作品列表里的某条对回这条记录（ADR-042 决策 6）。
    :param message: 描述
    :param updated_at: 时间戳（ISO 8601）
    """

    style_code: str
    source_sha256: str
    account: str
    status: UploadStatus
    platform_video_id: str = ""
    published_sha256: str = ""
    scheduled_at: str = ""
    title: str = ""
    message: str = ""
    updated_at: str = ""

    @property
    def key(self) -> tuple[str, str]:
        """幂等键：``(source_sha256, account)``（ADR-015 决策 5）。

        ⚠️ **款号不在键里** —— 款号是元数据。
        """
        return (self.source_sha256, self.account)

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "source_sha256": self.source_sha256,
            "account": self.account,
            "status": self.status.value,
            "platform_video_id": self.platform_video_id,
            "published_sha256": self.published_sha256,
            "scheduled_at": self.scheduled_at,
            "title": self.title,
            "message": self.message,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> UploadRecord:
        return cls(
            style_code=str(payload["style_code"]),
            source_sha256=str(payload["source_sha256"]),
            account=str(payload["account"]),
            status=UploadStatus(str(payload["status"])),
            platform_video_id=str(payload.get("platform_video_id", "")),
            published_sha256=str(payload.get("published_sha256", "")),
            # ⚠️ **老账本没有 scheduled_at 字段** —— 兼容读取为空串（不报错）
            scheduled_at=str(payload.get("scheduled_at", "") or ""),
            # ⚠️ **老账本没有 title 字段** —— 兼容读取为空串（不报错）
            title=str(payload.get("title", "") or ""),
            message=str(payload.get("message", "")),
            updated_at=str(payload.get("updated_at", "")),
        )


@dataclass(frozen=True, slots=True)
class UploadLedger:
    """上传账本。

    :param records: 全部记录
    """

    records: tuple[UploadRecord, ...] = field(default_factory=tuple)

    def find(self, source_sha256: str, account: str) -> UploadRecord | None:
        """按幂等键找记录：``(source_sha256, account)``。

        ⚠️ **款号不参与查找**（ADR-015 决策 5）。
        """
        key = (source_sha256, account)
        for r in self.records:
            if r.key == key:
                return r
        return None

    def already_uploaded(
        self,
        source_sha256: str,
        account: str,
        *,
        deleted_hashes: frozenset[str] = frozenset(),
    ) -> bool:
        """是否已成功上传过（幂等检查）。

        ⚠️ **「发过但已删」≠「发过」**（**D-3**）—— 若该原片 hash 在平台侧
        删除账本里（``ledger/deleted.jsonl``），**不算已上传过**：
        用户在后台删了就是想重发，硬拦会卡死（spec §2.7 D-3 / §3.5）。

        ⚠️ **``SUBMITTED_UNVERIFIED`` 也算「已上传过」**（ADR-015 决策 6）——
        回读未确认 ≠ 没发过。它由 :meth:`upload_warning` 单独给文案。

        :param deleted_hashes: 平台侧已删除的原片 hash 集合
        """
        if source_sha256 and source_sha256 in deleted_hashes:
            return False
        record = self.find(source_sha256, account)
        if record is None:
            return False
        return record.status in (UploadStatus.SUCCEEDED, UploadStatus.SUBMITTED_UNVERIFIED)

    def upload_warning(
        self,
        source_sha256: str,
        account: str,
        *,
        deleted_hashes: frozenset[str] = frozenset(),
    ) -> UploadWarning | None:
        """「已上传过」的**可判定结果 + 提醒文案**（**D-2**）。

        **不再抛异常** —— spec §3.5：「已上传过 → 强提醒 + 用户选择，
        不硬拒绝」。账本只记「我们发过」，**不知道平台侧是否已手工删除**
        （删除回填落地后这个不确定性才收窄，见 D-3）。

        ⚠️ **两类状态文案不同**（ADR-015 决策 6）：

        | 状态 | 文案要点 |
        |---|---|
        | ``SUCCEEDED`` | 已上传过（有平台视频 ID） |
        | ``SUBMITTED_UNVERIFIED`` | **可能已发布，先去后台确认，不要直接重发** |

        :return: ``None`` = 没上传过，可正常上传；
            否则返回带提醒文案的 :class:`UploadWarning`（**默认仍不上传**）。
        """
        if not self.already_uploaded(source_sha256, account, deleted_hashes=deleted_hashes):
            return None

        record = self.find(source_sha256, account)
        video_id = record.platform_video_id if record else ""

        if record is not None and record.status is UploadStatus.SUBMITTED_UNVERIFIED:
            message = (
                f"原片 hash {source_sha256[:12]}…（账号 {account}）"
                "**可能已发布**（已点发布但回读未确认）。"
                "⚠️ **先去后台确认，不要直接重发** —— "
                "确认平台侧没有这条再决定重发；确认不了就停下等人。"
                "**默认不上传**。"
            )
        else:
            message = (
                f"原片 hash {source_sha256[:12]}…（账号 {account}）"
                f"已上传过{f'（平台视频 ID {video_id}）' if video_id else ''}。"
                "⚠️ 请选择：「仍然上传」/「跳过」/「先在平台后台确认是否已删」。"
                "**默认不上传**。"
            )

        return UploadWarning(
            style_code=record.style_code if record else "",
            source_sha256=source_sha256,
            account=account,
            message=message,
            existing=record,
            requires_confirmation=True,
        )

    def succeeded(self) -> tuple[UploadRecord, ...]:
        return tuple(r for r in self.records if r.status is UploadStatus.SUCCEEDED)

    def failed(self) -> tuple[UploadRecord, ...]:
        return tuple(r for r in self.records if r.status is UploadStatus.FAILED)

    def pending(self) -> tuple[UploadRecord, ...]:
        return tuple(r for r in self.records if r.status is UploadStatus.PENDING)

    def submitted_unverified(self) -> tuple[UploadRecord, ...]:
        """**已点发布、回读未确认**的条目（ADR-015 决策 6）。

        ⚠️ 这一类**最危险** —— 它可能是「已发布但没读到」，也可能是「真的没发成」。
        两种情况的补救方式相反（前者要先去后台查，后者才能重发），
        所以**不能自动重试**，只能停下等人确认。
        """
        return tuple(r for r in self.records if r.status is UploadStatus.SUBMITTED_UNVERIFIED)

    def with_record(self, record: UploadRecord) -> UploadLedger:
        """返回追加了一条记录的新账本（同键则替换）。"""
        kept = [r for r in self.records if r.key != record.key]
        kept.append(record)
        return UploadLedger(records=tuple(kept))

    def to_dict(self) -> dict[str, object]:
        return {"records": [r.to_dict() for r in self.records]}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> UploadLedger:
        # ⚠️ 根节点非 object（[] / "x" / 1）⇒ 抛 ValueError（不抛 AttributeError）
        # —— 调用方（如 match._load_recent_published_skus）捕获 ValueError 后降级为空账本
        if not isinstance(payload, dict):
            raise ValueError(f"上传账本根节点必须是 object，得到 {type(payload).__name__}")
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

        ⚠️ **原子写**：先写 ``<path>.tmp`` 再 ``Path.replace``（底层 os.replace，POSIX rename 原子）——
        直接 ``write_text`` 写一半被 kill 会截断账本，下次加载报「账本损坏」。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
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


def assign_schedule_slots(
    count: int,
    slots: Sequence[str],
    max_per_day: int,
    *,
    now: datetime | None = None,
    occupied: Sequence[datetime] = (),
) -> list[str]:
    """给 N 条视频分配发布时间（ADR-018 决策 4：错峰定时）。

    规则（**全部来自 ADR-018 决策 4**，改值请改 ``config.toml``）：

    - **频率**：每天最多 ``max_per_day`` 个（用户：「一天一个」）
    - **时间槽**：``slots`` 里的时刻**交替**使用（用户：「或者中午，或者晚上」）
    - **起点**：从「今天」的**下一个可用槽位**开始，依次往后排

    ⚠️ **起点不排到过去**：若今天已没有未过去的槽位，起点顺延到明天。
    「下一个可用槽位」= 严格晚于 ``now`` 的那个槽位。

    ⚠️ **「每天最多 max_per_day 个」是账号级约束，不是场次级**（2.0 多场批量）：
    多场各自跑 ``upload_prepare`` 时，若都从 ``now`` 独立起排，会**撞在同一槽位**。
    ⇒ 传入 ``occupied``（已被占用的时刻）⇒ 本次分配**跳过**这些槽位，
    并把「同一天已排满」的日期整体跳过。

    :param count: 要分配几条
    :param slots: 时刻列表，如 ``("12:00", "20:00")``（``HH:MM``）
    :param max_per_day: 每天最多几条
    :param now: 参照时间（默认当前本地时间）。**测试可注入**
    :param occupied: **已被占用的时刻**（datetime 列表）—— 多场批量时传入前面几场
        已排的槽位，避免撞车
    :return: 长度为 ``count`` 的 ISO 8601 时间串列表（带本地时区偏移）
    :raises ValueError: ``slots`` 为空 / 格式非法 / ``max_per_day`` 超过槽位数

    ⚠️ **返回的是「计划发布时间」，不是「已发布」** —— 实际发布由人在平台上
    点确认（ADR-015 决策 3：放行权在人）。
    """
    if count <= 0:
        return []
    if not slots:
        raise ValueError("schedule_slots 不能为空 —— 没有槽位就没法排期")
    if max_per_day <= 0:
        raise ValueError("max_per_day 必须 ≥ 1")

    parsed: list[tuple[int, int]] = []
    for raw in slots:
        text = str(raw).strip()
        parts = text.split(":")
        if len(parts) != 2:
            raise ValueError(f"槽位格式必须是 HH:MM，得到 {raw!r}")
        try:
            hour, minute = int(parts[0]), int(parts[1])
        except ValueError as exc:
            raise ValueError(f"槽位格式必须是 HH:MM，得到 {raw!r}") from exc
        if not (0 <= hour < 24 and 0 <= minute < 60):
            raise ValueError(f"槽位时间非法：{raw!r}")
        parsed.append((hour, minute))
    parsed.sort()

    if max_per_day > len(parsed):
        raise ValueError(f"max_per_day={max_per_day} 超过槽位数 {len(parsed)} —— 同一天会撞车")

    reference = now or datetime.now().astimezone()
    today = reference.date()

    # 起点：今天第一个严格晚于 now 的槽位；没有就顺延到明天第一个槽位
    start_slot = len(parsed)
    for index, (hour, minute) in enumerate(parsed):
        candidate = datetime(
            today.year, today.month, today.day, hour, minute, tzinfo=reference.tzinfo
        )
        if candidate > reference:
            start_slot = index
            break
    if start_slot == len(parsed):
        start_day = today + timedelta(days=1)
        start_slot = 0
    else:
        start_day = today

    # 已被占用的：按 (日期, 槽位时刻) 索引
    taken: set[tuple[object, tuple[int, int]]] = set()
    for moment in occupied:
        taken.add((moment.date(), (moment.hour, moment.minute)))

    # 候选单元序列：**槽位全局交替**，每 ``max_per_day`` 个换一天。
    # ⇒ unit k ⇒ 槽位 parsed[(start_slot + k) % n]，日期 start_day + k // max_per_day
    # （无占用时与 1.0 的 `(start_slot + index) % n` + `index // max_per_day` 完全等价）
    out: list[str] = []
    per_day: dict[object, int] = {}
    unit = 0
    max_iterations = count * len(parsed) * 4 + 64
    while len(out) < count:
        if unit > max_iterations:
            raise ValueError(
                "排期失败：可用槽位不足（occupied 过多，或 max_per_day 与槽位数不匹配）"
            )
        slot = parsed[(start_slot + unit) % len(parsed)]
        day = start_day + timedelta(days=unit // max_per_day)
        key = (day, slot)
        used_today = per_day.get(day, 0)
        if key in taken or used_today >= max_per_day:
            # 这一单元不可用（被占 / 当天已排满）⇒ 跳到下一个单元
            unit += 1
            continue
        moment = datetime(day.year, day.month, day.day, slot[0], slot[1], tzinfo=reference.tzinfo)
        out.append(moment.isoformat())
        taken.add(key)
        per_day[day] = used_today + 1
        unit += 1
    return out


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
    :param items: ``(款号, 开拍原片 hash)`` 列表
    :param account: 目标账号
    :param allow_reupload: **用户明确选择重发**的显式开关。
        True ⇒ 已上传过的条目直接进 ``uploadable``（**跳过强提醒**）。
        **默认 False —— 默认行为仍是不上传**（spec §3.5「已上传过 → 强提醒 +
        用户选择」，P-7）。
    :param deleted_hashes: 平台侧已删除的原片 hash 集合（**D-3**）——
        「发过但已删」**不算已上传过**，不触发强提醒。
    :return: :class:`UploadBatchPlan`（uploadable / warned / blocked 三态分开）

    ⚠️ **warned 不阻断、也不跳过** —— 批次应当停下等人决策，
    但它**不是**违规（不像 ``blocked``）。

    ⚠️ **批次内查重按原片 hash，不按款号**（ADR-015 决策 5：款号是元数据，
    不是键）。同一原片在一批里出现两次才是真重复。
    """
    uploadable: list[tuple[str, str]] = []
    warned: list[UploadWarning] = []
    blocked: list[UploadRecord] = []
    seen: set[str] = set()

    for style_code, source_sha256 in items:
        if source_sha256 in seen:
            blocked.append(
                UploadRecord(
                    style_code=style_code,
                    source_sha256=source_sha256,
                    account=account,
                    status=UploadStatus.FAILED,
                    message="同一批次内原片重复",
                )
            )
            continue
        seen.add(source_sha256)

        warning = ledger.upload_warning(source_sha256, account, deleted_hashes=deleted_hashes)
        if warning is not None:
            if allow_reupload:
                # 用户明确选择重发 —— 跳过提醒，直接进可上传列表
                uploadable.append((style_code, source_sha256))
            else:
                warned.append(warning)
            continue

        uploadable.append((style_code, source_sha256))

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
    for style_code, source_sha256, ok, video_id, message in results:
        records.append(
            UploadRecord(
                style_code=style_code,
                source_sha256=source_sha256,
                account=account,
                status=UploadStatus.SUCCEEDED if ok else UploadStatus.FAILED,
                platform_video_id=video_id,
                message=message,
            )
        )
    return tuple(records)
