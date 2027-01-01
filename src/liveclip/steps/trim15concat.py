"""步骤：阶段 2 · 形态侧 —— **组内 Top3 卖点 × 15s 精剪 + concat**（ADR-028 转正）。

**位置**（ADR-044 决策 1）：match 之后、package 之前。

```
data/work/<unit_id>/segments/analysis_llm.json   ← A-2b 理解（dense 话题单元）
data/work/<unit_id>/segments/plan.json           ← 分段计划（段起点）
data/work/<unit_id>/segments/transcript.json     ← A-2a 转写（逐句）
data/work/<unit_id>/recut/group<NN>_素材.mp4               ← recut_candidates 的组素材
  │ ① 切组（**与 subcopy / recut_candidates 同源同参** ⇒ 组号一致）
  │ ② 每组取 **Top3 卖点**（口径同 ``subcopy``）
  │ ③ 每卖点滑 15s 窗口（吸附句边界）→ **去重叠**（各自独占段）
  │ ④ 切段 + concat → 精剪成片
  ▼
data/work/<unit_id>/recut/trimmed/group<NN>_精剪.mp4        ← 精剪成片（package 的输入）
   ⚠️ **切片来源 = 源视频**（全局时间轴）—— 不是 group<NN>_素材.mp4（局部时间轴）
data/work/<unit_id>/recut/trimmed/trim_report.json         ← 每组的窗口/时长留痕
```

⚠️ **为什么要去重叠**（RES-023 §2.2 实测）：Top3 三个卖点**全部命中同一个
dense 区间**时，滑出来的三个窗口**两两重叠**（两个完全相同）⇒ 直接 concat
⇒ **同一段 16.6s 的内容在成片里出现两次**（用户一眼就能看出来）。
⇒ 必须走 :func:`liveclip.trim15.split_trim_ranges`（扣掉已被占用的时间）。

⚠️ **命中判据必须两级**（RES-023 §2.1）：卖点词是**转述、不是逐字摘抄**
（`四锦角踝的面料` vs 原话「四锦角踝的**一个**面料」）⇒ 严格子串不命中会
退化成「随便取覆盖句最多的窗口」⇒ 精剪等于没做。⇒ 先严格、再宽松
（按中文助词切分后各段都在句里）。

⚠️ **切组口径必须与 subcopy / recut_candidates 完全一致** —— 切组不同 ⇒
组号错位 ⇒ 精剪到别的组的区间 ⇒ 成片内容与文案不符。
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

from liveclip.copy import (
    CopyError,
    group_dense_units_into_adjacent_groups,
    parse_dense_units,
    parse_transcript_sentences,
    select_top_selling_points,
    split_orphan_groups,
)
from liveclip.core.config import Trim15ConcatConfig
from liveclip.core.errors import HardFailure
from liveclip.core.match_result import dedup_dropped_group_ids, kept_group_ids
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.dense_anchor import (
    DensePick,
    dense_pick_sentences,
    load_dense_sentences,
)
from liveclip.dense_merge import dense_source_path, subtract_intervals
from liveclip.trim15 import (
    merge_trim_ranges,
    plan_trim_windows,
    split_trim_ranges,
)

__all__ = ["TRIMMED_DIR_REL", "run"]

#: 精剪成片的落盘子目录（选片目录内）。
TRIMMED_DIR_REL = "trimmed"

# ── dense 风格：卖点锚定子句精剪 + 硬切快接（plan §6.6 / 2026-12-19 定案）──
# ⚠️ 锚定纯计算（卖点匹配 / 子句延伸 / 合并 / 吸附）已抽到公共模块
#    ``liveclip.dense_anchor``（prompt-03-dense-scoring-a-impl 任务 1）——
#    scoring 的 dense 精剪预估时长与这里**共用同一套规则**。本文件只留 trim 侧常量。
#: 目标总时长（秒）—— 预留 ~25% smartedit 缩水余量（实测缩水 16.8%~35.4%）
_DENSE_TARGET_SECONDS = 20.0
# ⚠️ 成片总时长下限不在这里写死 —— 读 ``cfg.dense_min_out_seconds``（config.toml
#    ``[steps.trim15concat]``，默认 10.0；2026-12-21 收口）。与
#    ``[steps.package].min_final_duration_seconds``（兜底 3s）是两层，不要混。


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CopyError(f"读取失败 {path}: {exc}") from exc


def _load_segment_starts(plan: dict[str, Any]) -> dict[int, float]:
    """从 ``plan.json`` 取每段的起始绝对秒（段序号 = 下标 + 1）。

    ⚠️ **与 ``subcopy._load_segment_starts`` 同口径**（同一份数据、同一算法）——
    不一致 ⇒ dense 区间的绝对秒偏移 ⇒ 精剪到错的区间。
    """
    ledger = plan.get("ledger")
    rows = ledger.get("segments") if isinstance(ledger, dict) else None
    if not isinstance(rows, list):
        raise CopyError("plan.json 缺 ledger.segments 数组")
    out: dict[int, float] = {}
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        try:
            out[index] = float(row["start"])
        except (KeyError, TypeError, ValueError):
            continue
    if not out:
        raise CopyError("plan.json 的 ledger.segments 里没有可用的 start")
    return out


def _clamp_to_group(
    parts: tuple[tuple[float, float], ...], group_start: float, group_end: float
) -> list[tuple[float, float]]:
    """把精剪片段 clamp 到组区间 [group_start, group_end]；<0.5s 的碎片丢弃。"""
    out: list[tuple[float, float]] = []
    for start, end in parts:
        s = max(start, group_start)
        e = min(end, group_end)
        if e - s >= 0.5:
            out.append((s, e))
    return out


def _load_banned_intervals(seg_dir: Path) -> tuple[tuple[float, float], ...]:
    """读合并产物 ``dense_final.json`` 的违禁句区间（快手链路）；无该文件 ⇒ ``()``。

    ⚠️ 合规不漏（ADR-062 决策 3）：精剪窗口吸附到句边界 / clamp 到组区间时，
    可能把**夹在组跨度内**的违禁句（如开价话术）又包进来（实测：组 4 跨度
    216–293s 跨过违禁句 231.63–275.73s，吸附窗口把整句 44s 带进精剪片段）
    ⇒ 精剪最终片段必须再减一次违禁句区间。TikTok 链路无该文件 ⇒ 行为不变。
    """
    path = seg_dir / "dense_final.json"
    if not path.exists():
        return ()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    out: list[tuple[float, float]] = []
    for iv in payload.get("banned_intervals") or []:
        if not isinstance(iv, dict):
            continue
        try:
            out.append((float(iv.get("start", 0.0) or 0.0), float(iv.get("end", 0.0) or 0.0)))
        except (TypeError, ValueError):
            continue
    return tuple(out)


def _subtract_banned_parts(
    parts: tuple[tuple[float, float], ...],
    banned: tuple[tuple[float, float], ...],
    *,
    min_piece_seconds: float = 0.5,
) -> tuple[tuple[tuple[float, float], ...], list[dict[str, Any]]]:
    """精剪片段 减 违禁句区间（规则优先）→ ``(保留片段, 被剪留痕)``。"""
    if not banned:
        return parts, []
    kept_all: list[tuple[float, float]] = []
    cuts: list[dict[str, Any]] = []
    for s, e in parts:
        pieces = subtract_intervals(s, e, banned)
        kept = [(ps, pe) for ps, pe in pieces if pe - ps >= min_piece_seconds]
        unchanged = len(kept) == 1 and abs(kept[0][0] - s) < 1e-6 and abs(kept[0][1] - e) < 1e-6
        if unchanged:
            kept_all.append((s, e))
            continue
        cuts.append(
            {
                "part": [round(s, 3), round(e, 3)],
                "kept": [[round(ps, 3), round(pe, 3)] for ps, pe in kept],
            }
        )
        kept_all.extend(kept)
    return tuple(kept_all), cuts


def _sentences_as_tuples(
    sentences: tuple[Any, ...],
) -> tuple[tuple[float, float, str], ...]:
    """把 :class:`MaterialSentence` 转成 ``(start, end, text)`` 三元组。

    ⚠️ **trim15 的入参口径**（``plan_trim_windows`` / ``split_trim_ranges``）。
    """
    return tuple((s.start, s.end, s.text) for s in sentences)


def run(
    ws: Workspace,
    cfg: Trim15ConcatConfig,
    report: ReportWriter,
) -> StepOutcome:
    """跑一遍「组内 Top3 × 15s 精剪 + concat」。

    :param ws: 落盘根（场次内聚）
    :param cfg: 本步骤配置
    :param report: 报告写入器
    :raises HardFailure: 上游产物缺失
    """
    if not cfg.enabled:
        report.warning("trim15concat", ws.session_id, "特性开关关闭（enabled=false）—— 跳过")
        # StepStatus 契约只有 ok/warn/failed（STD-004 §3）——「关闭跳过」不是失败
        return StepOutcome(status="ok", exit_code=0, message="精剪步骤已关闭")

    if cfg.style not in ("original", "dense"):
        raise HardFailure(f"未知剪辑风格 {cfg.style!r}（仅支持 original/dense）")

    seg_dir = ws.segments
    # dense 权威源：有 dense_final.json（快手：analyze 减违禁句）读它，否则 analysis_llm.json
    analysis_path = dense_source_path(seg_dir)
    plan_path = seg_dir / "plan.json"
    transcript_path = seg_dir / "transcript.json"
    recut_dir = ws.recut

    for path, hint in (
        (analysis_path, "请先跑 analyze 步骤"),
        (plan_path, "请先跑 segment 步骤"),
        (transcript_path, "请先跑 asr 步骤"),
    ):
        if not path.exists():
            raise HardFailure(f"缺少上游产物 {path}。{hint}")

    try:
        plan = _read_json(plan_path)
        segment_starts = _load_segment_starts(plan)
        units = parse_dense_units(_read_json(analysis_path), segment_starts=segment_starts)
        transcript_payload = _read_json(transcript_path)
        sentences = parse_transcript_sentences(transcript_payload)
    except CopyError as exc:
        raise HardFailure(str(exc)) from exc

    # ── B-3 时间轴换算（ADR-050 决策 3）：句时间戳 音频轴 → 容器轴 ──────
    # segment_starts（plan.json）本来就是容器轴，不换算；换完句时间戳后
    # dense 绝对秒、15s 窗口、吸附/clamp 与 cut_range 全在容器轴自洽。
    from liveclip.timeline import convert_sentences, load_timeline

    timeline = load_timeline(ws.raw / f"{ws.session_id}.mp4")
    if timeline is None:
        report.warning(
            "trim15concat",
            ws.session_id,
            "缺少时间轴映射表（<raw>.timeline.json），跳过音频轴→容器轴换算（降级为现状混轴行为）",
        )
    else:
        sentences = convert_sentences(sentences, timeline)
    # dense 锚定句（含字级时间戳；旧 transcript 无字级字段 ⇒ 退化为句级锚定）
    dense_sentences = load_dense_sentences(transcript_payload, timeline)

    if not units:
        raise HardFailure(f"{analysis_path} 里没有 dense 话题单元 —— 无可精剪内容")

    # ── 切组（**与 subcopy / recut_candidates 同源同参** ⇒ 组号一致）──
    try:
        groups = group_dense_units_into_adjacent_groups(
            units,
            gap_seconds=cfg.group_gap_seconds,
            max_group_duration=cfg.max_group_duration,
            segment_starts=segment_starts,
        )
    except Exception as exc:  # pragma: no cover - 防御
        raise HardFailure(f"切组失败：{exc}") from exc
    if not groups:
        raise HardFailure("dense 话题单元聚类后没有相邻组 —— 无可精剪内容")

    kept_groups, orphan_groups = split_orphan_groups(
        groups, min_selling_points=cfg.min_selling_points
    )

    # ── 候选集口径对齐（T69，2026-12-27）：保留组 = 聚类组 ∩ match ``dedup.kept`` ──
    # match 在 trim15 之前跑；其产物 ``dedup.kept``（list[int]）是最终出片候选集。
    # 旧口径只消费 ``dedup.dropped``（反向剔除）⇒ 排在 Top N 之外、没款号的组也被
    # 精剪（实测 g16/g17/g24 白花 ffmpeg）。
    # 三态（kept_group_ids）：None = match 没跑/无字段 ⇒ 保持旧口径（全量 − dropped，
    # 容错）；空集 = 无候选 ⇒ 不剪（不猜，0 组正常返回）；非空 = 候选集合。
    kept_ids = kept_group_ids(recut_dir)
    kept_aligned_skipped: list[int] = []
    dedup_skipped: list[int] = []
    if kept_ids is not None:
        kept_aligned_skipped = sorted(
            g.style_index for g in kept_groups if g.style_index not in kept_ids
        )
        kept_groups = tuple(g for g in kept_groups if g.style_index in kept_ids)
        # kept 与 dropped 互斥 ⇒ kept 对齐后无需再按 dropped 过滤
        candidate_source = "match_kept"
    else:
        candidate_source = "dedup_dropped_fallback"
        dropped_groups = dedup_dropped_group_ids(recut_dir)
        dedup_skipped = sorted(
            g.style_index for g in kept_groups if g.style_index in dropped_groups
        )
        if dropped_groups:
            kept_groups = tuple(g for g in kept_groups if g.style_index not in dropped_groups)

    out_dir = recut_dir / TRIMMED_DIR_REL
    out_dir.mkdir(parents=True, exist_ok=True)

    # ⚠️ **切片来源 = 源视频**（不是 ``group<NN>_素材.mp4``）。
    # 原因（2026-12-15 实测修）：组素材是「多个 unit 去静音后 concat」的
    # 局部素材 —— **内部时间轴 ≠ 全局时间轴**（既拼接又裁静音）。
    # 而 trim15 的窗口是**全局绝对秒**（卖点词 → 句子 → 全局秒）⇒
    # 拿全局时间去切局部素材 ⇒ 越界 ⇒ 切出 261 字节空 mp4（27/41 组失败）。
    # ⇒ 按 RES-023 的 A/B 口径，直接从**源视频**按全局时间切。
    source = ws.raw / f"{ws.session_id}.mp4"
    # kept 为空集（无候选）⇒ 0 组正常返回，不读源视频、不抛 HardFailure
    if kept_groups and not source.exists():
        raise HardFailure(f"缺少源视频 {source}。请先跑 download 步骤")

    sentence_tuples = _sentences_as_tuples(sentences)
    # 快手链路：dense_final.json 带违禁句区间 ⇒ 精剪片段最后再减一次（合规不漏）
    banned_intervals = _load_banned_intervals(seg_dir)
    rows: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0
    skipped = 0

    for group in kept_groups:
        style_index = group.style_index
        material = source  # ⚠️ 源视频（全局时间轴）—— 不是局部组素材
        dest = out_dir / f"group{style_index:02d}_精剪.mp4"
        dense_pick: DensePick | None = None

        if cfg.style == "dense":
            # ── dense 风格：卖点锚定子句精剪 + 硬切快接（plan §6.6 / 2026-12-19）──
            dense_pick = dense_pick_sentences(
                group=group,
                sentences=dense_sentences,
                group_start=group.start,
                group_end=group.end,
                timeline=timeline,
                min_out_seconds=cfg.dense_min_out_seconds,
            )
            if not dense_pick.parts:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    "组内卖点未锚到合格子句（未命中/跨组子句被吸附丢弃/"
                    f"拼接总时长 < {cfg.dense_min_out_seconds:.0f}s）—— 跳过（不猜）",
                )
                skipped += 1
                continue
            if dense_pick.filtered:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    "dense 互动 / 催单话术过滤：剔除 "
                    + "；".join(f"「{f.text}」（命中 {f.phrase}）" for f in dense_pick.filtered),
                    filtered_interaction=[f.to_dict() for f in dense_pick.filtered],
                )
            parts = dense_pick.parts
        else:
            # ── original 风格：组内 Top3 卖点 × 15s 滑窗（回归基线，勿动）──
            # Top3 卖点（口径同 subcopy）
            try:
                refs = select_top_selling_points(
                    units,
                    group,
                    top_n=cfg.top_selling_points,
                )
            except Exception as exc:  # pragma: no cover - 防御
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    f"取卖点失败，跳过：{exc}",
                )
                failed += 1
                continue

            if not refs:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    "组内无卖点词（Top3 为空）—— 跳过精剪（**不猜**）",
                )
                skipped += 1
                continue

            # ── 15s 滑窗（吸附句边界）+ 去重叠 ──────────────────────
            plan_obj = plan_trim_windows(
                [(r.word, r.start, r.end) for r in refs],
                sentence_tuples,
                window_seconds=cfg.window_seconds,
                max_seconds=cfg.max_seconds,
            )
            # ⚠️ **吸附越界的回落** —— 句子粒度可能很长（实测 37s/句），
            # `_snap_start` 把起点吸到句首后**整个窗口落到组外**（实测 group 1：
            # snapped 337.05-367.05 全在组区间 [374.5,405.9] 之前）。
            # ⇒ 该卖点的窗口整体越界时，**回落到吸附前的 source 窗口**
            # （source 在组内），而不是把该组整个丢掉。
            adjusted = []
            for trim in plan_obj.trims:
                s, e = trim.start, trim.end
                if e <= group.start or s >= group.end:
                    s, e = trim.source_start, trim.source_end
                s = max(s, group.start)
                e = min(e, group.end)
                if e - s >= 0.5:
                    adjusted.append(dataclasses.replace(trim, start=s, end=e))
            if adjusted:
                plan_obj = dataclasses.replace(plan_obj, trims=tuple(adjusted))

            parts = split_trim_ranges(plan_obj.trims, sentence_tuples)
            # ⚠️ **超长 ASR 句回落**（快手真跑 2026-12-30）：窗口起止都落在同一句内
            # 或紧贴句边界时，``_snap_cut_point`` 会把起止点推到**下一句句首**
            # ⇒ 去重后为空 / 整个落到组外被 clamp 掉（实测单句可达 130s+，
            # 13 组被跳过）。回落用「已吸附并 clamp 到组区间」的窗口（仍来自
            # plan 自身区间，不猜内容），重叠/相邻窗口用 merge_trim_ranges 合并去重。
            fallback_parts = (
                merge_trim_ranges(tuple(t for t in plan_obj.trims if t.end - t.start >= 0.5))
                if not parts
                else ()
            )
            if not parts:
                parts = fallback_parts
            if not parts:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    "精剪窗口去重后为空 —— 跳过（**不猜**）",
                )
                skipped += 1
                continue

            # ⚠️ **clamp 到组区间** —— 吸附句首可能回溯到组外（实测：组1 起点
            # 374.5 被 `_snap_start` 吸到前一句句首 337.05，越出组区间 37s）
            # ⇒ 不 clamp 就会把**别的组的内容**剪进成片（张冠李戴）。
            clamped = _clamp_to_group(parts, group.start, group.end)
            if not clamped and plan_obj.trims:
                # 落点越界被 clamp 光了 ⇒ 同样回落用 plan 自身窗口
                fallback_parts = merge_trim_ranges(
                    tuple(t for t in plan_obj.trims if t.end - t.start >= 0.5)
                )
                clamped = _clamp_to_group(fallback_parts, group.start, group.end)
            if not clamped:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    f"精剪窗口 clamp 到组区间 [{group.start:.1f}, {group.end:.1f}] 后为空 —— 跳过",
                )
                skipped += 1
                continue
            parts = tuple(clamped)

        banned_cuts: list[dict[str, Any]] = []
        if banned_intervals:
            parts, banned_cuts = _subtract_banned_parts(parts, banned_intervals)
            if banned_cuts:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    f"精剪片段扣除违禁句区间（ADR-062 合规不漏）：{banned_cuts}",
                    banned_cuts=banned_cuts,
                )
            if not parts:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    "精剪片段扣除违禁句区间后为空 —— 跳过（不猜）",
                )
                skipped += 1
                continue

        row = _cut_and_concat(
            material=material,
            dest=dest,
            parts=parts,
            cfg=cfg,
            out_dir=out_dir,
            style_index=style_index,
        )
        if banned_cuts:
            row["banned_cuts"] = banned_cuts
        if dense_pick is not None:
            row["style"] = "dense"
            row["picked_sentences"] = len(dense_pick.parts)
            row["selling_points_hit"] = list(dense_pick.selling_points_hit)
            if dense_pick.filtered:
                row["filtered_interaction"] = [f.to_dict() for f in dense_pick.filtered]
            picked_seconds = round(sum(e - s for s, e in dense_pick.parts), 3)
            row["picked_seconds"] = picked_seconds
            # 缩水余量目标 ≥20s；不足时**标注**并仍产出
            # （≥ cfg.dense_min_out_seconds 才产出，不补闲聊句）
            row["short_of_target"] = picked_seconds < _DENSE_TARGET_SECONDS
        rows.append(row)
        if row["status"] == "ok":
            succeeded += 1
        else:
            failed += 1
            report.warning(
                "trim15concat",
                f"group{style_index:02d}",
                f"精剪失败：{row.get('message', '')}",
            )

    report_path = out_dir / "trim_report.json"
    report_path.write_text(
        json.dumps(
            {
                "session": ws.session_id,
                "style": cfg.style,
                "window_seconds": cfg.window_seconds,
                "max_seconds": cfg.max_seconds,
                "top_selling_points": cfg.top_selling_points,
                "group_gap_seconds": cfg.group_gap_seconds,
                "max_group_duration": cfg.max_group_duration,
                "clusters_total": len(groups),
                "groups_total": len(kept_groups),
                "succeeded": succeeded,
                "failed": failed,
                "skipped": skipped,
                "orphan_groups": [o.style_index for o in orphan_groups],
                "min_selling_points": cfg.min_selling_points,
                "candidate_source": candidate_source,
                "kept_aligned_dropped": kept_aligned_skipped,
                "dedup_dropped": dedup_skipped,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    message = (
        f"精剪完成：成功 {succeeded} / 失败 {failed} / 跳过 {skipped}"
        f"（共 {len(kept_groups)} 组，孤组 {len(orphan_groups)}）"
    )
    return StepOutcome(
        status="warn" if failed else "ok",
        exit_code=0 if not failed else 1,
        artifacts=(report_path,),
        message=message,
    )


def _cut_and_concat(
    *,
    material: Path,
    dest: Path,
    parts: tuple[tuple[float, float], ...],
    cfg: Trim15ConcatConfig,
    out_dir: Path,
    style_index: int,
) -> dict[str, Any]:
    """切段 + concat → 一条精剪成片。

    ⚠️ **0 段 / 1 段的处理**：
    - **0 段** ⇒ 调用方已拦（不猜）。
    - **1 段** ⇒ **不 concat**（``concat_videos`` 要求 ≥2 段）—— 直接把
      那段切成成片。⚠️ **不为了凑 concat 而补段**（补了就是张冠李戴）。
    """
    from liveclip.concat import ConcatError, concat_videos
    from liveclip.cut import CutError, cut_range

    work_dir = out_dir / "_work" / f"g{style_index:02d}"
    work_dir.mkdir(parents=True, exist_ok=True)

    cut_parts: list[Path] = []
    try:
        for index, (start, end) in enumerate(parts, start=1):
            part_path = work_dir / f"p{index:02d}.mp4"
            cut_range(
                material,
                part_path,
                start=start,
                end=end,
                reencode=cfg.reencode,
                preset=cfg.preset,
                crf=cfg.crf,
            )
            cut_parts.append(part_path)
    except CutError as exc:
        return {
            "group": style_index,
            "status": "failed",
            "message": f"切段失败：{exc}",
            "parts": [list(p) for p in parts],
        }

    try:
        if len(cut_parts) == 1:
            # ⚠️ **只有 1 段 ⇒ 不 concat**（concat_videos 要求 ≥2）
            cut_parts[0].replace(dest)
            duration = round(parts[0][1] - parts[0][0], 3)
        else:
            result = concat_videos(
                cut_parts,
                dest,
                reencode=cfg.reencode,
                preset=cfg.preset,
                crf=cfg.crf,
            )
            duration = round(result.duration, 3)
    except (ConcatError, OSError) as exc:
        return {
            "group": style_index,
            "status": "failed",
            "message": f"拼接失败：{exc}",
            "parts": [list(p) for p in parts],
        }

    return {
        "group": style_index,
        "status": "ok",
        "material": str(material),
        "output": str(dest),
        "parts": [list(p) for p in parts],
        "part_count": len(parts),
        "duration": duration,
        "bytes": dest.stat().st_size if dest.exists() else 0,
    }
