#!/usr/bin/env python3
"""§25.3 / §25.4 —— **全量重切候选素材 + 质检清单**（0 豆 0 LLM，纯本地 ffmpeg）。

流程：

```
analysis_llm.json + plan.json + transcript.json
  │ ① dense 话题单元（生产函数 parse_dense_units）
  │ ② 切组（生产函数 group_dense_units_into_adjacent_groups）
  │    gap ≤ 50 **AND** unit 时长和 ≤ 60
  │ ③ 孤组过滤（卖点并集 < 3）⇒ 不出片，清单落盘
  │ ④ 每组「话题单元 × 硬切拼接 + 去气口」出候选 mp4
  ▼
候选素材 mp4（43 条）+ 质检清单 json（每条一档）
```

**质检分档**（§25.4；2026-12-15 拆筐 —— prompt-03-v2-wrapup 任务一）：

| 档 | 判据 |
|---|---|
| ❌ 故障 | 黑帧 / 静音故障（吸附后无可用单元也归此档）—— **硬淘汰** |
| ❌ 孤组 | 卖点并集不足（< min_selling_points）—— **硬淘汰** |
| ⚠️ 需人看 | 命中换款词 / 封面禁词 / 单元数 > 5 / 去气口省时 = 0 |
| ✅ 自动放行 | 以上全不命中 |

⚠️ **「成片时长 > N」不再淘汰**（拆筐）：超时来自句子吸附外扩，且 2.0 已接
trim15 精剪后「组 ≠ 成片」⇒ 超时只作**展示字段** ``duration_over_n``（仍标
「超 60s」供人看），**不进淘汰 verdict**、正常参与打分/匹配。

⚠️ **只分档 + 标注，不自动淘汰、不自动改** —— 放行条件定义权在人
（ADR-035 决策 8.4）。

用法：

```bash
# ⚠️ **session 化（编排层用）** —— 输入读 data/work/<unit_id>/segments/，
#    输出落 data/work/<unit_id>/recut/（源视频自动指向 data/raw/<unit_id>/<unit_id>.mp4）
.venv/bin/python scripts/run_recut_candidates.py --session 7716544547778398996

# 探针期复现（硬编码 s25 路径）
.venv/bin/python scripts/run_recut_candidates.py --force
```
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from liveclip.copy import (  # noqa: E402
    group_dense_units_into_adjacent_groups,
    parse_dense_units,
    scan_cover_forbidden,
    split_orphan_groups,
)
from liveclip.core.config import GroupingConfig, TrimConfig, load_step_config  # noqa: E402
from liveclip.dense_merge import dense_source_path  # noqa: E402
from liveclip.glossary import load_cover_forbidden, load_style_switch_words  # noqa: E402
from liveclip.subclip import SentenceSpan  # noqa: E402
from liveclip.trim_silence import (  # noqa: E402
    SilenceParams,
    assemble_group,
    snap_bounds,
)

#: 默认数据源（a2b_g 落盘备份）—— ⚠️ **仅探针期的兜底**；session 化后由
#: ``--session`` 推导（``data/work/<unit_id>/segments/``）。
DEFAULT_SEGMENTS = REPO / "docs/research/evidence/028-s25-full-recut"
#: 默认源视频
DEFAULT_SOURCE = REPO / "data/archive/7716544547778398996/raw/7716544547778398996.mp4"
#: 默认产出目录
#:
#: ⚠️ **落仓库 `data/` 下（不是 `/tmp`）** —— `/tmp` 会被系统清理
#: （§25 开工第一件事就是抢救 `/tmp` 里的权威数据）⇒ 候选素材与质检清单
#: 放 `data/work/<unit_id>/recut/`（`data/*` 已被 `.gitignore` 排除 ⇒ 不入 git、
#: 但**本地留存**）。
DEFAULT_OUT = REPO / "data/work/_spike/recut_s25"

#: **换款词** —— 已**收编进全局词库** `liveclip.glossary`（ADR-036 决策 5）。
#:
#: ⚠️ **本模块保留同名常量做兼容**（不破坏现有调用方），
#: 但**权威源在 glossary.py** ⇒ 换词只改一处。
#: ⚠️ 初值待用户校准（ADR-011 §5 记「换款话术待用户提供」）。
STYLE_SWITCH_WORDS: tuple[str, ...] = load_style_switch_words()


# ══════════════════════════════════════════════════════════════════════════
# 质检判据
# ══════════════════════════════════════════════════════════════════════════


def _ffmpeg_binary() -> str:
    """定位 ffmpeg 二进制（与 ``liveclip.cut`` / ``liveclip.concat`` 同口径）。

    ⚠️ **不假设 ffmpeg 在 PATH 上** —— 项目用 ``imageio-ffmpeg`` 自带的一份
    （可被环境变量 ``LIVE_CLIP_FFMPEG`` 覆盖）。
    """
    import os

    override = os.environ.get("LIVE_CLIP_FFMPEG")
    if override:
        return override
    try:
        import imageio_ffmpeg
    except ImportError as exc:  # pragma: no cover - 依赖缺失属于环境错误
        raise RuntimeError(
            "imageio-ffmpeg 未安装，无法调用 ffmpeg；请用 `uv sync` 安装依赖"
        ) from exc
    return str(imageio_ffmpeg.get_ffmpeg_exe())


def detect_black_frames(path: Path, *, min_duration: float = 0.5) -> list[tuple[float, float]]:
    """用 ffmpeg ``blackdetect`` 找**黑帧区间**（秒）。

    :param min_duration: 黑帧持续多少秒才算一段（默认 0.5s）
    """
    proc = subprocess.run(
        [
            _ffmpeg_binary(),
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-vf",
            f"blackdetect=d={min_duration}:pix_th=0.10",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    out: list[tuple[float, float]] = []
    for match in re.finditer(
        r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)",
        proc.stderr,
    ):
        out.append((float(match.group(1)), float(match.group(2))))
    return out


def detect_long_silences(
    path: Path,
    *,
    noise_db: float = -25.0,
    min_duration: float = 2.0,
) -> list[tuple[float, float]]:
    """用 ffmpeg ``silencedetect`` 找**长静音**（秒）。

    ⚠️ **「静音故障」= 整条片子基本没声音** —— 这里只标出**超过 2s**的静音段，
    判档时再看它占成片多少比例（≥ 50% 才算故障）。
    """
    proc = subprocess.run(
        [
            _ffmpeg_binary(),
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-af",
            f"silencedetect=noise={noise_db}dB:d={min_duration}",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    out: list[tuple[float, float]] = []
    for line in proc.stderr.splitlines():
        if "silence_start:" in line:
            match = re.search(r"silence_start:\s*(-?[\d.]+)", line)
            if match:
                out.append((float(match.group(1)), float("inf")))
        elif "silence_end:" in line:
            match = re.search(r"silence_end:\s*(-?[\d.]+)", line)
            if match and out:
                start = out[-1][0]
                out[-1] = (start, float(match.group(1)))
    return out


def media_duration(path: Path) -> float:
    """取媒体时长（秒）—— 走项目自带的 :func:`liveclip.core.probe.probe`（PyAV）。

    ⚠️ **不用 ffprobe** —— imageio-ffmpeg 不带 ffprobe（STD-001）。
    """
    try:
        from liveclip.core.probe import ProbeError, probe
    except ImportError:  # pragma: no cover - 依赖缺失属于环境错误
        return 0.0
    try:
        return probe(path).duration_seconds
    except (ProbeError, OSError):
        return 0.0


# ══════════════════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════════════════


def _read_json(path: Path) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return payload


def _segment_starts(plan: dict[str, Any]) -> dict[int, float]:
    out: dict[int, float] = {}
    for index, row in enumerate(plan["ledger"]["segments"], start=1):
        out[index] = float(row["start"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="§25.3 全量重切候选 + §25.4 质检清单")
    ap.add_argument(
        "--session",
        type=str,
        default=None,
        help=(
            "场次 ID（如 ``7716544547778398996``）—— **session 化的主入口**："
            "输入读 ``data/work/<unit_id>/segments/``、输出落 "
            "``data/work/<unit_id>/recut/``。⚠️ **不给则走探针期的硬编码默认路径**"
        ),
    )
    ap.add_argument(
        "--root",
        default="data",
        type=Path,
        help="落盘根目录（默认 data）—— 编排层传进来，与其它步骤同口径",
    )
    ap.add_argument("--segments-dir", type=Path, default=None)
    ap.add_argument("--source", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--work", type=Path, default=None)
    ap.add_argument(
        "--config",
        default="config.toml",
        help="config.toml 路径（切组参数读 [steps.grouping] —— 单一来源，任务五）",
    )
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    # ── 切组参数：**只读 config.toml [steps.grouping]**（任务五收敛）──
    cfg_path = Path(args.config)
    if not cfg_path.is_absolute() and not cfg_path.exists():
        cfg_path = REPO / cfg_path
    gcfg = load_step_config(cfg_path, "grouping", GroupingConfig)
    gap_seconds = gcfg.gap_seconds
    max_group_duration = gcfg.max_group_duration
    min_selling_points = gcfg.min_selling_points

    # ── session 化：路径按场次推导（ADR-044 决策 1）───────────────────
    # ⚠️ **源视频** = ``data/raw/<unit_id>/<unit_id>.mp4``（run_batch
    # 的 download 步产物）⇒ 编排层不需要再传 ``--source``。
    if args.session:
        from liveclip.core.workspace import Workspace, resolve_unit_id

        unit_id = resolve_unit_id(args.session, config_path=args.config)
        unit_ws = Workspace(root=args.root, session_id=unit_id)
        if args.segments_dir is None:
            args.segments_dir = unit_ws.segments
        if args.source is None:
            args.source = unit_ws.raw / f"{unit_id}.mp4"
        if args.out is None:
            args.out = unit_ws.recut
    else:
        # ⚠️ **探针期兜底** —— 无 --session 时保留硬编码默认（探针复现用）
        args.segments_dir = args.segments_dir or DEFAULT_SEGMENTS
        args.source = args.source or DEFAULT_SOURCE
        args.out = args.out or DEFAULT_OUT
        print("⚠️ 未给 --session —— 走探针期硬编码默认路径（探针复现用）", file=sys.stderr)

    seg_dir: Path = args.segments_dir
    out_dir: Path = args.out
    work_dir: Path = args.work or (out_dir / "_work")
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    tcfg = load_step_config(REPO / "config.toml", "trim", TrimConfig)
    params = SilenceParams(
        noise_db=tcfg.noise_db,
        min_silence_dur=tcfg.min_silence_dur,
        cut_threshold=tcfg.cut_threshold,
        keep=tcfg.keep,
        only_sentence_gaps=tcfg.only_sentence_gaps,
        snap_tolerance=tcfg.snap_tolerance,
    )
    cover_forbidden = load_cover_forbidden(REPO / "docs/standards/005-fabric-glossary.md")

    # dense 权威源：有 dense_final.json（快手：analyze 减违禁句）读它，否则 analysis_llm.json
    analysis = _read_json(dense_source_path(seg_dir))
    plan = _read_json(seg_dir / "plan.json")
    transcript = _read_json(seg_dir / "transcript.json")
    seg_starts = _segment_starts(plan)
    sentences = [
        SentenceSpan(
            index=int(row.get("index", index)),
            start=float(row["start"]),
            end=float(row["end"]),
        )
        for index, row in enumerate(transcript.get("sentences", []) or [], start=1)
        if isinstance(row, dict)
    ]

    # ── ① ② dense 话题单元 + 切组（生产函数）─────────────────────
    units = parse_dense_units(analysis, segment_starts=seg_starts)
    groups = group_dense_units_into_adjacent_groups(
        units,
        gap_seconds=gap_seconds,
        max_group_duration=max_group_duration,
        segment_starts=seg_starts,
    )
    kept, orphans = split_orphan_groups(groups, min_selling_points=min_selling_points)

    print("═══ §25.3 全量重切候选素材 ═══")
    print(
        f"dense 话题单元 {len(units)} → 组 {len(groups)} → 保留 {len(kept)} / 孤组 {len(orphans)}"
    )
    print(
        f"参数：gap={gap_seconds:g}s  N={max_group_duration:g}s "
        f"min_points={min_selling_points}  crf={tcfg.crf}  preset={tcfg.preset}"
    )
    print(f"源视频：{args.source}\n")

    by_index = {unit.index: unit for unit in units}
    checklist: list[dict[str, Any]] = []

    # ── ③ 孤组：直接进质检清单（❌ 孤组 —— 硬淘汰）──────────────
    for orphan in orphans:
        checklist.append(
            {
                "group": orphan.style_index,
                "verdict": "❌ 孤组",
                "reasons": ["孤组（卖点并集不足）"],
                "orphan": True,
                "group_range": [round(orphan.start, 1), round(orphan.end, 1)],
                "final_duration": None,
                "unit_count": orphan.unit_count,
                "selling_points": list(orphan.selling_points),
                "candidate_path": None,
            }
        )
        print(f"  组 {orphan.style_index:>2} —— ❌ 孤组，跳过出片", flush=True)

    # ── ④ 每组出候选素材 ─────────────────────────────────────────
    print(f"\n{'组':>4} {'区间':>14} {'单元':>4} {'输入s':>7} {'输出s':>7} {'省s':>6} {'省%':>5}")
    print("-" * 60)
    rows: list[dict[str, Any]] = []
    started = time.monotonic()

    for group in kept:
        members = [by_index[i] for i in group.dense_indices if i in by_index]
        members.sort(key=lambda u: u.start)

        # 吸附到 ASR 句边界（不越过后一话题单元）
        snapped = []
        for position, unit in enumerate(members):
            lower = members[position - 1].end if position > 0 else None
            upper = members[position + 1].start if position + 1 < len(members) else None
            bound = snap_bounds(
                sentences,
                unit.start,
                unit.end,
                lower_bound=lower,
                upper_bound=upper,
                tolerance=params.snap_tolerance,
            )
            if bound.duration >= tcfg.min_duration_seconds:
                snapped.append(bound)

        record: dict[str, Any] = {
            "group": group.style_index,
            "group_range": [round(group.start, 1), round(group.end, 1)],
            "unit_count": group.unit_count,
            "selling_points": list(group.selling_points),
            "cross_segment": group.cross_segment,
        }

        if not snapped:
            record["verdict"] = "❌ 故障"
            record["reasons"] = ["吸附后无可用单元（全部过短）"]
            record["candidate_path"] = None
            checklist.append(record)
            print(f"{group.style_index:>4} —— 全部单元过短，跳过", flush=True)
            continue

        dest = out_dir / f"group{group.style_index:02d}_素材.mp4"
        meta_path = out_dir / f"group{group.style_index:02d}_meta.json"
        if dest.exists() and dest.stat().st_size > 0 and not args.force:
            meta = _read_json(meta_path)
            print(f"{group.style_index:>4} —— 已存在，跳过", flush=True)
        else:
            result = assemble_group(
                args.source,
                dest,
                snapped,
                params=params,
                sentences=sentences,
                work_dir=work_dir / f"g{group.style_index:02d}",
                preset=tcfg.preset,
                crf=tcfg.crf,
            )
            meta = {
                "group": group.style_index,
                "units": len(snapped),
                "input_s": round(result.input_duration, 2),
                "output_s": round(result.output_duration, 2),
                "saved_s": round(result.saved, 2),
                "saved_pct": round(result.saved_ratio * 100, 1),
                "bytes": result.bytes,
                "cuts": len(result.cuts),
                "silences": len(result.silences),
                "path": str(dest),
            }
            meta_path.write_text(
                json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(
                f"{group.style_index:>4} {f'{group.start:.0f}-{group.end:.0f}':>14} "
                f"{len(snapped):>4} {result.input_duration:>7.2f} "
                f"{result.output_duration:>7.2f} {result.saved:>6.2f} "
                f"{result.saved_ratio * 100:>4.0f}%",
                flush=True,
            )

        record.update(
            {
                "snapped_units": len(snapped),
                "input_duration": meta["input_s"],
                "final_duration": meta["output_s"],
                "saved_seconds": meta["saved_s"],
                "saved_pct": meta["saved_pct"],
                "bytes": meta["bytes"],
                "candidate_path": meta["path"],
            }
        )

        # ── §25.4 机械判据（2026-12-15 拆筐：超时仅展示，不淘汰）──
        reasons: list[str] = []
        verdict = "✅ 自动放行"
        duration_over_n = meta["output_s"] > max_group_duration

        # ⚠️ 超时 **仅展示**（不判淘汰、不改 verdict）—— 组 ≠ 成片
        if duration_over_n:
            reasons.append(
                f"成片时长 {meta['output_s']:.1f}s > N({max_group_duration:g}s)（仅展示，不淘汰）"
            )

        # ❌ 故障：黑帧 / 静音故障（硬淘汰）
        blacks = detect_black_frames(dest)
        silences = detect_long_silences(dest, noise_db=params.noise_db)
        silence_ratio = (
            sum(end - start for start, end in silences) / meta["output_s"]
            if meta["output_s"] > 0
            else 0.0
        )
        if blacks:
            reasons.append(f"黑帧 {len(blacks)} 段（≥0.5s）")
            verdict = "❌ 故障"
        if silence_ratio >= 0.5:
            reasons.append(f"静音占比 {silence_ratio * 100:.0f}%（≥50%）")
            verdict = "❌ 故障"

        # ⚠️ 需人看 1：换款词
        joined_points = " ".join(group.selling_points)
        switch_hits = [w for w in STYLE_SWITCH_WORDS if w in joined_points]

        # ⚠️ 需人看 2：封面禁词（卖点词层）
        cover_hits = list(scan_cover_forbidden(joined_points, cover_forbidden))

        # ⚠️ 需人看 3：单元数 > 5
        # ⚠️ 需人看 4：去气口省时 = 0
        # 硬淘汰（❌ 故障 / ❌ 孤组）不被「需人看」覆盖
        if group.unit_count > 5:
            reasons.append(f"单元数 {group.unit_count} > 5")
            verdict = "⚠️ 需人看" if verdict not in ("❌ 故障", "❌ 孤组") else verdict
        if meta["saved_s"] <= 0:
            reasons.append("去气口省时 = 0")
            verdict = "⚠️ 需人看" if verdict not in ("❌ 故障", "❌ 孤组") else verdict
        if switch_hits:
            reasons.append(f"命中换款词 {'、'.join(switch_hits)}")
            verdict = "⚠️ 需人看" if verdict not in ("❌ 故障", "❌ 孤组") else verdict
        if cover_hits:
            reasons.append(f"命中封面禁词 {'、'.join(cover_hits)}")
            verdict = "⚠️ 需人看" if verdict not in ("❌ 故障", "❌ 孤组") else verdict

        record.update(
            {
                "verdict": verdict,
                "reasons": reasons,
                # 超时 = 纯展示字段（不淘汰；prompt-03-v2-wrapup 任务一）
                "duration_over_n": duration_over_n,
                "black_segments": len(blacks),
                "silence_ratio": round(silence_ratio, 3),
                "style_switch_hits": switch_hits,
                "cover_forbidden_hits": cover_hits,
                "mechanical": {
                    "duration_over_n": duration_over_n,
                    "black_frames": len(blacks),
                    "silence_ratio": round(silence_ratio, 3),
                    "unit_count_over_5": group.unit_count > 5,
                    "saved_seconds_is_zero": meta["saved_s"] <= 0,
                    "style_switch_hits": switch_hits,
                    "cover_forbidden_hits": cover_hits,
                },
            }
        )
        checklist.append(record)
        rows.append(record)

    # ── 汇总 ─────────────────────────────────────────────────────
    tally: dict[str, int] = {}
    for item in checklist:
        tally[item["verdict"]] = tally.get(item["verdict"], 0) + 1

    elapsed = time.monotonic() - started
    total_in = sum(r.get("input_duration", 0.0) for r in rows)
    total_out = sum(r.get("final_duration", 0.0) for r in rows)

    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "params": {
            "gap_seconds": gap_seconds,
            "max_group_duration": max_group_duration,
            "min_selling_points": min_selling_points,
            "trim": {
                "noise_db": params.noise_db,
                "min_silence_dur": params.min_silence_dur,
                "cut_threshold": params.cut_threshold,
                "keep": params.keep,
                "snap_tolerance": params.snap_tolerance,
                "min_duration_seconds": tcfg.min_duration_seconds,
                "preset": tcfg.preset,
                "crf": tcfg.crf,
            },
        },
        "source": {
            "segments_dir": str(seg_dir),
            "video": str(args.source),
        },
        "counts": {
            "dense_units": len(units),
            "groups": len(groups),
            "kept": len(kept),
            "orphans": len(orphans),
            "candidates": len(rows),
            "by_verdict": tally,
        },
        "totals": {
            "input_s": round(total_in, 2),
            "output_s": round(total_out, 2),
            "elapsed_s": round(elapsed, 1),
        },
        "notes": [
            "**只分档 + 标注，不自动淘汰、不自动改** —— 放行条件定义权在人（ADR-035 决策 8.4）。",
            "`STYLE_SWITCH_WORDS`（换款词）是**初值**，待用户校准"
            "（ADR-011 §5 记「换款话术待用户提供」）。",
            "封面禁词扫的是**组卖点词并集**（文案未生成，title 还不存在）。",
        ],
        "checklist": checklist,
    }
    checklist_path = out_dir / "quality_checklist.json"
    checklist_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print("-" * 60)
    print(f"候选 {len(rows)} 条｜耗时 {elapsed:.1f}s｜总时长 {total_out:.1f}s")
    print("分档：" + "｜".join(f"{k} {v}" for k, v in sorted(tally.items())))
    print(f"质检清单 → {checklist_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
