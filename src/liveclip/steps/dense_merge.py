"""步骤：快手 dense 合并 —— ``dense_ranges`` 减 违禁句区间（**ADR-062 决策 3**）。

**位置**（快手链路，analyze 之后、下游 subcopy/scoring/trim15 之前）::

    segments/analysis_llm.json     ← analyze（LLM 找的 dense，**相对段起点秒**）
    segments/prescreen.json        ← kuaishou_segment（段起点绝对秒）
    segments/opening_cut.json      ← opening_cut（违禁句区间，全场绝对秒）
      │ ① 逐段还原：全场绝对秒 = 段起点 + dense 相对秒（段起点来自 prescreen.json）
      │ ② 规则优先：dense **减** 违禁句区间（碎片 < min_piece_seconds 丢弃）
      │ ③ 留痕：每段 dense 的 kept / trimmed / dropped 逐条写 trace（**不静默丢**）
      ▼
    segments/dense_final.json      ← 合并产物（下游权威源，见下「契约」）

**dense_final.json 契约**（⚠️ 与 ``analysis_llm.json`` 同形，下游零改解析）::

    {
      "source": "kuaishou-dense-merge",
      "model": "rule:dense-minus-banned",
      "thresholds": {"min_piece_seconds": 0.5},
      "banned_intervals": [{"start", "end", "words", "sentence_index", "text"}],
      "summary": {"dense_in", "dense_out", "trimmed", "dropped", "kept", "removed_seconds"},
      "segments": [{"segment_id": 1, "dense_ranges": [{"start", "end", "selling_points"}]}],
      "trace": [{"original": {...}, "action": "kept|trimmed|dropped",
                 "kept_pieces": [[s, e]], "cut_away": [[s, e]]}]
    }

- **时间轴口径 = 全场绝对秒**（analyze 的 dense 已含容器轴换算；opening_cut 同样换算）。
- 为让既有 ``parse_dense_units``（``base + rel``）直接用：产物只写**一个伪段
  ``segment_id=1``**，其 dense 存「相对段起点秒」—— 而 ``plan.json`` 的单段起点
  恒为 0.0（opening_cut 写）⇒ 相对 == 绝对。merge 步骤会断言 plan 段 1 起点为 0。
- 下游读源：``dense_merge.dense_source_path(seg_dir)`` —— 有 ``dense_final.json``
  就读它（快手），否则退回 ``analysis_llm.json``（TikTok 行为不变）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from liveclip.core.config import DenseMergeConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.dense_merge import (
    ANALYSIS_NAME,
    DENSE_FINAL_NAME,
    dense_ranges_minus_banned,
)
from liveclip.opening_cut import OpeningCutError, ensure_opening_cut_applied

__all__ = ["run"]


def _read_json(path: Path, hint: str) -> Any:
    if not path.exists():
        raise HardFailure(f"缺少 {path}。{hint}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HardFailure(f"读取失败 {path}: {exc}") from exc


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(ws: Workspace, cfg: DenseMergeConfig, report: ReportWriter) -> StepOutcome:
    """dense 减违禁句 → ``dense_final.json``（含 trace 留痕）。"""
    if not cfg.enabled:
        report.warning("dense_merge", ws.session_id, "dense 合并步骤已关闭（enabled=false）—— 跳过")
        return StepOutcome(status="ok", exit_code=0, message="dense 合并步骤已关闭")

    seg_dir = ws.segments
    # ⓪ 快手必走剪开价（ADR-061 决策 1 合规职责保留）：违禁句硬剪留痕必须存在且 usable
    try:
        opening = ensure_opening_cut_applied(ws.work_dir)
    except OpeningCutError as exc:
        raise HardFailure(str(exc)) from exc

    analysis_path = seg_dir / ANALYSIS_NAME
    prescreen_path = seg_dir / "prescreen.json"
    plan_path = seg_dir / "plan.json"
    analysis = _read_json(analysis_path, "请先跑 analyze 步骤")
    prescreen = _read_json(prescreen_path, "请先跑 kuaishou_segment 步骤（analyze 的上游）")
    plan = _read_json(plan_path, "请先跑 opening_cut 步骤（写单段 plan.json）")

    # ⚠️ 契约前提：plan 段 1 起点 = 0.0（伪段 segment_id=1 的 base；相对秒 == 绝对秒）
    try:
        first_start = float(plan["ledger"]["segments"][0]["start"])
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise HardFailure(f"plan.json 结构不完整（缺 ledger.segments[0].start）：{exc}") from exc
    if abs(first_start) > 1e-6:
        raise HardFailure(
            f"plan.json 段 1 起点不是 0.0（{first_start}）—— dense_final 按绝对秒写单伪段，"
            "起点必须 0.0（opening_cut 产出的单段计划）"
        )

    starts: dict[int, float] = {}
    for row in prescreen.get("segments", []) or []:
        if not isinstance(row, dict):
            continue
        try:
            starts[int(row.get("index", 0) or 0)] = float(row.get("start", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue

    banned: list[tuple[float, float]] = []
    for iv in opening.get("banned_intervals", []) or []:
        if not isinstance(iv, dict):
            continue
        try:
            banned.append((float(iv.get("start", 0.0) or 0.0), float(iv.get("end", 0.0) or 0.0)))
        except (TypeError, ValueError):
            continue

    dense_abs: list[dict[str, Any]] = []
    for row in analysis.get("segments", []) or []:
        if not isinstance(row, dict):
            continue
        try:
            seg_id = int(row.get("segment_id", 0) or 0)
        except (TypeError, ValueError):
            continue
        base = float(starts.get(seg_id, 0.0) or 0.0)
        for dense in row.get("dense_ranges", []) or []:
            if not isinstance(dense, dict):
                continue
            try:
                rel_start = float(dense.get("start", 0.0) or 0.0)
                rel_end = float(dense.get("end", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if rel_end <= rel_start:
                continue
            points = dense.get("selling_points") or []
            if isinstance(points, str):
                points = [points]
            dense_abs.append(
                {
                    "start": round(base + rel_start, 3),
                    "end": round(base + rel_end, 3),
                    "selling_points": [str(p) for p in points],
                }
            )

    kept, trace = dense_ranges_minus_banned(
        dense_abs, banned, min_piece_seconds=cfg.min_piece_seconds
    )
    dropped = sum(1 for t in trace if t["action"] == "dropped")
    trimmed = sum(1 for t in trace if t["action"] == "trimmed")
    kept_cnt = sum(1 for t in trace if t["action"] == "kept")
    removed_seconds = round(
        sum(float(e) - float(s) for t in trace for s, e in t.get("cut_away", [])), 3
    )

    payload: dict[str, Any] = {
        "source": "kuaishou-dense-merge",
        "model": "rule:dense-minus-banned",
        "thresholds": {"min_piece_seconds": float(cfg.min_piece_seconds)},
        "input": {
            "analysis": ANALYSIS_NAME,
            "prescreen": "prescreen.json",
            "opening_cut": "opening_cut.json",
            "segment_starts": {str(k): v for k, v in sorted(starts.items())},
        },
        "banned_intervals": [
            {
                k: v
                for k, v in iv.items()
                if k in ("sentence_index", "start", "end", "words", "text")
            }
            for iv in (opening.get("banned_intervals", []) or [])
            if isinstance(iv, dict)
        ],
        "summary": {
            "dense_in": len(trace),
            "dense_out": len(kept),
            "kept": kept_cnt,
            "trimmed": trimmed,
            "dropped": dropped,
            "removed_seconds": removed_seconds,
        },
        "segments": [{"segment_id": 1, "dense_ranges": kept}],
        "trace": trace,
    }
    out_path = seg_dir / DENSE_FINAL_NAME
    _write_json(out_path, payload)

    for item in trace:
        if item["action"] == "kept":
            continue
        orig = item["original"]
        report.warning(
            "dense_merge",
            f"dense_{orig['start']:.1f}",
            f"dense [{orig['start']:.1f}, {orig['end']:.1f}]s 与违禁句重叠 → "
            f"{'整段丢弃' if item['action'] == 'dropped' else '剪掉重叠部分'}"
            f"（被剪 {item['cut_away']}，保留 {item['kept_pieces']}）",
            action=item["action"],
            cut_away=item["cut_away"],
            kept_pieces=item["kept_pieces"],
        )
    if not kept:
        report.warning(
            "dense_merge",
            ws.session_id,
            f"合并后 dense 为空（输入 {len(dense_abs)} 段，全部被违禁句剪掉/丢弃）—— "
            f"下游无内容可剪，已留痕 {DENSE_FINAL_NAME}",
            dense_in=len(dense_abs),
            dropped=dropped,
        )
        return StepOutcome(
            status="warn",
            exit_code=0,
            artifacts=(out_path,),
            message=f"dense 合并后为空（in={len(dense_abs)}，dropped={dropped}）—— 已留痕",
        )
    report.success(
        "dense_merge",
        ws.session_id,
        f"dense 减违禁句：in {len(dense_abs)} → out {len(kept)} 段"
        f"（kept {kept_cnt} / trimmed {trimmed} / dropped {dropped}，剪掉 {removed_seconds:.1f}s）"
        f"｜违禁句 {len(banned)} 段硬剪｜产物 {DENSE_FINAL_NAME}",
        dense_in=len(dense_abs),
        dense_out=len(kept),
        kept=kept_cnt,
        trimmed=trimmed,
        dropped=dropped,
        removed_seconds=removed_seconds,
    )
    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=(out_path,),
        message=(
            f"dense 减违禁句：{len(dense_abs)} → {len(kept)} 段"
            f"（kept {kept_cnt} / trimmed {trimmed} / dropped {dropped}）"
        ),
    )
