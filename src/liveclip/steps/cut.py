"""步骤：切片落盘（spec 环节 2 收尾，plan §6.3）。

按 ``segments/<id>/plan.json`` 的起止精确切，落三种位置（plan §6.3）：

| 情况 | 落点 |
|---|---|
| 已确认款 | ``clips/<id>/<sku>/`` |
| 待确认（只有候选、无确定款） | ``clips/<id>/_pending/<起>-<止>/`` |
| 缺口（空档期） | ``unmatched/<id>/`` |

**这是主流程终点 —— 到这一步就该能出可用切片，款号字段为空**（plan §6.3）。

**目录即状态机**（spec §2.4、STD-003 §1）：目录位置就是状态，不另存状态字段。

**局部失败不阻断全局**（spec §3.2）：单段切失败 → 进 ``failed/``、
报告里显式列出，其余段照常切完。
"""

from __future__ import annotations

from pathlib import Path

from liveclip.core.config import CutConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.segment import SegmentError, load_plan

__all__ = ["run"]


def run(ws: Workspace, cfg: CutConfig, report: ReportWriter) -> StepOutcome:
    """按切分计划切片落盘。

    :param ws: 落盘根
    :param cfg: 本步骤配置
    :param report: 报告写入器
    """
    replay_id = _replay_id(ws)
    source = ws.raw / f"{replay_id}.mp4"
    if not source.exists():
        raise HardFailure(f"缺少回放文件 {source}，请先跑 download 步骤")

    plan_path = ws.segments / replay_id / "plan.json"
    if not plan_path.exists():
        raise HardFailure(f"缺少切分计划 {plan_path}，请先跑 segment 步骤")

    try:
        plan = load_plan(plan_path)
    except SegmentError as exc:
        raise HardFailure(f"切分计划读取失败: {exc}") from exc

    from liveclip.cut import CutError, cut_clip

    artifacts: list[Path] = []
    failed = 0

    # ── 1. 已确认款 → clips/<id>/<sku>/ ──────────────────────────────────
    for index, segment in enumerate(plan.ledger.segments, start=1):
        label = segment.style_code or f"{segment.start:.0f}-{segment.end:.0f}"
        if segment.style_code:
            dest_dir = ws.clips / replay_id / segment.style_code
        else:
            # 待确认：只有候选、无确定款（ADR-008 决策 3）
            dest_dir = ws.clips / replay_id / "_pending" / label

        try:
            result = cut_clip(
                source,
                dest_dir,
                start=segment.start,
                end=segment.end,
                filename=f"clip_{index:02d}",
                reencode=cfg.reencode,
                preset=cfg.preset,
                crf=cfg.crf,
                audio_codec=cfg.audio_codec,
            )
        except CutError as exc:
            failed += 1
            report.local_failure("cut", label, f"切片失败: {exc}")
            continue

        artifacts.append(result.path)
        report.success(
            "cut",
            label,
            f"切出 {result.duration:.1f}s（{result.bytes // 1024}KB）",
            path=str(result.path),
            start=segment.start,
            end=segment.end,
        )

    # ── 2. 缺口（空档期）→ unmatched/<id>/ ─────────────────────────────────
    for start, end in plan.unmatched:
        label = f"{start:.0f}-{end:.0f}"
        dest_dir = ws.unmatched / replay_id / label
        try:
            result = cut_clip(
                source,
                dest_dir,
                start=start,
                end=end,
                filename="gap",
                reencode=cfg.reencode,
                preset=cfg.preset,
                crf=cfg.crf,
                audio_codec=cfg.audio_codec,
            )
        except CutError as exc:
            failed += 1
            report.local_failure("cut", f"缺口 {label}", f"切片失败: {exc}")
            continue

        artifacts.append(result.path)
        report.success(
            "cut",
            f"缺口 {label}",
            f"切出缺口 {result.duration:.1f}s",
            path=str(result.path),
        )

    total = len(plan.ledger.segments) + len(plan.unmatched)
    if failed:
        return StepOutcome(
            status="warn",
            exit_code=0,
            artifacts=tuple(artifacts),
            message=f"切出 {len(artifacts)}/{total} 段，{failed} 段失败（已列入报告）",
        )

    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=tuple(artifacts),
        message=f"切出 {len(artifacts)} 段（款 {len(plan.ledger.segments)} + 缺口 {len(plan.unmatched)}）",
    )


def _replay_id(ws: Workspace) -> str:
    """从 ``segments/`` 下唯一的计划目录推出回放 ID。"""
    candidates = sorted(ws.segments.glob("*/plan.json")) if ws.segments.exists() else []
    if not candidates:
        raise HardFailure(f"{ws.segments} 下没有切分计划，请先跑 segment 步骤")
    if len(candidates) > 1:
        raise HardFailure(
            f"{ws.segments} 下有多个切分计划（{', '.join(p.parent.name for p in candidates)}），"
            "请用 --replay 指定"
        )
    return candidates[0].parent.name
