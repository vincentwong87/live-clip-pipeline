"""步骤：款边界识别（spec 环节 2）。

**这是环节 2 的主流程步骤**：从回放里识别出款边界，产出切分计划。

调用方是人（ADR-006：编排由人用 shell ``&&`` 串），
所以本步骤只做一件事，失败就报清楚缺什么。

流程：

```
data/raw/<id>.mp4
  │ ① 测帧间运动量（gap.py，信号检测器层）
  ▼
  │ ② 检空档段（组合策略层）
  ▼
  │ ③ 空档两端即款边界（切分逻辑层，共用）
  ▼
segments/<id>/plan.json   ← 本步骤产出
```

**款号字段为空是正常的**（spec §3.3 环节 2）—— 匹配是后处理（ADR-007），
不阻塞本步骤。
"""

from __future__ import annotations

from pathlib import Path

from liveclip.core.config import SegmentConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.gap import Gap, GapDetectionError, detect_gaps, segments_from_gaps
from liveclip.segment import SegmentError, SegmentPlanBuilder, StyleSegment, save_plan

__all__ = ["run"]


def run(ws: Workspace, cfg: SegmentConfig, report: ReportWriter) -> StepOutcome:
    """识别款边界并落盘切分计划。

    :param ws: 落盘根
    :param cfg: 本步骤配置（阈值全在 config.toml）
    :param report: 报告写入器
    """
    replay_id = _replay_id(ws)
    source = ws.raw / f"{replay_id}.mp4"
    if not source.exists():
        raise HardFailure(
            f"缺少回放文件 {source}，请先跑 download 步骤"
        )

    total_duration = _duration_of(source)

    gaps = _detect(source, cfg)

    if not gaps:
        # 一个空档都没检出 = 一个边界都没识别出来。
        # 此时若把整场当成一段，会产出一条 60 分钟的假"款" —— 那是错的，
        # 不是"识别出一款"。spec §3.3 环节 2：整场识别不出任何款 → 硬失败。
        raise HardFailure(
            "整场识别不出任何款（spec §3.3 环节 2 硬失败）："
            f"未检出任何 ≥{cfg.gap_composite.min_gap_seconds}s 的空档段，"
            "即一个款边界都没识别出来。"
            f"检查 motion_threshold（当前 {cfg.gap_composite.motion_threshold}）是否过严，"
            "或该场直播是否全程有人出镜"
        )

    bounds = segments_from_gaps(
        gaps,
        total_duration=total_duration,
        min_style_seconds=cfg.min_style_seconds,
    )

    segments = tuple(
        StyleSegment(style_code="", start=start, end=end) for start, end in bounds
    )

    l1_metrics = _collect_l1(source, segments, report)

    builder = SegmentPlanBuilder(
        replay_id=replay_id,
        total_duration=total_duration,
        workspace_id=ws.tenant_id,
    )
    try:
        plan = builder.build(segments, l1_metrics=l1_metrics)
    except SegmentError as exc:
        raise HardFailure(f"切分结果校验失败: {exc}") from exc

    out_path = ws.segments / replay_id / "plan.json"
    save_plan(plan, out_path)

    for gap in gaps:
        report.success(
            "segment", f"{gap.start:.0f}-{gap.end:.0f}s",
            f"检出空档 {gap.duration:.1f}s（平均运动量 {gap.mean_motion:.3f}）",
            start=gap.start, end=gap.end, duration=gap.duration,
        )
    for warning in plan.warnings:
        report.warning("segment", "切分计划", warning)
    if plan.unmatched:
        report.warning(
            "segment", replay_id,
            f"共 {len(plan.unmatched)} 段缺口（空档期），已计入 unmatched",
            unmatched_count=len(plan.unmatched),
        )

    return StepOutcome(
        status="warn" if plan.warnings or plan.unmatched else "ok",
        exit_code=0,
        artifacts=(out_path,),
        message=(
            f"识别 {len(segments)} 段、缺口 {len(plan.unmatched)} 段；"
            f"款号待匹配步骤补齐"
        ),
    )


def _collect_l1(
    source: Path,
    segments: tuple[StyleSegment, ...],
    report: ReportWriter,
) -> dict[str, dict[str, object]]:
    """采集每段的 L1 视听代理指标。

    **只落原值，不算加权分、不做任何基于分数的取舍**（ADR-002 决策 1）。
    权重不进原值文件 —— 改权重时只需重算，不必重跑切分。

    采集失败不阻断：L1 是背景信息，不是硬判据。失败记警告即可。
    """
    from liveclip.l1 import L1Error, collect_l1_metrics
    from liveclip.segment import segment_key

    out: dict[str, dict[str, object]] = {}
    for index, segment in enumerate(segments, start=1):
        key = segment_key(index)
        try:
            metrics = collect_l1_metrics(
                source, start=segment.start, end=segment.end
            )
        except L1Error as exc:
            report.warning("segment", key, f"L1 指标采集失败（不阻断）: {exc}")
            continue
        out[key] = metrics.to_dict()
    return out


def _detect(source: Path, cfg: SegmentConfig) -> tuple[Gap, ...]:
    """跑空档检测。信号/策略/阈值全部来自 config。"""
    try:
        return detect_gaps(
            source,
            motion_threshold=cfg.gap_composite.motion_threshold,
            min_gap_seconds=cfg.gap_composite.min_gap_seconds,
            combine=cfg.gap_composite.combine,
            signals=cfg.gap_composite.signals,
            fps=cfg.gap_composite.sample_fps,
        )
    except GapDetectionError as exc:
        raise HardFailure(f"空档检测失败: {exc}") from exc


def _replay_id(ws: Workspace) -> str:
    """从 ``data/raw/`` 里唯一的 mp4 推出回放 ID。"""
    candidates = sorted(ws.raw.glob("*.mp4")) if ws.raw.exists() else []
    if not candidates:
        raise HardFailure(f"{ws.raw} 下没有回放文件，请先跑 download 步骤")
    if len(candidates) > 1:
        raise HardFailure(
            f"{ws.raw} 下有多个回放（{', '.join(p.name for p in candidates)}），"
            "请用 --replay 指定"
        )
    return candidates[0].stem


def _duration_of(source: Path) -> float:
    """取回放时长（秒）。"""
    from liveclip.core.probe import ProbeError, probe

    try:
        return probe(source).duration_seconds
    except ProbeError as exc:
        raise HardFailure(f"回放探测失败: {exc}") from exc
