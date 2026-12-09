"""步骤：款账本（plan §6.6 / spec §3.7 重复款）。

**重复款不阻断，只提醒**（spec §3.7）—— 跨场重复是常态（好卖的款会反复讲），
把它当错误拦掉是过度设计；真正要避免的是"我不知道它剪过了，糊里糊涂又发一条"。

**两条提醒判据**（spec §3.7，阈值进 config）：

| 判据 | 阈值 | 强度 |
|---|---|---|
| 累计出片数 | 同款 ≥ ``min_clip_count`` | 提醒 |
| 时间间隔 | 距上次上传 < ``min_gap_days`` | **强提醒**：须在「延后 / 换片段 / 跳过」中选一个 |

**账本必须单独落盘**（spec §4.1）：它记的是**跨场累积**的事实，
平台与飞书都再生不出来；丢了就会重复出片。而"数据不备份"只覆盖可再生的数据。

**append-only，零自动重试**（spec §3.4）：写操作只追加，不改写既有条目。

**P-7 的幂等语义未改**（上传幂等改「强提醒 + 用户选择」尚未授权改测试断言，
见台账 P-7a）—— 本步骤只管**出片记录**与**重复提醒**，不上传、不判断能否上传。
"""

from __future__ import annotations

from liveclip.core.config import LedgerConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace

__all__ = ["run"]


def run(ws: Workspace, cfg: LedgerConfig, report: ReportWriter) -> StepOutcome:
    """记录出片 + 检查重复款提醒。

    :param ws: 落盘根
    :param cfg: 本步骤配置
    :param report: 报告写入器
    """
    from liveclip.ledger import (
        ClipRecord,
        LedgerPaths,
        append_jsonl,
        clip_records,
        duplicate_alerts,
        upload_records,
    )

    replay_id = _replay_id(ws)
    plan_path = ws.segments / replay_id / "plan.json"
    if not plan_path.exists():
        raise HardFailure(f"缺少切分计划 {plan_path}，请先跑 segment 步骤")

    from liveclip.segment import SegmentError, load_plan

    try:
        plan = load_plan(plan_path)
    except SegmentError as exc:
        raise HardFailure(f"切分计划读取失败: {exc}") from exc

    paths = LedgerPaths(root=ws.ledger, workspace_id=ws.tenant_id)

    existing = clip_records(paths.clips)
    uploads = upload_records(paths.uploads)

    from datetime import UTC, datetime

    now = datetime.now(UTC).isoformat(timespec="seconds")

    # ── 1. 记录出片（append-only）─────────────────────────────────────────
    recorded = 0
    for segment in plan.ledger.segments:
        if not segment.has_style_code:
            continue  # 未归属的段不记进款账本（没款号就无从去重）
        record = ClipRecord(
            sku=segment.style_code,
            clip_sha256=_clip_hash(ws, replay_id, segment),
            replay_id=replay_id,
            created_at=now,
            workspace_id=ws.tenant_id,
        )
        if any(r.key == record.key for r in existing):
            continue  # 幂等：同款同 hash 已记过
        append_jsonl(paths.clips, record.to_dict())
        existing.append(record)
        recorded += 1

    # ── 2. 重复款提醒（**不阻断**）────────────────────────────────────────
    alerts = 0
    strong_alerts = 0
    for segment in plan.ledger.segments:
        if not segment.has_style_code:
            continue
        alert = duplicate_alerts(
            sku=segment.style_code,
            clips=existing,
            uploads=uploads,
            min_clip_count=cfg.min_clip_count,
            min_gap_days=cfg.min_gap_days,
            now=now,
        )
        if alert is None:
            continue
        alerts += 1
        if alert.strong:
            strong_alerts += 1
            report.warning(
                "ledger", segment.style_code,
                f"强提醒：距上次上传仅 {alert.days_since_upload:.1f} 天"
                f"（< {cfg.min_gap_days} 天），须在「延后 / 换片段 / 跳过」中选一个",
                clip_count=alert.clip_count,
                days_since_upload=alert.days_since_upload,
            )
        else:
            report.warning(
                "ledger", segment.style_code,
                f"该款已剪过 {alert.clip_count} 次（≥ {cfg.min_clip_count}），由你决定是否继续",
                clip_count=alert.clip_count,
            )

    return StepOutcome(
        status="warn" if alerts else "ok",
        exit_code=0,
        artifacts=(paths.clips,),
        message=(
            f"记录出片 {recorded} 条；重复款提醒 {alerts} 条"
            f"（强提醒 {strong_alerts}）"
        ),
    )


def _clip_hash(ws: Workspace, replay_id: str, segment: object) -> str:
    """算成片内容的 hash（出片账本的幂等键之一）。

    **按内容算，不按文件名** —— 重跑改了文件名但内容没变时，
    不该被当成新的一条。
    """
    import hashlib

    start = getattr(segment, "start", 0.0)
    end = getattr(segment, "end", 0.0)
    sku = getattr(segment, "style_code", "")
    label = f"{start:.3f}-{end:.3f}"
    sku_dir = sku.replace("/", "_").replace("\\", "_")
    path = ws.clips / replay_id / sku_dir / f"clip_{label}.mp4"
    if not path.exists():
        # 目录名用的是 <起>-<止>，文件名用的是 clip_NN —— 兜底按目录找
        candidate_dir = ws.clips / replay_id / sku_dir
        if candidate_dir.is_dir():
            files = sorted(candidate_dir.glob("*.mp4"))
            if files:
                path = files[0]
    if path.exists():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    # 切片还没产出时退化为位置标识 —— 幂等性弱一些，但不会写重复条目
    return hashlib.sha256(f"{replay_id}:{sku}:{label}".encode()).hexdigest()


def _replay_id(ws: Workspace) -> str:
    candidates = sorted(ws.segments.glob("*/plan.json")) if ws.segments.exists() else []
    if not candidates:
        raise HardFailure(f"{ws.segments} 下没有切分计划，请先跑 segment 步骤")
    if len(candidates) > 1:
        raise HardFailure(
            f"{ws.segments} 下有多个切分计划（{', '.join(p.parent.name for p in candidates)}）"
        )
    return candidates[0].parent.name
