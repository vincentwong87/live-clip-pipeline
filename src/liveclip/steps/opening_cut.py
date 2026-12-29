"""步骤：快手「剪开价」规则引擎（ADR-061 决策 1 + ADR-058 决策 4/5/6，3.0 包 B）。

**位置**（快手链路，替代 TikTok 的「A-2b 分析 → dense 找商品段」）::

    data/work/<unit_id>/segments/transcript.json     ← A-2a 转写（上游）
      │ ① 短片段口径门（ADR-058 决策 5）：< min_video_seconds ⇒ 降级/淘汰，留痕
      │ ② 规则扫敏感词（「上车」「开价」「321」…）⇒ 命中句起点之后整段剪掉
      │ ③ 留痕：命中词 / 剪掉区间 落 opening_cut.json（不静默丢）
      │ ④ 剪后区间按句派生话题单元（卖点词 = STD-005 词表命中，零 LLM）
      ▼
    data/work/<unit_id>/segments/opening_cut.json    ← 本步骤留痕（命中 + 剪点 + 门）
    data/work/<unit_id>/segments/analysis_llm.json   ← 话题单元（同 A-2b 契约，供 subcopy/scoring/trim15）
    data/work/<unit_id>/segments/plan.json           ← 单段计划（start=0，段号 1）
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
from liveclip.glossary import (
    load_carrier_words,
    load_strong_selling_points,
    load_weak_selling_points,
)
from liveclip.opening_cut import (
    build_dense_ranges,
    mask_hit_text,
    scan_banned_words,
    short_clip_gate,
)

__all__ = ["OPENING_CUT_NAME", "run"]

#: 剪开价留痕文件名（``segments/`` 下）
OPENING_CUT_NAME = "opening_cut.json"
#: 分析结果文件名（与 A-2b 同契约；subcopy/scoring/trim15 只认这个文件名）
ANALYSIS_NAME = "analysis_llm.json"
#: 分段计划文件名（与 segment 步骤同契约；单段起点 0）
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


def run(ws: Workspace, cfg: OpeningCutConfig, report: ReportWriter) -> StepOutcome:
    """跑剪开价规则引擎 + 派生话题单元。"""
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
        "cut": {
            "triggered": False,
            "first_hit_sentence": None,
            "cut_from": round(duration, 3),
            "cut_to": round(duration, 3),
            "removed_seconds": 0.0,
        },
        "kept_range": [0.0, round(duration, 3)],
        "units": {"count": 0, "selling_point_lexicon": []},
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

    # ── ② 规则扫敏感词 ──────────────────────────────────────────────
    cut = scan_banned_words(sentences, cfg.banned_words)
    if cut.triggered:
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
        record["cut"] = {
            "triggered": True,
            "first_hit_sentence": cut.first_hit_sentence,
            "cut_from": round(cut.cut_from, 3),
            "cut_to": round(cut.duration, 3),
            "removed_seconds": round(cut.removed_seconds, 3),
        }
        record["kept_range"] = [0.0, round(cut.cut_from, 3)]
        for position, hit in enumerate(cut.hits, start=1):
            report.warning(
                "opening_cut",
                f"hit_{position}",
                f"命中开价敏感词「{hit.word}」@ {hit.start:.1f}s（句 {hit.sentence_index}）"
                f"→ 其后片段剪掉 [{cut.cut_from:.1f}, {cut.duration:.1f}]s",
                word=hit.word,
                sentence_index=hit.sentence_index,
                hit_start=round(hit.start, 3),
                cut_from=round(cut.cut_from, 3),
                cut_to=round(cut.duration, 3),
            )
    else:
        report.success("opening_cut", ws.session_id, "未命中开价敏感词 —— 整条保留")

    # ── ③ 剪后剩余不足 ⇒ 不出片（留痕，不猜）─────────────────────────
    if cut.cut_from < cfg.min_keep_seconds:
        record["usable"] = False
        record["skip_reason"] = (
            f"开价命中过早：剪点 {cut.cut_from:.1f}s < 剩余下限 {cfg.min_keep_seconds:g}s，无可用内容"
        )
        _write_json(seg_dir / OPENING_CUT_NAME, record)
        report.warning("opening_cut", ws.session_id, record["skip_reason"])
        return StepOutcome(
            status="ok",
            exit_code=0,
            artifacts=(seg_dir / OPENING_CUT_NAME,),
            message=f"剪后无可用内容（剪点 {cut.cut_from:.1f}s）—— 已留痕，不出片",
        )

    # ── ④ 派生话题单元（卖点词 = STD-005 词表命中）────────────────────
    lexicon = (
        list(load_strong_selling_points())
        + list(load_weak_selling_points())
        + list(load_carrier_words())
    )
    dense_ranges = build_dense_ranges(sentences, kept_end=cut.cut_from, lexicon=lexicon)
    record["units"] = {
        "count": len(dense_ranges),
        "selling_point_lexicon": "STD-005 strong+weak+carrier",
        "selling_point_lexicon_size": len(lexicon),
    }

    if not dense_ranges:
        record["usable"] = False
        record["skip_reason"] = "剪后区间内无任何卖点词命中 —— 派生不出话题单元（不出片，不猜）"
        _write_json(seg_dir / OPENING_CUT_NAME, record)
        report.warning("opening_cut", ws.session_id, record["skip_reason"])
        return StepOutcome(
            status="ok",
            exit_code=0,
            artifacts=(seg_dir / OPENING_CUT_NAME,),
            message="剪后区间无卖点词命中 —— 已留痕，不出片",
        )

    _write_json(seg_dir / OPENING_CUT_NAME, record)
    analysis = {
        "source": "kuaishou-opening-cut",
        "model": "rule:STD-005-lexicon",
        "segments": [{"segment_id": 1, "dense_ranges": dense_ranges}],
    }
    _write_json(seg_dir / ANALYSIS_NAME, analysis)
    plan = {
        "ledger": {
            "replay_id": ws.source_id,
            "total_duration": round(duration, 3),
            "workspace_id": ws.tenant_id,
            "segments": [
                {
                    "style_code": "",
                    "start": 0.0,
                    "end": round(cut.cut_from, 3),
                    "duration": round(cut.cut_from, 3),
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
        f"剪开价：命中 {len(cut.hits)} 条（首个 @ {cut.cut_from:.1f}s，剪掉 "
        f"{cut.removed_seconds:.1f}s）｜派生 {len(dense_ranges)} 个话题单元",
        hits=len(cut.hits),
        cut_from=round(cut.cut_from, 3),
        removed_seconds=round(cut.removed_seconds, 3),
        unit_count=len(dense_ranges),
    )
    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=(
            seg_dir / OPENING_CUT_NAME,
            seg_dir / ANALYSIS_NAME,
            seg_dir / PLAN_NAME,
        ),
        message=(
            f"剪开价命中 {len(cut.hits)} 条 → 剪掉 [{cut.cut_from:.1f}, {cut.duration:.1f}]s；"
            f"派生 {len(dense_ranges)} 个话题单元"
        ),
    )
