"""步骤：快手切段（按静音 gap，产 ``prescreen.json`` 同契约；**ADR-062 决策 2**）。

**位置**（快手链路，opening_cut 之后、analyze 之前）::

    data/work/<unit_id>/segments/transcript.json     ← A-2a 转写（上游）
      │ ① 句时间戳换算到容器轴（有 ``<raw>.timeline.json`` 才换，与 analyze 一致）
      │ ② 静音 gap = ASR 句间静音 ≥ ``gap_seconds`` 断段（复用 gap.segments_from_gaps）
      │ ③ 产 prescreen.json 同契约（decision 全 kept，**不淘汰**）
      ▼
    data/work/<unit_id>/segments/prescreen.json      ← 本步骤产出（analyze 直接吃）

⚠️ 只切段不淘汰：短片段淘汰已由入口 gate + ``short_clip_gate`` 承担（ADR-062 决策 2）。
⚠️ 无 gap 的短回放 ⇒ 退化为**单段**（不强制切）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from liveclip.core.config import KuaishouSegmentConfig
from liveclip.core.errors import HardFailure
from liveclip.core.meta import read_unit_meta
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.kuaishou_segment import segment_by_silence
from liveclip.prescreen import Decision, PrescreenReport, PrescreenResult

__all__ = ["PRESCREEN_NAME", "run"]

#: 切段结果文件名（与 A-1 prescreen 同契约；analyze 只认这个文件名）
PRESCREEN_NAME = "prescreen.json"


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HardFailure(f"读取失败 {path}: {exc}") from exc


def _duration_seconds(ws: Workspace, transcript: dict[str, Any]) -> float:
    """视频总时长：raw meta → transcript.audio_duration_s → 句末时间。"""
    meta = read_unit_meta(ws.raw)
    if meta is not None and meta.duration_seconds > 0:
        return float(meta.duration_seconds)
    try:
        audio = float(transcript.get("audio_duration_s", 0.0) or 0.0)
    except (TypeError, ValueError):
        audio = 0.0
    if audio > 0:
        return audio
    ends: list[float] = []
    for row in transcript.get("sentences", []) or []:
        if isinstance(row, dict):
            try:
                ends.append(float(row.get("end", 0.0) or 0.0))
            except (TypeError, ValueError):
                continue
    return max(ends, default=0.0)


def _convert_rows(ws: Workspace, sentences: list[Any], report: ReportWriter) -> list[Any]:
    """句时间戳音频轴 → 容器轴（ADR-050 决策 3）；timeline 缺失 ⇒ 降级恒等 + 告警。"""
    from liveclip.timeline import load_timeline

    timeline = load_timeline(ws.raw / f"{ws.session_id}.mp4")
    if timeline is None:
        report.warning(
            "kuaishou_segment",
            "timeline",
            "缺少时间轴映射表（<raw>.timeline.json）—— 跳过音频轴→容器轴换算（降级恒等）",
        )
        return sentences
    out: list[Any] = []
    for row in sentences:
        if not isinstance(row, dict):
            out.append(row)
            continue
        try:
            start = float(row.get("start", 0.0) or 0.0)
            end = float(row.get("end", 0.0) or 0.0)
        except (TypeError, ValueError):
            out.append(row)
            continue
        out.append(
            {
                **row,
                "start": timeline.to_container_pts(start),
                "end": timeline.to_container_pts(end),
            }
        )
    return out


def run(ws: Workspace, cfg: KuaishouSegmentConfig, report: ReportWriter) -> StepOutcome:
    """按静音 gap 切段 → 写 ``segments/prescreen.json``（prescreen 同契约，全 kept）。"""
    if not cfg.enabled:
        report.warning("kuaishou_segment", ws.session_id, "切段步骤已关闭（enabled=false）—— 跳过")
        return StepOutcome(status="ok", exit_code=0, message="快手切段步骤已关闭")

    seg_dir = ws.segments
    transcript_path = seg_dir / "transcript.json"
    if not transcript_path.exists():
        raise HardFailure(f"缺少转写结果 {transcript_path}。请先跑 asr 步骤")
    transcript = _read_json(transcript_path)
    if not isinstance(transcript, dict):
        raise HardFailure(f"转写结果根节点不是对象：{transcript_path}")
    sentences = _convert_rows(ws, list(transcript.get("sentences", []) or []), report)
    duration = _duration_seconds(ws, transcript)
    if duration <= 0:
        raise HardFailure(f"无法确定回放时长（{transcript_path} 句末时间为空）")

    boundaries = segment_by_silence(
        sentences,
        total_duration=duration,
        min_gap_seconds=cfg.gap_seconds,
        min_segment_seconds=cfg.min_segment_seconds,
    )
    if not boundaries:
        raise HardFailure("按静音 gap 切段后没有任何段（句子为空？）")

    results: list[PrescreenResult] = []
    for b in boundaries:
        results.append(
            PrescreenResult(
                index=b.index,
                start=b.start,
                end=b.end,
                label=f"{b.start:.0f}-{b.end:.0f}",
                decision=Decision.KEPT,
                reasons=(),
                signals={
                    "duration": round(b.duration, 3),
                    "sentence_count": float(b.sentence_count),
                    "gap_before": round(b.gap_before, 3),
                },
            )
        )
    report_obj = PrescreenReport(
        results=tuple(results),
        source=f"{ws.session_id}:silence_gap",
        thresholds={
            "gap_seconds": float(cfg.gap_seconds),
            "min_segment_seconds": float(cfg.min_segment_seconds),
        },
    )
    out_path = seg_dir / PRESCREEN_NAME
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report_obj.to_json(), encoding="utf-8")

    for b in boundaries:
        report.success(
            "kuaishou_segment",
            f"seg{b.index:02d}",
            f"段 {b.index}：{b.start:.1f}-{b.end:.1f}s（{b.duration:.1f}s，{b.sentence_count} 句）"
            f"｜此前静音 {b.gap_before:.1f}s｜decision=kept（只切段不淘汰）",
            index=b.index,
            start=b.start,
            end=b.end,
            duration=round(b.duration, 3),
            sentence_count=b.sentence_count,
            gap_before=round(b.gap_before, 3),
        )
    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=(out_path,),
        message=(
            f"按静音 gap（≥ {cfg.gap_seconds:g}s）切段 → {len(boundaries)} 段，decision 全 kept"
            f"（留痕 {PRESCREEN_NAME}）"
        ),
    )
