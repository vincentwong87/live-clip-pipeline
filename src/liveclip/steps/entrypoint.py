"""步骤：A-3 切入点选择（句边界选点原语 → ``entrypoints.json``）。

**位置**（ADR-026）：A-2b 之后、成片组装之前。

流程：

```
data/sessions/<id>/segments/analysis_llm.json   ← A-2b（dense_ranges，相对段起点秒）
data/sessions/<id>/segments/transcript.json     ← A-2a（句边界，全场绝对秒）
data/sessions/<id>/segments/prescreen.json      ← A-1（段级帧信号）
  │ ① 把 dense 区间从「相对段起点秒」换算成「全场绝对秒」
  │ ② 扫帧算「起始帧是否废帧」（可关；关掉则该硬约束跳过）
  │ ③ 按 dense 区间头几秒选点（句边界选点原语）
  ▼
data/sessions/<id>/segments/entrypoints.json    ← 本步骤产出
```

**为什么不消费 ``verdict``**（RES-014 已实证）：A-2b 的段级 ``verdict``
在 6–8 分钟粗切段上零区分度（11/11 全 keep）。从 dense 区间**头**切入
天然排除闲聊 —— dense 区间本身就是「口播在有效讲卖点」的区间。

**帧信号的粒度问题**（A-3 的已知缺口）：

A-1 的 ``prescreen.json`` 只落了**段级** ratio，定位不到「某一句的起始帧」。
⇒ 本步骤**自己扫一次帧**（复用 :mod:`liveclip.lowinfo` 原语 + A-1 的同一套
阈值），拿到**句级**的低信息窗口位置。

⚠️ 扫帧成本实测：67 分钟视频 **1 分 42 秒**（ffmpeg signalstats 全场扫描）。
纯本地零付费，但耗时明显 ⇒ 做成开关（``[steps.entrypoint] scan_frames``）。

⚠️ **「低头」判不了** —— A-1 的信号里没有「人低头」这个量（只有运动量与亮度）。
本步骤的「非废帧」= **非黑场/非纯色/非连续低信息**，
「低头」属人工抽检范畴（ADR-026 验证方式就是抽检）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from liveclip.core.config import EntrypointConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.entrypoint import (
    FrameCheck,
    HookWeights,
    SentenceBoundary,
    build_opening_criteria,
    select_entry_points,
)

__all__ = ["ENTRYPOINTS_NAME", "run"]

#: 切入点结果文件名（场次内 ``segments/`` 下）
ENTRYPOINTS_NAME = "entrypoints.json"


def run(
    ws: Workspace,
    cfg: EntrypointConfig,
    report: ReportWriter,
) -> StepOutcome:
    """跑 A-3 切入点选择。

    :param ws: 落盘根（场次内聚）
    :param cfg: 本步骤配置（词表 / 权重 / 开关）
    :param report: 报告写入器
    """
    # ── 特性开关（Q-3）────────────────────────────────────────────────
    if not cfg.enabled:
        report.warning("entrypoint", "disabled", "A-3 已关闭（entrypoint.enabled=false），跳过")
        return StepOutcome(
            status="ok",
            exit_code=0,
            message="A-3 已关闭，跳过（entrypoint.enabled=false）",
        )

    seg_dir = ws.segments
    analysis_path = seg_dir / "analysis_llm.json"
    transcript_path = seg_dir / "transcript.json"
    prescreen_path = seg_dir / "prescreen.json"

    for path, upstream in (
        (analysis_path, "analyze"),
        (transcript_path, "asr"),
        (prescreen_path, "prescreen"),
    ):
        if not path.exists():
            raise HardFailure(f"缺少上游产物 {path}，请先跑 {upstream} 步骤")

    try:
        analysis = _load_json(analysis_path)
        transcript = _load_json(transcript_path)
        prescreen = _load_json(prescreen_path)
    except (OSError, json.JSONDecodeError) as exc:
        raise HardFailure(f"上游产物读取失败：{exc}") from exc

    sentences = _load_sentences(transcript)
    if not sentences:
        raise HardFailure(f"{transcript_path} 里没有句子 —— 无从选点")

    segment_starts = _load_segment_starts(prescreen)
    dense_ranges = _load_dense_ranges(analysis, segment_starts)
    if not dense_ranges:
        raise HardFailure(
            f"{analysis_path} 里没有 dense_ranges —— 无从选点"
            "（A-2b 若全段判 keep 但没给卖点密集区间，说明该场没挑出可切内容）"
        )

    # ── 扫帧（可关）───────────────────────────────────────────────────
    frame_check = None
    if cfg.scan_frames:
        frame_check = _make_frame_check(ws, cfg, report)
    else:
        report.warning(
            "entrypoint",
            "frames",
            "未扫帧（entrypoint.scan_frames=false）——「起始帧非废帧」硬约束跳过",
        )

    weights = HookWeights(
        information=cfg.weight_information,
        curiosity=cfg.weight_curiosity,
        independence=cfg.weight_independence,
    )

    # ── 逐 dense 区间选点 ────────────────────────────────────────────
    out_ranges: list[dict[str, Any]] = []
    total_candidates = 0
    total_rejected = 0
    empty_ranges = 0

    for item in dense_ranges:
        criteria = build_opening_criteria(
            selling_points=item.selling_points,
            hanging_openers=cfg.hanging_openers,
            hanging_exceptions=cfg.hanging_exceptions,
            weak_openers=cfg.weak_openers,
            address_words=cfg.address_words,
            min_chars=cfg.min_chars,
            max_chars=cfg.max_chars,
            weights=weights,
            frame_check=frame_check,
        )

        # 选点范围 = dense 区间**头几秒**（spec §9.3 A-3）
        #
        # ⚠️ **尾部留白约束**：候选之后 dense 区间至少要剩 ``min_tail_seconds``
        # 内容 —— 否则选点落在区间末尾，切出来是空片。
        tail_limit = item.end - cfg.min_tail_seconds
        head_start = item.start
        head_end = min(item.end, item.start + cfg.head_window_seconds)
        selection = select_entry_points(
            sentences,
            scope_start=head_start,
            scope_end=min(head_end, tail_limit) if tail_limit > head_start else head_end,
            criteria=criteria,
            max_candidates=cfg.max_candidates,
        )

        relaxed = False
        if not selection.candidates and cfg.fallback_to_whole_range:
            selection = select_entry_points(
                sentences,
                scope_start=item.start,
                scope_end=tail_limit if tail_limit > item.start else item.end,
                criteria=criteria,
                max_candidates=cfg.max_candidates,
            )
            relaxed = selection.considered > 0

        payload = {
            "segment_id": item.segment_id,
            "dense_start": round(item.start, 3),
            "dense_end": round(item.end, 3),
            "dense_relative_start": round(item.relative_start, 3),
            "dense_relative_end": round(item.relative_end, 3),
            "selling_points": list(item.selling_points),
            "scope": {
                "start": round(selection.scope_start, 3),
                "end": round(selection.scope_end, 3),
                "relaxed_to_whole_range": relaxed,
            },
            "candidates": [c.to_dict() for c in selection.candidates],
            "rejected": [r.to_dict() for r in selection.rejected],
        }
        out_ranges.append(payload)

        total_candidates += len(selection.candidates)
        total_rejected += len(selection.rejected)

        if not selection.candidates:
            empty_ranges += 1
            report.warning(
                "entrypoint",
                f"segment_{item.segment_id}",
                f"dense 区间 {item.start:.0f}-{item.end:.0f}s 无可用切入句"
                f"（判定 {selection.considered} 句，全部被硬约束否决）",
                start=item.start,
                end=item.end,
                rejected=len(selection.rejected),
            )
        else:
            best = selection.candidates[0]
            report.success(
                "entrypoint",
                f"segment_{item.segment_id}",
                f"候选 {len(selection.candidates)} 个，最优：句 {best.sentence_index}"
                f"（{best.start:.1f}s）—— {best.reason}",
                start=best.start,
                sentence_index=best.sentence_index,
                candidates=len(selection.candidates),
                rejected=len(selection.rejected),
                relaxed=relaxed,
            )

    # ── 落盘 ─────────────────────────────────────────────────────────
    out_path = seg_dir / ENTRYPOINTS_NAME
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "source": "a3-entrypoint",
                "model": "local-rule-based",
                "summary": {
                    "dense_ranges": len(out_ranges),
                    "ranges_with_candidates": len(out_ranges) - empty_ranges,
                    "ranges_without_candidates": empty_ranges,
                    "candidates": total_candidates,
                    "rejected": total_rejected,
                },
                "ranges": out_ranges,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    return StepOutcome(
        status="warn" if empty_ranges else "ok",
        exit_code=0,
        artifacts=(out_path,),
        message=(
            f"选点 {len(out_ranges)} 个 dense 区间：候选 {total_candidates} 个、"
            f"否决留痕 {total_rejected} 条（无候选区间 {empty_ranges} 个）"
        ),
    )


# ══════════════════════════════════════════════════════════════════════════
# 上游读取
# ══════════════════════════════════════════════════════════════════════════


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise HardFailure(f"{path} 根节点必须是对象")
    return payload


def _load_sentences(transcript: dict[str, Any]) -> tuple[SentenceBoundary, ...]:
    """读 A-2a 的句边界（**全场绝对秒**）。

    ⚠️ **用 ``text_corrected``** —— 术语错词会连带影响卖点词命中
    （与 A-2b 同一口径）。
    """
    out: list[SentenceBoundary] = []
    for index, row in enumerate(transcript.get("sentences", []) or [], start=1):
        if not isinstance(row, dict):
            continue
        text = str(row.get("text_corrected", "") or row.get("text", "") or "")
        if not text:
            continue
        out.append(
            SentenceBoundary(
                index=int(row.get("index", index) or index),
                start=float(row.get("start", 0.0) or 0.0),
                end=float(row.get("end", 0.0) or 0.0),
                text=text,
            )
        )
    return tuple(out)


def _load_segment_starts(prescreen: dict[str, Any]) -> dict[int, float]:
    """读 A-1 的段起点（段序号 → 全场绝对起始秒）。

    **用于把 dense 区间从相对秒换算成绝对秒** —— A-2b 的 ``dense_ranges``
    是**相对段起点秒**（ADR-034 契约），而句边界是全场绝对秒。
    """
    out: dict[int, float] = {}
    for row in prescreen.get("segments", []) or []:
        if not isinstance(row, dict):
            continue
        try:
            index = int(row.get("index", 0) or 0)
            start = float(row.get("start", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        out[index] = start
    return out


@dataclass(frozen=True, slots=True)
class _DenseRange:
    """一个 dense 区间（**已换算成全场绝对秒**）。

    :param segment_id: 所属粗切段序号（A-1 的 index）
    :param start: 起始秒（**全场绝对秒**）
    :param end: 结束秒（**全场绝对秒**）
    :param relative_start: 起始秒（相对段起点秒，A-2b 原样）
    :param relative_end: 结束秒（相对段起点秒，A-2b 原样）
    :param selling_points: 卖点词（A-2b 判定）
    """

    segment_id: int
    start: float
    end: float
    relative_start: float
    relative_end: float
    selling_points: tuple[str, ...] = ()


def _load_dense_ranges(
    analysis: dict[str, Any],
    segment_starts: dict[int, float],
) -> tuple[_DenseRange, ...]:
    """读 A-2b 的 dense 区间并换算成绝对秒。

    ⚠️ **相对 → 绝对的换算依据是 A-1 的段起点** —— A-2b 的 dense 区间
    是**相对段起点秒**（ADR-034 契约），句边界是全场绝对秒，两边不同基准。
    """
    out: list[_DenseRange] = []
    for row in analysis.get("segments", []) or []:
        if not isinstance(row, dict):
            continue
        try:
            segment_id = int(row.get("segment_id", 0) or 0)
        except (TypeError, ValueError):
            continue
        base = segment_starts.get(segment_id, 0.0)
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
            points_raw = dense.get("selling_points", []) or []
            if isinstance(points_raw, str):
                points_raw = [points_raw]
            points = tuple(str(p).strip() for p in points_raw if str(p).strip())
            out.append(
                _DenseRange(
                    segment_id=segment_id,
                    start=base + rel_start,
                    end=base + rel_end,
                    relative_start=rel_start,
                    relative_end=rel_end,
                    selling_points=points,
                )
            )
    return tuple(out)


# ══════════════════════════════════════════════════════════════════════════
# 扫帧
# ══════════════════════════════════════════════════════════════════════════


def _make_frame_check(
    ws: Workspace,
    cfg: EntrypointConfig,
    report: ReportWriter,
) -> FrameCheck | None:
    """扫帧 → 造「起始帧是否非废帧」的判定函数。

    **复用 A-1 的同一套阈值**：``dark_threshold`` / ``flat_threshold`` /
    ``dead_min_run_seconds`` 从 ``prescreen.json`` 的 ``thresholds`` 段读
    （**单一真相** —— 不在 A-3 里另立一套阈值）。

    ⚠️ **扫帧失败不阻断** —— 缺该硬约束时**跳过**它（不否决任何候选），
    但要在报告里说清楚「跳过」不是「通过」。
    """
    from liveclip.lowinfo import LowInfoError, measure_low_info

    session_id = ws.session_id
    source = ws.raw / f"{session_id}.mp4"
    if not source.exists():
        report.warning(
            "entrypoint",
            "frames",
            f"缺少回放文件 {source} ——「起始帧非废帧」硬约束跳过",
        )
        return None

    thresholds = _load_prescreen_thresholds(ws)
    dark_threshold = thresholds.get("dark_threshold", 30.0)
    flat_threshold = thresholds.get("flat_threshold", 15.0)

    try:
        samples = measure_low_info(source, fps=cfg.sample_fps)
    except LowInfoError as exc:
        report.warning(
            "entrypoint",
            "frames",
            f"扫帧失败（不阻断，该硬约束跳过）：{exc}",
        )
        return None

    # **逐帧**的低信息点（暗帧或纯色帧）—— 「起始帧废帧」的判定粒度
    #
    # ⚠️ **与 A-1 的口径刻意不同**：A-1 判「整段废掉」，用**连续时长占比**
    # （1 帧黑闪与 40s 黑屏意义天不同）；A-3 判「**这一帧**能不能当开头」，
    # 单帧黑闪就该判废 —— 开头黑一下就是硬伤。
    # ⇒ A-3 用**逐帧**判定，不套 A-1 的 `dead_min_run_seconds`。
    dead_times = sorted(
        {
            round(frame.time, 3)
            for frame in samples.frames
            if frame.y_avg < dark_threshold or frame.contrast < flat_threshold
        }
    )
    report.success(
        "entrypoint",
        "frames",
        f"扫帧完成：{len(samples.frames)} 个采样点，低信息点 {len(dead_times)} 个",
        frames=len(samples.frames),
        dead_points=len(dead_times),
    )

    def frame_check(start: float) -> bool:
        """该秒的起始帧是不是废帧。"""
        # 采样点间隔 ≈ 1/fps ⇒ 容差取一个采样步长的一半
        tolerance = 0.5 / max(cfg.sample_fps, 0.01)
        return all(abs(time - start) > tolerance for time in dead_times)

    return frame_check


def _load_prescreen_thresholds(ws: Workspace) -> dict[str, float]:
    """读 A-1 落盘的阈值（**单一真相** —— A-3 不另立一套）。"""
    path = ws.segments / "prescreen.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    raw = payload.get("thresholds")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for key, value in raw.items():
        try:
            out[str(key)] = float(value)
        except (TypeError, ValueError):
            continue
    return out
