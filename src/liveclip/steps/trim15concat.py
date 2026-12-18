"""步骤：阶段 2 · 形态侧 —— **组内 Top3 卖点 × 15s 精剪 + concat**（ADR-028 转正）。

**位置**（ADR-044 决策 1）：match 之后、package 之前。

```
data/sessions/<id>/segments/analysis_llm.json   ← A-2b 理解（dense 话题单元）
data/sessions/<id>/segments/plan.json           ← 分段计划（段起点）
data/sessions/<id>/segments/transcript.json     ← A-2a 转写（逐句）
data/recut/<id>/group<NN>_素材.mp4               ← recut_candidates 的组素材
  │ ① 切组（**与 subcopy / recut_candidates 同源同参** ⇒ 组号一致）
  │ ② 每组取 **Top3 卖点**（口径同 ``subcopy``）
  │ ③ 每卖点滑 15s 窗口（吸附句边界）→ **去重叠**（各自独占段）
  │ ④ 切段 + concat → 精剪成片
  ▼
data/recut/<id>/trimmed/group<NN>_精剪.mp4        ← 精剪成片（package 的输入）
   ⚠️ **切片来源 = 源视频**（全局时间轴）—— 不是 group<NN>_素材.mp4（局部时间轴）
data/recut/<id>/trimmed/trim_report.json         ← 每组的窗口/时长留痕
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
from liveclip.core.match_result import dedup_dropped_group_ids
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.trim15 import (
    match_level,
    plan_trim_windows,
    split_trim_ranges,
)

__all__ = ["TRIMMED_DIR_REL", "run"]

#: 精剪成片的落盘子目录（选片目录内）。
TRIMMED_DIR_REL = "trimmed"

# ── dense 风格挑句口径（包 E / 2026-12-18 定案；2026-12-19 密度过滤+吸附）──
#: 气口级卖点密度下限（distinct 卖点数 / 气口时长）—— 平均 10s 不足 1 个卖点
#: 即过滤。**替代原「单气口 ≤15s」一刀切**（取证 2 已证「一句多卖点」的超长
#: 气口是常态，≤15s 会把含 4+ 卖点的长气口整句丢掉）。
_DENSE_MIN_DENSITY = 0.10
#: 跨组气口吸附阈值：组内交集占该气口时长 ≥50% ⇒ 整段用（不 clamp 成碎片）；
#: 否则丢弃（该气口主体属于别的组）。**替代原硬 clamp** —— 硬 clamp 会把跨组
#: 气口切成碎片（实测 group36 4.11s 气口 clamp 后只剩 0.69s）。
_GROUP_OVERLAP_KEEP_RATIO = 0.5
#: 每组最少 / 最多含卖点气口数
#: ⚠️ 2026-12-19 放宽：**≥1 个含卖点气口即出片**（原 3 → 1）。取证 2 已证
#: 「一句多卖点」是常态（句 156 一句含 4+ 卖点），硬凑 3 个独立气口会把
#: 卖点集中在 1–2 个气口的组全跳过（包 E 真跑 11/40 = 27.5%）。主判据是
#: 「拼到 ≥18s」，气口数降为次要判据。
_DENSE_MIN_SENTENCES = 1
_DENSE_MAX_SENTENCES = 6
#: 目标总时长（秒）—— 预留 ~20% smartedit 缩水余量（实测约 19–23%）
_DENSE_TARGET_SECONDS = 18.0
#: 成片总时长下限（秒）—— 对齐 B-2 `[steps.package].min_final_duration_seconds=15`
#: （2026-12-19）：挑句层总时长 <15s 必被 package 判 dropped（白花 8 豆/组）⇒
#: 直接跳过不出片。与 short_of_target(<18s) 不冲突：15–18s 仍产出并标注。
_DENSE_MIN_OUT_SECONDS = 15.0
#: 句末标点（半截句判据：去空白后末字符须在此集合内才保留）
_SENTENCE_END_CHARS = "。！？；….!?;"


@dataclasses.dataclass(frozen=True, slots=True)
class _DensePick:
    """dense 挑句结果。

    :param parts: 选中气口的切段区间（容器轴绝对秒；跨组气口按吸附规则整段保留，
        可能略超出组区间）
    :param selling_points_hit: 被选中气口命中的卖点词（组内卖点全集子集，保序）
    """

    parts: tuple[tuple[float, float], ...]
    selling_points_hit: tuple[str, ...]


def _is_complete_sentence(text: str) -> bool:
    """非半截句判据：去空白后末字符是句末标点（``。！？；…`` / ``. ! ? ;``）。"""
    stripped = text.strip()
    return bool(stripped) and stripped[-1] in _SENTENCE_END_CHARS


def _dense_pick_sentences(
    *,
    group: Any,
    sentences: tuple[Any, ...],
    group_start: float,
    group_end: float,
) -> _DensePick:
    """dense 风格挑句：**含卖点的完整气口整段**（不重切、不补闲聊句）。

    口径（包 E 定案）：

    1. 卖点词全集 = ``group.selling_points``（**不是 Top3**）；
    2. 含卖点 = :func:`liveclip.trim15.match_level` 两级判据（复用，不重写）；
    3. 气口级卖点密度 ``distinct 卖点数 / 气口时长 >= 0.10``（2026-12-19 起替代
       「≤15s」上限；distinct 命中数同按 :func:`match_level` 口径，同一卖点重复
       命中只算 1；分母是气口完整时长 ``end - start``）；
    4. 非半截句（句末须有句末标点）；
    5. 按时间升序取 1~6 个，满 6 或（已满 1 且）总时长 ≥18s 即停；不足 1 → 空；
       拼接不足 18s 时仍产出并标 ``short_of_target``（不是「凑不够就跳过」）；
    6. 句 ``(start, end)`` 即切段区间（已是 B-3 换算后的容器轴，不再换算）；
    7. 组边界**吸附**：气口与组区间有交集且组内占比 ≥50% ⇒ 整段用（不 clamp）；
       否则丢弃；吸附后不足 1 个 → 空；
    8. 吸附后 parts 总时长 ``< 15.0s`` → 空（对齐 B-2 成片下限，防产出必 dropped 的组）。
    """
    words = tuple(getattr(group, "selling_points", ()) or ())
    if not words:
        return _DensePick(parts=(), selling_points_hit=())

    ordered = sorted(sentences, key=lambda sentence: (sentence.start, sentence.end))
    candidates: list[tuple[float, float, str]] = []
    for sentence in ordered:
        start = float(sentence.start)
        end = float(sentence.end)
        # 只认与该组区间有交集的气口（组外/别组的句子不拿）；跨边界由下方 clamp 防御
        if end <= group_start or start >= group_end:
            continue
        text = str(sentence.text)
        if not _is_complete_sentence(text):
            continue
        duration = end - start
        if duration <= 0:
            continue
        distinct_hit = sum(1 for word in words if match_level(word, text) > 0)
        if distinct_hit == 0:
            # 原「含卖点」判据（语义不变）
            continue
        if distinct_hit / duration < _DENSE_MIN_DENSITY:
            # 气口级密度过滤（替代 ≤15s 上限）
            continue
        candidates.append((start, end, text))

    picked: list[tuple[float, float, str]] = []
    total = 0.0
    for start, end, text in candidates:
        picked.append((start, end, text))
        total += max(0.0, end - start)
        if len(picked) >= _DENSE_MAX_SENTENCES:
            break
        # ≥1 个含卖点气口即可出片（主判据 = 拼到 ≥18s；满 6 或满 1 且 ≥18s 即停）
        if len(picked) >= _DENSE_MIN_SENTENCES and total >= _DENSE_TARGET_SECONDS:
            break
    if len(picked) < _DENSE_MIN_SENTENCES:
        return _DensePick(parts=(), selling_points_hit=())

    kept: list[tuple[float, float, str]] = []
    for start, end, text in picked:
        overlap = min(end, group_end) - max(start, group_start)
        if overlap <= 0:
            continue
        # 气口主体在组内（≥50%）→ 整段用（保留完整气口，不 clamp 成碎片）
        if overlap / (end - start) >= _GROUP_OVERLAP_KEEP_RATIO:
            kept.append((start, end, text))
        # 否则丢弃（该气口主要属于别的组）
    if len(kept) < _DENSE_MIN_SENTENCES:
        return _DensePick(parts=(), selling_points_hit=())
    parts = [(start, end) for start, end, _text in kept]

    # ⚠️ 对齐 B-2：总时长 <15s 必被 package 判 dropped ⇒ 挑句层直接跳过（省豆）
    if sum(e - s for s, e in parts) < _DENSE_MIN_OUT_SECONDS:
        return _DensePick(parts=(), selling_points_hit=())

    # ⚠️ 命中卖点只按**实际保留的气口**算（吸附丢弃的不算，否则成片没这段却报命中）
    hit: list[str] = []
    for word in words:
        if word in hit:
            continue
        if any(match_level(word, text) > 0 for _s, _e, text in kept):
            hit.append(word)
    return _DensePick(parts=tuple(parts), selling_points_hit=tuple(hit))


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
    analysis_path = seg_dir / "analysis_llm.json"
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
        sentences = parse_transcript_sentences(_read_json(transcript_path))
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

    # ── 同款去重剔除（ADR-038 §4 决策 2）──────────────────────────────
    # match 在 trim15 之前跑；其产物里的 ``dedup.dropped`` 是「同款重复、
    # **不重复剪辑**」的剔除依据。此前没人消费 ⇒ 被丢弃的重复组也出了精剪
    # （2026-12-15 实测：group19 / group25 同款已 drop，仍切了 30MB 成片）。
    dropped_groups = dedup_dropped_group_ids(recut_dir)
    dedup_skipped = sorted(g.style_index for g in kept_groups if g.style_index in dropped_groups)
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
    if not source.exists():
        raise HardFailure(f"缺少源视频 {source}。请先跑 download 步骤")

    sentence_tuples = _sentences_as_tuples(sentences)
    rows: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0
    skipped = 0

    for group in kept_groups:
        style_index = group.style_index
        material = source  # ⚠️ 源视频（全局时间轴）—— 不是局部组素材
        dest = out_dir / f"group{style_index:02d}_精剪.mp4"
        dense_pick: _DensePick | None = None

        if cfg.style == "dense":
            # ── dense 风格：含卖点气口整段（包 E / 2026-12-18）─────────
            dense_pick = _dense_pick_sentences(
                group=group,
                sentences=sentences,
                group_start=group.start,
                group_end=group.end,
            )
            if not dense_pick.parts:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    "组内无合格含卖点完整气口（密度/半截句/跨组吸附/总时长<15s 过滤后为空）—— 跳过（不猜）",
                )
                skipped += 1
                continue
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
            clamped: list[tuple[float, float]] = []
            for start, end in parts:
                s = max(start, group.start)
                e = min(end, group.end)
                if e - s >= 0.5:  # 太短（被 clamp 截没）就不要了
                    clamped.append((s, e))
            if not clamped:
                report.warning(
                    "trim15concat",
                    f"group{style_index:02d}",
                    f"精剪窗口 clamp 到组区间 [{group.start:.1f}, {group.end:.1f}] 后为空 —— 跳过",
                )
                skipped += 1
                continue
            parts = tuple(clamped)

        row = _cut_and_concat(
            material=material,
            dest=dest,
            parts=parts,
            cfg=cfg,
            out_dir=out_dir,
            style_index=style_index,
        )
        if dense_pick is not None:
            row["style"] = "dense"
            row["picked_sentences"] = len(dense_pick.parts)
            row["selling_points_hit"] = list(dense_pick.selling_points_hit)
            picked_seconds = round(sum(e - s for s, e in dense_pick.parts), 3)
            row["picked_seconds"] = picked_seconds
            # 缩水余量目标 ≥18s；凑不够时**标注**并仍产出（不补闲聊句）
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
                "groups_total": len(kept_groups),
                "succeeded": succeeded,
                "failed": failed,
                "skipped": skipped,
                "orphan_groups": [o.style_index for o in orphan_groups],
                "min_selling_points": cfg.min_selling_points,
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
