#!/usr/bin/env python
"""环节 5 上传准备 CLI（步骤 1–3，纯本地，不碰浏览器）。

**形态**：本地确定性工具 + AI 会话（ADR-015 决策 1）—— **不写浏览器自动化代码**。
本脚本做步骤 1–3；步骤 4–7（人选文件 / AI 填表 / 人点发布 / AI 回读）在会话里做。

用法::

    # 只规划，不烧帧
    uv run python scripts/run_upload_prepare.py --root data --session 20261207 --dry-run

    # 规划 + 烧封面帧
    uv run python scripts/run_upload_prepare.py --root data --session 20261207 \\
      --account my_account

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功（含「有条被停线」—— 停线是有效结论，不是失败）
- 1 = 硬失败（批次整体停：存在 warned / blocked）
- 2 = 参数错误

**⚠️ 本步骤零豆、零浏览器、零上传** —— 只读元数据、算 hash、烧封面帧。

**三条停线判据**（ADR-015 决策 2 的 P0 预检）：
1. ``title`` 为空 ⇒ 停该条（**不编造文案**）
2. 缺封面图 ⇒ 停该条
3. 批次规划出现 ``warned`` / ``blocked`` ⇒ **整体停**（不打开浏览器）
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from liveclip.core.config import (
    AccountConfig,
    ConfigError,
    GateConfig,
    UploadConfig,
    load_account_config,
    load_default_account,
    load_step_config,
)
from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.core.hashing import file_sha256
from liveclip.core.meta import MediaMeta, read_media_meta
from liveclip.core.workspace import Workspace, resolve_unit_id
from liveclip.freeze import FreezeError, freeze_frame_head
from liveclip.ledger import read_jsonl
from liveclip.upload import UploadLedger, assign_schedule_slots, plan_upload_batch


@dataclass(slots=True)
class PrepareItem:
    """一条待发布条目的准备结果。

    :param key: 台账 key（``场次ID@款起始时间戳``）
    :param style_code: 款号
    :param source_sha256: **开拍原片 hash** —— 幂等身份（ADR-015 决策 5）
    :param published_sha256: 待发布文件 hash —— 只记不判
    :param payload: 填表载荷（标题 / 描述 / 话题）
    :param stop_reason: 停线原因（空 = 不停线）
    :param published_path: 待发布文件路径
    :param burn: 烧帧校验结果
    :param scheduled_at: **计划发布时间**（ISO 8601）—— 错峰定时分配
        （ADR-018 决策 4）。**只是计划**，实际发布由人在平台点确认。
    """

    key: str
    style_code: str = ""
    source_sha256: str = ""
    published_sha256: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    stop_reason: str = ""
    published_path: str = ""
    burn: dict[str, Any] = field(default_factory=dict)
    scheduled_at: str = ""
    #: AI 质检放行标记：``auto``（自动放行）/ ``manual``（停关口交人）
    release: str = "manual"
    #: 判为 manual 的原因（空 = 全过）
    release_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "style_code": self.style_code,
            "source_sha256": self.source_sha256,
            "published_sha256": self.published_sha256,
            "payload": self.payload,
            "stop_reason": self.stop_reason,
            "published_path": self.published_path,
            "burn": self.burn,
            "scheduled_at": self.scheduled_at,
            "release": self.release,
            "release_reasons": self.release_reasons,
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="环节 5 上传准备（步骤 1–3，纯本地）")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--config", default="config.toml", type=Path, help="配置文件")
    parser.add_argument("--session", required=True, help="场次 ID（如 20261207）")
    parser.add_argument(
        "--account",
        default=None,
        help=(
            "账号配置 key（``[accounts.<name>]``）—— 省略用顶层 default_account；"
            "缺段硬报错（ADR-048）"
        ),
    )
    parser.add_argument(
        "--ledger",
        default=None,
        type=Path,
        help="上传账本 JSON 路径（默认 data/ledger/upload.json）",
    )
    parser.add_argument(
        "--deleted",
        default=None,
        type=Path,
        help="平台侧删除账 JSONL（**D-3**）——「发过但已删」不算已上传过",
    )
    parser.add_argument(
        "--cover",
        default=None,
        type=Path,
        help="封面图路径（覆盖按 key 约定的自动查找）",
    )
    parser.add_argument(
        "--allow-reupload",
        action="store_true",
        help="**用户明确选择重发**的显式开关（默认关 = 默认不上传）",
    )
    parser.add_argument(
        "--now",
        default=None,
        help=(
            "错峰定时的参照时间（ISO 8601，如 2026-12-09T09:00:00+08:00）—— "
            "默认当前时间。**测试/复核用**，日常不用给"
        ),
    )
    parser.add_argument(
        "--occupied",
        default=None,
        type=Path,
        help=(
            "已占用的发布时间清单（JSON 数组，元素是 ISO 8601 时间串）—— "
            "**多场批量时传入前面几场已排的槽位**，避免撞同一槽位"
        ),
    )
    parser.add_argument(
        "--only",
        default=None,
        help=(
            "只处理某一条（台账 key，如 20261207@3721.500）—— "
            "**批量重跑时用**：不指定就会把目录里所有成片都重烧一遍封面帧，"
            "已经发布过的那条会被覆盖"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只规划不烧帧",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )

    try:
        cfg: UploadConfig = load_step_config(args.config, "upload", UploadConfig)
        gate_cfg: GateConfig = load_step_config(args.config, "gate", GateConfig)
        # ⚠️ **--account 语义升级为账号配置 key**（ADR-048 决策 3）：
        # 不传用 default_account 兜底；缺段硬报错，绝不静默回退到别的账号。
        account = args.account if args.account is not None else load_default_account(args.config)
        account_cfg: AccountConfig = load_account_config(args.config, account)
    except ConfigError as exc:
        print(f"参数错误：配置读取失败 —— {exc}", file=sys.stderr)
        return EXIT_USAGE

    packaged_dir = ws.output
    if not packaged_dir.exists():
        print(f"硬失败：待审目录不存在 {packaged_dir}", file=sys.stderr)
        return EXIT_FAILED

    ledger_path = args.ledger or (ws.ledger / "upload.json")
    deleted_path = args.deleted or (ws.ledger / "deleted.jsonl")

    items = _collect_items(packaged_dir, cfg)
    if args.only:
        items = [i for i in items if i.key == args.only]
        if not items:
            print(f"硬失败：{packaged_dir} 里没有 {args.only}", file=sys.stderr)
            return EXIT_FAILED
    if not items:
        print(f"硬失败：{packaged_dir} 里没有成片元数据", file=sys.stderr)
        return EXIT_FAILED

    # ── 步骤 2：算原片 hash（幂等身份，ADR-015 决策 5）──────────────────
    # ⚠️ **必须先算再判重** —— 幂等键 = (source_sha256, account)。
    # 顺序反了会用空 hash 去规划，整批都被判成「未进入可上传列表」。
    upload_ledger = _load_upload_ledger(ledger_path)
    edited_ledger = _load_json(ws.ledger / "edited.json")
    for item in items:
        if item.stop_reason:
            continue
        raw = _raw_for(packaged_dir, item.key, edited_ledger)
        if raw is None:
            item.stop_reason = (
                f"找不到开拍原片（{packaged_dir}/_raw/ 下无对应文件，"
                "且台账未记 raw_clip_path）—— **不猜**，该条停线"
            )
            continue
        item.source_sha256 = file_sha256(raw)

    # ── 步骤 2.5：批次规划（有 warned 即整体停）──────────────────────────
    # ⚠️ **两个 hash 都收** —— 删除账可能记**成片** hash，
    # 而幂等键用的是**原片** hash（ADR-015 决策 5）。烧帧后两者不同。
    deleted_hashes = frozenset(
        digest
        for row in read_jsonl(deleted_path)
        for digest in (
            str(row.get("source_sha256", "") or ""),
            str(row.get("clip_sha256", "") or ""),
        )
        if digest
    )
    plan = plan_upload_batch(
        upload_ledger,
        [(item.style_code, item.source_sha256) for item in items],
        account,
        allow_reupload=args.allow_reupload or cfg.allow_reupload,
        deleted_hashes=deleted_hashes,
    )

    warned_keys = {w.source_sha256 for w in plan.warned}
    blocked_keys = {r.source_sha256 for r in plan.blocked}
    uploadable_keys = {digest for _, digest in plan.uploadable}

    # ── 步骤 3：封面定帧 1s（封面卡前置到成片开头，见 liveclip.freeze）──
    # ⚠️ 2026-12-31 换实现：原 `burn_cover`（ADR-014，替换前 1s）→ `freeze_frame_head`
    # （前置 1s 封面卡 + 原片整体后移，3:4 封面上下模糊延展 9:16）。
    # 风格参数（秒数 / blur_pad|pad / 定帧段音频）全在 `liveclip/freeze.py` 顶部常量，
    # 要改风格改那里；`FREEZE_SECONDS = 0` 即关闭（原片直出）。
    for item in items:
        if item.stop_reason:
            continue
        if item.source_sha256 in warned_keys:
            item.stop_reason = "已上传过 —— **可能已发布，先去后台确认，不要直接重发**"
            continue
        if item.source_sha256 in blocked_keys:
            item.stop_reason = "批次内硬阻断（原片重复等）—— 批次必须停下等人工决策"
            continue
        if item.source_sha256 not in uploadable_keys:
            item.stop_reason = "未进入可上传列表"

        raw = _raw_for(packaged_dir, item.key, edited_ledger)
        if raw is None:
            continue

        cover = args.cover or packaged_dir / f"{item.key}{cfg.cover_image_suffix}"
        if not cover.exists():
            item.stop_reason = f"缺封面图（{cover.name}）—— 需先做封面"
            continue

        out = packaged_dir / f"{item.key}.published.mp4"
        if args.dry_run:
            item.published_path = str(out)
            continue
        try:
            freeze_frame_head(raw, cover, out)
        except FreezeError as exc:
            item.stop_reason = f"封面定帧失败：{exc}"
            continue
        item.published_path = str(out)
        item.published_sha256 = file_sha256(out)

    # ── 步骤 3.5：错峰定时分配（ADR-018 决策 4）─────────────────────────
    # ⚠️ **只给就绪条目排期** —— 停线条目没有可发布的东西。
    # ⚠️ **这是「计划发布时间」，不是「已发布」** —— 实际发布由人在平台点确认
    # （ADR-015 决策 3：放行权在人）。
    ready = [item for item in items if not item.stop_reason]
    if ready:
        try:
            reference = _parse_now(args.now)
            now_for_occupied = reference or datetime.now().astimezone()
            occupied = _load_occupied(args.occupied) + _occupied_from_ledger(
                upload_ledger, now_for_occupied
            )
            # 排期槽位 / 每天上限是**账号级配置**（ADR-048）—— 读 [accounts.<account>]
            slots = assign_schedule_slots(
                len(ready),
                account_cfg.schedule_slots,
                account_cfg.max_per_day,
                now=reference,
                occupied=occupied,
            )
        except ValueError as exc:
            print(f"参数错误：错峰定时分配失败 —— {exc}", file=sys.stderr)
            return EXIT_USAGE
        for item, when in zip(ready, slots, strict=True):
            item.scheduled_at = when

    # ── 步骤 3.6：AI 质检 role —— 放行判定（条件关口判据，配置化）────────
    # ⚠️ 放行条件定义权在人（红线 5）：判据读 [steps.gate]，不硬编码。
    _evaluate_release(
        items,
        recut_dir=ws.recut,
        copy_path=ws.segments / "copy.json",
        packaged_dir=packaged_dir,
        cover_suffix=cfg.cover_image_suffix,
        gate_cfg=gate_cfg,
    )

    # ── 输出报告 ───────────────────────────────────────────────────────
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report_path = ws.reports / f"upload-prepare-{stamp}.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "session": ws.session_id,
        "account": account,
        "generated_at": stamp,
        "dry_run": args.dry_run,
        "summary": {
            "total": len(items),
            "ready": sum(1 for i in items if not i.stop_reason),
            "stopped": sum(1 for i in items if i.stop_reason),
            "warned": len(plan.warned),
            "blocked": len(plan.blocked),
            "release_auto": sum(1 for i in items if i.release == "auto"),
            "release_manual": sum(1 for i in items if i.release != "auto"),
        },
        "items": [item.to_dict() for item in items],
    }
    report_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    _print_summary(payload, plan, report_path)
    return EXIT_OK if payload["summary"]["stopped"] == 0 else EXIT_FAILED


def _evaluate_release(
    items: list[PrepareItem],
    *,
    recut_dir: Path,
    copy_path: Path,
    packaged_dir: Path,
    cover_suffix: str,
    gate_cfg: GateConfig,
) -> None:
    """AI 质检 role —— 给每条成片打 ``release`` 标记（``auto`` / ``manual``）。

    **放行判据**（默认值在 ``[steps.gate]``，配置化；红线 5 放行条件定义权在人）：

    机械层（全过）+ 主观层（``verdict = pass_verdict``）才 ``auto``：

    1. 质检清单 verdict ∉ ``forbid_verdicts``（❌ 故障 / ❌ 孤组）
    2. 款号非空：match ``assignment.status == confirmed`` 且有 sku、非 ``no_match``
    3. 封面产物存在（``_packaged/<key><cover_suffix>``）
    4. 主观层：质检清单 verdict == ``pass_verdict``（✅ 自动放行）

    缺映射 / 缺清单 / 缺 match 结果 / 停线条目 ⇒ 一律 ``manual``（**不自动放行**），
    原因写进 ``release_reasons`` 供人核对。
    """
    # ① 组号映射：ledger key = <session>@<copy.start:.3f> ⇒ style_index（== match group_id）
    start_to_group: dict[str, int] = {}
    if copy_path.exists():
        try:
            copies = json.loads(copy_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            copies = []
        if isinstance(copies, list):
            for item in copies:
                if not isinstance(item, dict):
                    continue
                start = item.get("start")
                idx = item.get("style_index")
                if start is None or idx is None:
                    continue
                try:
                    start_to_group[f"{float(start):.3f}"] = int(idx)
                except (TypeError, ValueError):
                    continue

    # ② 质检清单 verdict（按组号）
    verdicts: dict[int, str] = {}
    checklist_path = recut_dir / "quality_checklist.json"
    if checklist_path.exists():
        try:
            checklist = json.loads(checklist_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            checklist = {}
        rows = checklist.get("checklist", []) if isinstance(checklist, dict) else []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            gid = row.get("group", row.get("group_id"))
            if gid is None:
                continue
            try:
                verdicts[int(gid)] = str(row.get("verdict", "") or "")
            except (TypeError, ValueError):
                continue

    # ③ match 归属（按组号）
    matches: dict[int, dict[str, Any]] = {}
    match_path = recut_dir / "match" / "match_result.json"
    if match_path.exists():
        try:
            match_payload = json.loads(match_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            match_payload = {}
        rows = match_payload.get("groups", []) if isinstance(match_payload, dict) else []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            gid = row.get("group_id")
            if gid is None:
                continue
            try:
                matches[int(gid)] = row
            except (TypeError, ValueError):
                continue

    for item in items:
        reasons: list[str] = []
        if item.stop_reason:
            reasons.append(f"停线：{item.stop_reason}")

        start_key = item.key.split("@", 1)[1] if "@" in item.key else ""
        group_id = start_to_group.get(start_key)
        if group_id is None:
            reasons.append("找不到对应组号（copy.json 缺失或不匹配）")

        verdict = verdicts.get(group_id) if group_id is not None else None
        if verdict is None:
            if gate_cfg.require_checklist:
                reasons.append("质检清单无该组条目")
        else:
            # 机械层①：硬淘汰档
            if verdict in tuple(gate_cfg.forbid_verdicts):
                reasons.append(f"质检硬淘汰：verdict={verdict}")

        # 机械层②：款号非空（match confirmed 且有 sku、非 no_match）
        if gate_cfg.require_sku:
            row = matches.get(group_id) if group_id is not None else None
            assignment = (row or {}).get("assignment") or {}
            sku = str((assignment or {}).get("sku", "") or "").strip()
            status = str((assignment or {}).get("status", "") or "")
            no_match = bool((row or {}).get("no_match", False))
            if row is None:
                reasons.append("match 无该组结果（款号未知）")
            elif status != "confirmed" or not sku or no_match:
                reasons.append(f"款号未确认（status={status or '无'}，no_match={no_match}）")

        # 机械层③：封面产物存在
        if gate_cfg.require_cover:
            cover = packaged_dir / f"{item.key}{cover_suffix}"
            if not cover.exists():
                reasons.append(f"缺封面产物（{cover.name}）")

        # 主观层：verdict == pass_verdict
        if verdict is not None and verdict != gate_cfg.pass_verdict:
            reasons.append(f"质检主观层未过：verdict={verdict}")

        item.release = "auto" if not reasons else "manual"
        item.release_reasons = reasons


#: 账本 scheduled_at 未带时区时的默认业务时区（+08:00，Asia/Shanghai）。
#: 口径对齐 ``reconcile_upload._BUSINESS_TZ``（各自解析是现状，未抽公共函数）。
_BUSINESS_TZ = timezone(timedelta(hours=8))


def _occupied_from_ledger(ledger: UploadLedger, now: datetime) -> list[datetime]:
    """读账本里「未来已预约」的 scheduled_at，作为排期要避开的 occupied。

    跨次排期避撞（ADR-018 决策 4 演进 2026-12-20）：排期若只认 --occupied 文件，
    昨天排的槽位今天新排会撞车。这里把账本里 scheduled_at > now 的记录汇总进来
    一起避开。

    解析口径**对齐 `reconcile_upload._is_scheduled_in_future`**（reconcile_upload.py:273）：
    - 空串 → 跳过；解析失败（格式脏）→ 跳过（不让一个脏字段卡整批）
    - `Z` 后缀 → `+00:00`
    - naive（无时区）→ 按 `+08:00`（Asia/Shanghai）解释

    ⚠️ 返回的 datetime 统一换算到 ``_BUSINESS_TZ`` —— ``assign_schedule_slots``
    按 ``(date, (hour, minute))`` 判重，带 ``Z`` 的记录若不换算会拿 UTC 的
    日期/时刻去比 +08:00 的槽位（避空）。
    ⚠️ **不过滤 status** —— 只要 scheduled_at 落在未来就避（保守安全）。
    """
    if now.tzinfo is None:
        # --now 传了无时区串时，按业务时区解释（与 naive scheduled_at 同口径）
        now = now.replace(tzinfo=_BUSINESS_TZ)
    out: list[datetime] = []
    for record in ledger.records:
        raw = (record.scheduled_at or "").strip()
        if not raw:
            continue
        try:
            when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=_BUSINESS_TZ)
        when = when.astimezone(_BUSINESS_TZ)
        if when > now:
            out.append(when)
    return out


def _load_occupied(path: Path | None) -> list[datetime]:
    """读「已占用的发布时间」清单。

    **多场批量用** —— 「每天最多 1 个」是**账号级**约束，多场各自排期时
    若都从 now 独立起排会撞车 ⇒ 把前面几场已排的槽位传进来避开。

    文件格式：JSON 数组，元素是 ISO 8601 时间串（如
    ``["2026-12-11T12:00:00+08:00", ...]``）。
    """
    if path is None:
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"已占用清单读取失败 —— {exc}") from exc
    if not isinstance(payload, list):
        raise ValueError("已占用清单根节点必须是数组")
    out: list[datetime] = []
    for item in payload:
        try:
            out.append(datetime.fromisoformat(str(item)))
        except ValueError as exc:
            raise ValueError(f"已占用清单里有非法时间串：{item!r}") from exc
    return out


def _parse_now(raw: str | None) -> datetime | None:
    """解析 ``--now``（ISO 8601）。**不给就返回 None** ⇒ 用当前时间。"""
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(
            f"--now 格式非法（要 ISO 8601，如 2026-12-09T09:00:00+08:00）：{raw}"
        ) from exc


def _collect_items(packaged_dir: Path, cfg: UploadConfig) -> list[PrepareItem]:
    """读 ``_packaged/*.json`` 元数据 → 填表载荷。

    **``title`` 空即停该条**（ADR-015 决策 4）—— **不编造文案**。
    """
    out: list[PrepareItem] = []
    for meta_path in sorted(packaged_dir.glob("*.json")):
        meta: MediaMeta | None = read_media_meta(meta_path)
        if meta is None:
            continue
        key = meta_path.stem
        item = PrepareItem(
            key=key,
            style_code=meta.style_code,
            payload={
                "title": meta.title,
                "description": meta.description,
                "hashtags": list(meta.hashtags),
            },
        )
        if not meta.title.strip():
            item.stop_reason = "title 为空 —— 文案未产出（环节 2.6），**不编造**"
        out.append(item)
    return out


def _raw_for(packaged_dir: Path, key: str, ledger: dict[str, Any]) -> Path | None:
    """找该条的开拍原片（``_raw/`` 下）。

    ⚠️ **优先用台账里记的 ``raw_clip_path``**（包装时记下的映射）——
    ``_raw/`` 里的文件名是开拍 artifact ID（``01_<id>.mp4``），**与台账 key 无关**。

    ⚠️ **回退必须无歧义**：``_raw/`` 里只有一个文件时可以安全回退；
    有多个文件时**按 mtime 取最新是错的** —— 那会把**别人的原片**配给这条，
    导致算错的幂等身份（**重复发布**不可逆）。
    ⇒ 多文件且无映射 ⇒ 返回 None（该条停线），**不猜**。
    """
    recorded = str(ledger.get(key, {}).get("raw_clip_path", "") or "")
    if recorded:
        # package.py 记的是「相对 cwd」的路径（如 data/output/...）；
        # 旧台账记的是迁移前路径（data/sessions/<sid>/clips/_packaged/...）——
        # 账本 append-only 不改写，读取侧按 ADR-060 映射解析。
        from liveclip.core.workspace import remap_legacy_path

        path = Path(recorded)
        if path.exists():
            return path
        remapped = remap_legacy_path(recorded)
        if remapped is not None and remapped.exists():
            return remapped
        legacy = packaged_dir.parent.parent.parent / recorded
        if legacy.exists():
            return legacy

    raw_dir = packaged_dir / "_raw"
    if not raw_dir.exists():
        return None
    files = sorted(raw_dir.glob("*.mp4"))
    if len(files) == 1:
        return files[0]
    return None


def _load_json(path: Path) -> dict[str, Any]:
    """读 JSON 文件。**不存在 / 解析失败返回空字典**（不是错误）。"""
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _load_upload_ledger(path: Path) -> UploadLedger:
    """读上传账本。**文件不存在 = 空账本**（还没发过）。"""
    if not path.exists():
        return UploadLedger()
    try:
        return UploadLedger.load(path)
    except (OSError, json.JSONDecodeError):
        return UploadLedger()


def _print_summary(payload: dict[str, Any], plan: object, report_path: Path) -> None:
    """打印批次清单与每条的停线判断。"""
    summary = payload["summary"]
    print(
        f"批次 {payload['session']} ｜ 账号 {payload['account']} ｜ "
        f"共 {summary['total']} 条，就绪 {summary['ready']}，停线 {summary['stopped']}"
    )
    print(f"  幂等闸门：待决策 {summary['warned']} 条，硬阻断 {summary['blocked']} 条")

    print("\n═══ 批次清单 ═══")
    for item in payload["items"]:
        mark = "✅" if not item["stop_reason"] else "⏹"
        release_tag = "🟢 已自动放行" if item.get("release") == "auto" else "🟡 需人看"
        print(f"  {mark} {item['key']}  款号 {item['style_code'] or '(空)'}  [{release_tag}]")
        if item["stop_reason"]:
            print(f"       停线原因：{item['stop_reason']}")
        else:
            payload_obj = item["payload"]
            if item.get("release") != "auto" and item.get("release_reasons"):
                print(f"       需人看原因：{'；'.join(item['release_reasons'])}")
            print(f"       标题：{payload_obj['title']}")
            print(f"       话题：{'、'.join(payload_obj['hashtags']) or '(无)'}")
            print(f"       原片 hash：{item['source_sha256'][:16]}…")
            if item.get("scheduled_at"):
                print(f"       计划发布：{item['scheduled_at']}")
            if item["published_sha256"]:
                print(f"       待发布 hash：{item['published_sha256'][:16]}…")
            if item["burn"]:
                burn = item["burn"]
                print(
                    f"       烧帧校验：时长 {burn['duration_before']:.3f}→"
                    f"{burn['duration_after']:.3f}s（Δ{burn['duration_delta']:+.3f}）"
                    f" 编码 {burn['video_codec']}"
                )

    print(f"\n报告已写入 {report_path}")
    if summary["stopped"]:
        print("⚠️ 有条目停线 —— **不要打开浏览器**，先处理停线原因。")


if __name__ == "__main__":
    raise SystemExit(main())
