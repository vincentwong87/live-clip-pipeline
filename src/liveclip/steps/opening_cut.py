"""步骤：快手「违禁句硬剪」规则引擎（**ADR-062 决策 3**，瘦身后只做「合规不漏」）。

**位置**（快手链路，asr 之后第一站）::

    data/work/<unit_id>/segments/transcript.json     ← A-2a 转写（上游）
      │ ① 短片段口径门（ADR-058 决策 5）：< min_video_seconds ⇒ 降级/淘汰，留痕
      │ ② 规则扫敏感词（「上车」「开价」「321」…）⇒ **违禁句区间**（硬剪、不漏）
      │ ③ 留痕：命中词 / 违禁句区间 落 opening_cut.json（不静默丢）
      ▼
    data/work/<unit_id>/segments/opening_cut.json    ← 本步骤留痕（hits + banned_intervals + 门）
    data/work/<unit_id>/segments/plan.json           ← 单段计划（start=0，end=总时长）

**不再做的事**（ADR-062 决策 3 取代）：
- ❌ **不再「最早命中后全剪」** —— 开价后回讲面料 / 做工的内容由 analyze 找 dense 保住；
- ❌ **不再按词表派生 dense 话题单元** —— 卖点单元由 analyze（词表粗筛 + LLM 精判）
  产出，``opening_cut`` 不写 ``analysis_llm.json``；合并口径见 ``steps/dense_merge.py``。

**``usable`` 判据（改动）**：只反映「违禁句硬剪已执行且留痕」——
短片段门不过 / 违禁句硬剪后剩余可用内容 < ``min_keep_seconds`` ⇒ ``usable=false``。
**不再**因为「dense 为空」判不可用（dense 由 analyze 产出）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from liveclip.core.config import OpeningCutConfig
from liveclip.core.errors import HardFailure
from liveclip.core.meta import read_unit_meta
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.opening_cut import (
    mask_hit_text,
    scan_banned_words,
    short_clip_gate,
)

__all__ = ["OPENING_CUT_NAME", "PLAN_NAME", "run"]

#: 违禁句硬剪留痕文件名（``segments/`` 下）
OPENING_CUT_NAME = "opening_cut.json"
#: 分段计划文件名（与 segment 步骤同契约；快手单段起点 0）
PLAN_NAME = "plan.json"


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HardFailure(f"读取失败 {path}: {exc}") from exc


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _duration_seconds(ws: Workspace, transcript: dict[str, Any]) -> float:
    """视频总时长：raw meta 的 duration_seconds → transcript.audio_duration_s → 句末时间。"""
    meta = read_unit_meta(ws.raw)
    if meta is not None and meta.duration_seconds > 0:
        return float(meta.duration_seconds)
    try:
        audio = float(transcript.get("audio_duration_s", 0.0) or 0.0)
    except (TypeError, ValueError):
        audio = 0.0
    if audio > 0:
        return audio
    ends = []
    for row in transcript.get("sentences", []) or []:
        if isinstance(row, dict):
            try:
                ends.append(float(row.get("end", 0.0) or 0.0))
            except (TypeError, ValueError):
                continue
    return max(ends, default=0.0)


def _sentences_on_container_axis(ws: Workspace, sentences: list[Any]) -> list[Any]:
    """时间轴换算（ADR-050 决策 3）：``<raw>.timeline.json`` 存在 ⇒ 句时间戳换到容器轴。

    与 analyze 的 ``convert_sentences`` 同口径（timeline 缺失 ⇒ 降级恒等，不阻断）。
    """
    from liveclip.timeline import load_timeline

    timeline = load_timeline(ws.raw / f"{ws.session_id}.mp4")
    if timeline is None:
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


def run(ws: Workspace, cfg: OpeningCutConfig, report: ReportWriter) -> StepOutcome:
    """跑「违禁句硬剪」规则扫描（只留痕违禁句区间，不再派生 dense）。"""
    if not cfg.enabled:
        report.warning("opening_cut", ws.session_id, "剪开价步骤已关闭（enabled=false）—— 跳过")
        return StepOutcome(status="ok", exit_code=0, message="剪开价步骤已关闭")

    seg_dir = ws.segments
    transcript_path = seg_dir / "transcript.json"
    if not transcript_path.exists():
        raise HardFailure(f"缺少转写结果 {transcript_path}。请先跑 asr 步骤")
    transcript = _read_json(transcript_path)
    if not isinstance(transcript, dict):
        raise HardFailure(f"转写结果根节点不是对象：{transcript_path}")
    sentences = transcript.get("sentences", []) or []
    duration = _duration_seconds(ws, transcript)

    # ── ① 短片段口径门（ADR-058 决策 5）──────────────────────────────
    gate = short_clip_gate(duration, min_video_seconds=cfg.min_video_seconds)
    record: dict[str, Any] = {
        "unit_id": ws.session_id,
        "platform": ws.platform or "kuaishou",
        "duration_seconds": round(duration, 3),
        "banned_words": list(cfg.banned_words),
        "usable": True,
        "gate": {"short_clip": gate},
        "hits": [],
        "banned_intervals": [],
        "banned_seconds": 0.0,
        "kept_seconds": round(duration, 3),
        "scan": {
            "mode": "hard_cut_banned_sentences",
            "sentence_count": len(sentences),
            "banned_sentence_count": 0,
        },
    }
    if gate["decision"] != "pass":
        record["usable"] = False
        record["skip_reason"] = str(gate["reason"])
        _write_json(seg_dir / OPENING_CUT_NAME, record)
        report.warning(
            "opening_cut",
            ws.session_id,
            f"短片段降级/淘汰：{gate['reason']} —— 已留痕 {OPENING_CUT_NAME}，不出片",
            duration_seconds=duration,
            min_video_seconds=cfg.min_video_seconds,
        )
        return StepOutcome(
            status="ok",
            exit_code=0,
            artifacts=(seg_dir / OPENING_CUT_NAME,),
            message=f"短片段淘汰（{duration:.0f}s < {cfg.min_video_seconds:g}s）—— 已留痕，不出片",
        )

    # ── ② 规则扫敏感词 → 违禁句区间（不再「最早命中后全剪」）──────────
    axis_sentences = _sentences_on_container_axis(ws, list(sentences))
    cut = scan_banned_words(axis_sentences, cfg.banned_words)
    banned_seconds = round(cut.banned_seconds, 3)
    kept_seconds = round(max(0.0, duration - banned_seconds), 3)
    record["hits"] = [
        {
            "sentence_index": hit.sentence_index,
            "start": round(hit.start, 3),
            "end": round(hit.end, 3),
            "word": hit.word,
            "text": mask_hit_text(hit.text),
        }
        for hit in cut.hits
    ]
    record["banned_intervals"] = [
        {
            "sentence_index": iv.sentence_index,
            "start": round(iv.start, 3),
            "end": round(iv.end, 3),
            "words": list(iv.words),
            "text": mask_hit_text(iv.text),
        }
        for iv in cut.intervals
    ]
    record["banned_seconds"] = banned_seconds
    record["kept_seconds"] = kept_seconds
    record["scan"] = {
        "mode": "hard_cut_banned_sentences",
        "sentence_count": len(sentences),
        "banned_sentence_count": len(cut.intervals),
    }

    if cut.triggered:
        for position, hit in enumerate(cut.hits, start=1):
            report.warning(
                "opening_cut",
                f"hit_{position}",
                f"命中开价敏感词「{hit.word}」@ {hit.start:.1f}s（句 {hit.sentence_index}）"
                f" → 该句整句硬剪 [{hit.start:.1f}, {hit.end:.1f}]s（**不牵连其后内容**）",
                word=hit.word,
                sentence_index=hit.sentence_index,
                hit_start=round(hit.start, 3),
                hit_end=round(hit.end, 3),
            )
        report.warning(
            "opening_cut",
            "banned_intervals",
            f"违禁句 {len(cut.intervals)} 句 / {banned_seconds:.1f}s 硬剪"
            f"（留痕 {OPENING_CUT_NAME}）；开价后内容归 analyze 划边界",
            banned_sentences=len(cut.intervals),
            banned_seconds=banned_seconds,
        )
    else:
        report.success("opening_cut", ws.session_id, "未命中开价敏感词 —— 无违禁句区间")

    # ── ③ 违禁句硬剪后剩余可用内容不足 ⇒ 不出片（留痕，不猜）─────────
    if kept_seconds < cfg.min_keep_seconds:
        record["usable"] = False
        record["skip_reason"] = (
            f"违禁句硬剪后剩余可用内容不足：{kept_seconds:.1f}s < 下限 "
            f"{cfg.min_keep_seconds:g}s，无可用内容"
        )
        _write_json(seg_dir / OPENING_CUT_NAME, record)
        report.warning("opening_cut", ws.session_id, record["skip_reason"])
        return StepOutcome(
            status="ok",
            exit_code=0,
            artifacts=(seg_dir / OPENING_CUT_NAME,),
            message=f"硬剪后无可用内容（剩 {kept_seconds:.1f}s）—— 已留痕，不出片",
        )

    # ── ④ 落盘留痕 + 单段 plan.json（start=0；end=总时长）─────────────
    _write_json(seg_dir / OPENING_CUT_NAME, record)
    plan = {
        "ledger": {
            "replay_id": ws.source_id,
            "total_duration": round(duration, 3),
            "workspace_id": ws.tenant_id,
            "segments": [
                {
                    "style_code": "",
                    "start": 0.0,
                    "end": round(duration, 3),
                    "duration": round(duration, 3),
                    "title": "",
                }
            ],
        },
        "unmatched": [],
        "warnings": [],
        "l1_metrics": {},
    }
    _write_json(seg_dir / PLAN_NAME, plan)

    report.success(
        "opening_cut",
        ws.session_id,
        f"违禁句硬剪：命中 {len(cut.hits)} 条 / {len(cut.intervals)} 句"
        f"（硬剪 {banned_seconds:.1f}s，剩 {kept_seconds:.1f}s）｜usable=true 已留痕",
        hits=len(cut.hits),
        banned_sentences=len(cut.intervals),
        banned_seconds=banned_seconds,
        kept_seconds=kept_seconds,
    )
    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=(seg_dir / OPENING_CUT_NAME, seg_dir / PLAN_NAME),
        message=(
            f"违禁句硬剪 {len(cut.intervals)} 句 / {banned_seconds:.1f}s（命中 {len(cut.hits)} 条）"
            f"｜剩 {kept_seconds:.1f}s"
        ),
    )
