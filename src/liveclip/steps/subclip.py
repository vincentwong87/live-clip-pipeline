"""步骤：阶段 1 收尾 —— 续切（按 dense_ranges 精切 → ``clips/_dense/``）。

**决策依据**：[ADR-035](../../../docs/adr/035-subclip-splitting-and-dense-verdict.md)
（续切 = 按 dense_ranges 精切，dense 之外不产出；切点吸附句边界；
verdict 让渡 dense_ranges；复用 cut_range 落 ``_dense/``）。

**位置**（ADR-035 决策 6）：A-3 切入点之后。

流程：

```
data/work/<unit_id>/segments/analysis_llm.json   ← A-2b（dense_ranges，相对段起点秒）
data/work/<unit_id>/segments/transcript.json     ← A-2a（句边界，全场绝对秒）
data/work/<unit_id>/segments/plan.json           ← A-1（粗切段，绝对秒）
  │ ① 把 dense 区间换算成全场绝对秒
  │ ② 切点吸附句边界（N-12）
  │ ③ 重叠合并 + 最短阈值（subclip.plan_subclips —— 原语层纯计算）
  ▼
data/work/<unit_id>/segments/subclips.json       ← 子片段清单（本步骤产出）
data/work/<unit_id>/clips/_dense/<起>-<止>/clip_NN.mp4  ← 子片段视频
```

**为什么不消费 ``verdict``**（ADR-035 决策 3）：``verdict`` 段级零区分度
（RES-014：11/11 全 keep），续切只读 ``dense_ranges``。
``dense_ranges`` 为空 ⇒ 该段不产出任何子片段（= 段内筛除，决策 1）。

**为什么从 raw 切而不是从 ``_pending/`` 的段 clip 切**：三条理由与
``resegment_by_styles.py`` 同源 —— ① 避免二次有损压缩；② 避免时间轴误差累积
（段 clip 的起止经过取整）；③ raw 是唯一无损源。

**verdict / sub_segments / style_boundaries 都不参与切点**（决策 1）——
它们质量未单独验证，只留在 ``analysis_llm.json`` 里供阶段 3 参考。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from liveclip.core.config import SubclipConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.subclip import DenseSpan, SentenceSpan, plan_subclips

__all__ = ["DENSE_DIR_NAME", "SUBCLIPS_NAME", "run"]

#: 子片段产出目录名（在 ``clips/`` 下）
DENSE_DIR_NAME = "_dense"

#: 子片段清单文件名（场次内 ``segments/`` 下）
SUBCLIPS_NAME = "subclips.json"


def run(
    ws: Workspace,
    cfg: SubclipConfig,
    report: ReportWriter,
) -> StepOutcome:
    """跑续切（按 dense_ranges 精切）。

    :param ws: 落盘根（场次内聚）
    :param cfg: 本步骤配置（阈值 / 编码参数）
    :param report: 报告写入器
    """
    # ── 特性开关（Q-3）────────────────────────────────────────────────
    if not cfg.enabled:
        report.warning("subclip", "disabled", "续切已关闭（subclip.enabled=false），跳过")
        return StepOutcome(
            status="ok",
            exit_code=0,
            message="续切已关闭，跳过（subclip.enabled=false）",
        )

    seg_dir = ws.segments
    analysis_path = seg_dir / "analysis_llm.json"
    transcript_path = seg_dir / "transcript.json"
    plan_path = seg_dir / "plan.json"

    for path, upstream in (
        (analysis_path, "analyze"),
        (transcript_path, "asr"),
        (plan_path, "segment"),
    ):
        if not path.exists():
            raise HardFailure(f"缺少上游产物 {path}，请先跑 {upstream} 步骤")

    try:
        analysis = _load_json(analysis_path)
        transcript = _load_json(transcript_path)
        plan = _load_json(plan_path)
    except (OSError, json.JSONDecodeError) as exc:
        raise HardFailure(f"上游产物读取失败：{exc}") from exc

    sentences = _load_sentences(transcript)
    if not sentences:
        raise HardFailure(f"{transcript_path} 里没有句子 —— 无从吸附切点")

    # ── B-3 时间轴换算（ADR-050 决策 3）：句时间戳 音频轴 → 容器轴 ──────
    # segment_starts（plan.json）本来就是容器轴，不换算；换完句时间戳后
    # dense 绝对秒 = 容器段起点 + 容器相对秒、吸附与 cut_range 全在容器轴自洽。
    from liveclip.timeline import convert_sentences, load_timeline

    timeline = load_timeline(ws.raw / f"{ws.session_id}.mp4")
    if timeline is None:
        report.warning(
            "subclip",
            ws.session_id,
            "缺少时间轴映射表（<raw>.timeline.json），跳过音频轴→容器轴换算（降级为现状混轴行为）",
        )
    else:
        sentences = convert_sentences(sentences, timeline)

    segment_starts = _load_segment_starts(plan)
    dense_spans = _load_dense_spans(analysis, segment_starts)
    if not dense_spans:
        raise HardFailure(
            f"{analysis_path} 里没有 dense_ranges —— 无从续切"
            "（A-2b 若全段判 keep 但没给卖点密集区间，说明该场没挑出可切内容）"
        )

    # ── 算切点（原语层纯计算）─────────────────────────────────────────
    result = plan_subclips(
        dense_spans,
        sentences,
        min_duration=cfg.min_duration_seconds,
        merge_overlaps=cfg.merge_overlaps,
    )

    # ── 切 ────────────────────────────────────────────────────────────
    from liveclip.cut import CutError, cut_range

    source = ws.raw / f"{ws.session_id}.mp4"
    if not source.exists():
        raise HardFailure(f"缺少回放文件 {source}，请先跑 download 步骤")

    out_root = ws.clips / DENSE_DIR_NAME
    records: list[dict[str, Any]] = []
    artifacts: list[Path] = []
    failed = 0

    used_labels: set[str] = set()
    for index, clip in enumerate(result.clips, start=1):
        label = f"{clip.start:.0f}-{clip.end:.0f}"
        if label in used_labels:
            # 取整后撞名（如 100.1-200.4 与 100.9-200.2）⇒ 加序号后缀，
            # 避免两个子片段挤进同一目录、看起来像同一段
            label = f"{label}-{index:02d}"
        used_labels.add(label)
        dest_dir = out_root / label
        dest = dest_dir / f"clip_{index:02d}.mp4"

        record: dict[str, Any] = {
            "index": index,
            "segment_id": clip.segment_id,
            "segment_ids": list(clip.segment_ids),
            "dense_indices": list(clip.dense_indices),
            "dense_refs": [list(ref) for ref in clip.dense_refs],
            "start": round(clip.start, 3),
            "end": round(clip.end, 3),
            "duration": round(clip.duration, 3),
            "selling_points": list(clip.selling_points),
            "merged": clip.merged,
            # 吸附前后的边界都留痕 —— 「为什么这么切」要看得见（N-13）
            "dense_bounds": [
                {
                    "segment_id": src.segment_id,
                    "dense_index": src.index,
                    "relative_start": round(src.relative_start, 3),
                    "relative_end": round(src.relative_end, 3),
                    "start": round(src.start, 3),
                    "end": round(src.end, 3),
                    "selling_points": list(src.selling_points),
                }
                for src in clip.sources
            ],
            # 每个 dense **自己**的吸附后边界 —— 合并后整体边界是并集，
            # 逐个的才看得出「这个 dense 被扩张了多少」
            "snapped_bounds": [
                {
                    "segment_id": ref[0],
                    "dense_index": ref[1],
                    "start": round(bound[0], 3),
                    "end": round(bound[1], 3),
                    "expand_start": round(bound[0] - src.start, 3),
                    "expand_end": round(bound[1] - src.end, 3),
                }
                for ref, bound, src in zip(
                    clip.dense_refs, clip.snapped_bounds, clip.sources, strict=True
                )
            ],
            "path": str(dest),
        }

        try:
            cut_result = cut_range(
                source,
                dest,
                start=clip.start,
                end=clip.end,
                reencode=cfg.reencode,
                preset=cfg.preset,
                crf=cfg.crf,
                audio_codec=cfg.audio_codec,
            )
        except CutError as exc:
            failed += 1
            report.local_failure("subclip", label, f"切片失败: {exc}")
            continue

        artifacts.append(cut_result.path)
        record["bytes"] = cut_result.bytes
        records.append(record)
        report.success(
            "subclip",
            label,
            f"切出 {cut_result.duration:.1f}s"
            f"（dense {len(clip.dense_indices)} 个 → {cut_result.bytes // 1024}KB）",
            start=clip.start,
            end=clip.end,
            dense_refs=[list(ref) for ref in clip.dense_refs],
            merged=clip.merged,
        )

    # ── 落盘清单 ──────────────────────────────────────────────────────
    out_path = seg_dir / SUBCLIPS_NAME
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "source": "subclip",
                "timeline": "全场绝对秒",
                "note": (
                    "按 dense_ranges 精切；切点已吸附句边界（N-12）；"
                    "dense 之外不产出（ADR-035 决策 1）；verdict 不参与（决策 3）"
                ),
                "summary": {
                    "dense_ranges": len(dense_spans),
                    "subclips": len(records),
                    "merged_subclips": sum(1 for r in records if r["merged"]),
                    "cross_segment_subclips": sum(1 for r in records if len(r["segment_ids"]) > 1),
                    "dropped": len(result.dropped),
                    "total_seconds": round(
                        sum(r["duration"] for r in records),
                        3,
                    ),
                },
                "subclips": records,
                "dropped": [
                    {
                        "segment_id": d.span.segment_id,
                        "dense_index": d.span.index,
                        "start": round(d.span.start, 3),
                        "end": round(d.span.end, 3),
                        "snapped_start": round(d.snapped_start, 3),
                        "snapped_end": round(d.snapped_end, 3),
                        "reason": d.reason,
                        "detail": d.detail,
                    }
                    for d in result.dropped
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    for item in result.dropped:
        report.warning(
            "subclip",
            f"segment_{item.span.segment_id}_dense{item.span.index}",
            f"丢弃 dense 区间（{item.detail}）",
            start=item.snapped_start,
            end=item.snapped_end,
            reason=item.reason,
        )

    message = (
        f"续切 {len(dense_spans)} 个 dense 区间 → {len(records)} 个子片段"
        f"（合并 {sum(1 for r in records if r['merged'])} 个、丢弃 {len(result.dropped)} 个）"
    )
    if failed:
        return StepOutcome(
            status="warn",
            exit_code=0,
            artifacts=(out_path, *artifacts),
            message=f"{message}，{failed} 段切片失败（已列入报告）",
        )
    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=(out_path, *artifacts),
        message=message,
    )


# ══════════════════════════════════════════════════════════════════════════
# 上游读取
# ══════════════════════════════════════════════════════════════════════════


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise HardFailure(f"{path} 根节点必须是对象")
    return payload


def _load_sentences(transcript: dict[str, Any]) -> tuple[SentenceSpan, ...]:
    """读 A-2a 的句边界（**全场绝对秒**）。"""
    out: list[SentenceSpan] = []
    for index, row in enumerate(transcript.get("sentences", []) or [], start=1):
        if not isinstance(row, dict):
            continue
        text = str(row.get("text_corrected", "") or row.get("text", "") or "")
        if not text:
            continue
        out.append(
            SentenceSpan(
                index=int(row.get("index", index) or index),
                start=float(row.get("start", 0.0) or 0.0),
                end=float(row.get("end", 0.0) or 0.0),
            )
        )
    return tuple(out)


def _load_segment_starts(plan: dict[str, Any]) -> dict[int, float]:
    """读粗切段起点（段序号 → 全场绝对起始秒）。

    ⚠️ **段序号 = ``ledger.segments[]`` 的数组下标 + 1**（1 起）——
    ``plan.json`` 里每段没有显式序号字段，序号由位置决定。
    A-2b 的 ``segment_id`` 用的就是这个序号。
    """
    segments = plan.get("ledger", {}).get("segments", []) or []
    out: dict[int, float] = {}
    for index, item in enumerate(segments, start=1):
        if not isinstance(item, dict):
            continue
        try:
            out[index] = float(item.get("start", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
    return out


def _load_dense_spans(
    analysis: dict[str, Any],
    segment_starts: dict[int, float],
) -> tuple[DenseSpan, ...]:
    """读 A-2b 的 dense 区间并换算成全场绝对秒。

    ⚠️ **相对 → 绝对的换算依据是粗切段的起点** —— A-2b 的 dense 区间
    是**相对段起点秒**（ADR-034 契约），句边界与切点都是全场绝对秒。
    """
    out: list[DenseSpan] = []
    for row in analysis.get("segments", []) or []:
        if not isinstance(row, dict):
            continue
        try:
            segment_id = int(row.get("segment_id", 0) or 0)
        except (TypeError, ValueError):
            continue
        base = segment_starts.get(segment_id, 0.0)
        for dense_index, dense in enumerate(row.get("dense_ranges", []) or []):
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
                DenseSpan(
                    segment_id=segment_id,
                    index=dense_index,
                    start=base + rel_start,
                    end=base + rel_end,
                    relative_start=rel_start,
                    relative_end=rel_end,
                    selling_points=points,
                )
            )
    return tuple(out)
