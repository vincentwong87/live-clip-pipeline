"""步骤：阶段 2 · 文字侧 · **相邻卖点组级**文案 + 术语词表层纠错 + token 用量落盘。

**位置**（ADR-035 续切之后、包装之前）：A-2b 的 dense 话题单元 → 聚类成组 → 每组一条文案。

流程：

```
data/work/<unit_id>/segments/analysis_llm.json   ← A-2b 理解（上游，dense 话题单元）
data/work/<unit_id>/segments/transcript.json     ← A-2a 转写（上游，逐句）
data/work/<unit_id>/segments/plan.json           ← 分段计划（上游，粗切段起点）
  │ ① dense 话题单元 → **相邻卖点组聚类**（gap ≤ 50s **AND** 成片时长 ≤ 60s，**宁拆不并**）
  │ ② **孤组过滤**（卖点并集 < 3 ⇒ 不出文案/成片，**清单落盘不静默丢**）
  │ ③ 组装素材（**脱敏**：含价格/供应商的句子整句剔除；**L3 精简**：只留 dense 区间内）
  │ ④ 逐组调 LLM（MiniMax，文本输入，max_tokens 可配；**卖点只喂 Top3**）
  │ ⑤ **词表层术语纠错**（ADR-027）—— 纠错 + 留痕
  │ ⑥ **机械校验**（basis 落在组区间 + 能在素材里找到对应句）
  │ ⑦ **usage 逐次落盘**（降耗对比的前提）
  ▼
data/work/<unit_id>/segments/copy.json           ← 组级文案
data/work/<unit_id>/segments/copy_usage.json     ← 逐次 token 用量
data/work/<unit_id>/segments/orphan_groups.json  ← 孤组清单（gate 人工复核可见）
```

**粒度 = 相邻卖点组级**（prompt §3.1 / §12.1）：
⚠️ **不再读 `analysis_llm.json` 的 `style_boundaries`** —— 它已被数据复查证伪
（既漏标又错标：款9横跨 628s 塞 13 卖点），是**幻影**。
⇒ 改按 **gap ≤ 50s** 聚类（gap 阈值可配），只依赖已验证的 dense 区间。

**⚠️ 粒度 = dense 话题单元（ADR-035 决策 8.1，2026-12-13 改）**：
切组读的是 A-2b 的 `dense_ranges`（话题单元），**不是** `subclips.json` 的子片段。
理由（RES-027 实测）：一个子片段可能含多个 dense（66 个子片段里 23 个含多个）
⇒ **子片段层的时长闸门会被单片段击穿**（N=60 仍有 9–17 组超限、最长 127.8s）；
改 dense 层后 **零超限**。
⇒ **连带**：素材组装（`build_style_inputs`）与 Top3 卖点
（`select_top_selling_points`）**同步改 dense 粒度** —— 文案组与素材组
必须同一粒度，否则模型拿到的卖点落不到成片区间上。

**孤组过滤**（prompt §17）：卖点并集 `< 3` 的组**不出文案、不出成片**，
但清单**必须落盘**（`orphan_groups.json`）—— **不静默丢**。

**降耗四杠杆**（prompt §9）：`reasoning_effort` 可配（**主杠杆**，
省略 = 服务端默认 max 档）、`max_tokens` 可配（实测不截断取最小）、
模型 ID 可换（轻模型）、**usage 逐次落盘**（否则无从量化降了多少），
外加 **L1 模板静态化**（修 prompt caching）+ **L3 facts 精简** +
**L4 Top-N 卖点**。

**术语纠错只做词表层**（ADR-027 决策 1/2）：机械查表，不做语义判断。
**规则层（LLM 预判 + 人确认）后置** —— 本期不实现，记为 gap。
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from liveclip.copy import (
    AdjacentGroup,
    BasisRef,
    CopyError,
    OrphanGroup,
    RateLimitError,
    StyleCopy,
    TermFix,
    UsageClient,
    apply_cover_forbidden,
    apply_term_fixes,
    build_style_inputs,
    build_style_prompt,
    check_specific_tag,
    check_style_copy,
    detect_material_language,
    group_dense_units_into_adjacent_groups,
    merge_hashtags,
    parse_dense_units,
    parse_style_response,
    parse_transcript_sentences,
    resolve_language,
    scan_cover_forbidden,
    scan_risk,
    split_orphan_groups,
)
from liveclip.core.config import SubCopyConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.dense_merge import dense_source_path
from liveclip.glossary import load_cover_forbidden, load_glossary

__all__ = ["COPY_NAME", "ORPHAN_NAME", "USAGE_NAME", "run"]

#: 文案落盘文件名（场次内 ``segments/`` 下）
COPY_NAME = "copy.json"
#: token 用量落盘文件名（场次内 ``segments/`` 下）
USAGE_NAME = "copy_usage.json"
#: **孤组清单**落盘文件名（场次内 ``segments/`` 下）
#:
#: ⚠️ **为什么单独一个文件，不塞进 `copy.json`** —— `copy.json` 的根节点是
#: **数组**（落盘契约），下游 `package.py` / `run_cover.py` 都按数组遍历
#: （`load_copy_index` 明确要求 `isinstance(payload, list)`）⇒ 改成对象会
#: **直接打断下游**。而孤组是**另一种东西**（被丢弃的组，不是文案）⇒
#: 单独落一个文件最省事、也不动既有契约。
#:
#: ⚠️ **不静默丢**（prompt §17.1）：孤组必须**随产出一起落盘**，
#: gate 人工复核要看得见「哪些组被丢了、为什么丢」。
ORPHAN_NAME = "orphan_groups.json"


def run(
    ws: Workspace,
    cfg: SubCopyConfig,
    report: ReportWriter,
    *,
    client: UsageClient | None = None,
    dry_run: bool = False,
    only_styles: list[int] | None = None,
    hashtag_base: Sequence[str] = (),
) -> StepOutcome:
    """跑一遍**相邻组级**文案生成（阶段 2 · 文字侧）。

    :param ws: 落盘根（场次内聚）
    :param cfg: 本步骤配置
    :param report: 报告写入器
    :param client: LLM 客户端（``(prompt) -> (文本, usage)``）。
        ``None`` ⇒ 用 MiniMax 既有客户端。**注入口**——供离线验证与测试使用。
    :param dry_run: True 时**不调 LLM、不落盘**，只打印将要生成什么
    :param only_styles: **只跑这几组**（``None`` = 全跑）。组号口径 =
        ``style_index`` **==** 打分 ``quality_score.json`` 的 ``group_id``。
        生效位置：**孤组过滤之后、LLM 循环之前** ⇒ 省的是 LLM 调用次数。
        ⚠️ 走的是「**只减工作量、不改产出逻辑**」的路子 —— 聚类/孤组判定
        仍跑全场，**保证选中的组拿到的是全场口径下同一个组**（不因缩量而变）。
    :param hashtag_base: **账号级 hashtag 固定格**（ADR-017 回填）——
        本地拼进最终 ``hashtags``，**不经 LLM**
    """
    seg_dir = ws.segments
    # dense 权威源：有 dense_final.json（快手：analyze 减违禁句）就读它；否则 analysis_llm.json
    analysis_path = dense_source_path(seg_dir)
    transcript_path = seg_dir / "transcript.json"
    plan_path = seg_dir / "plan.json"

    if not analysis_path.exists():
        raise HardFailure(
            f"缺少 dense 分析结果 {analysis_path}。"
            "请先跑 analyze 步骤（快手链路再跑 dense_merge 步骤；ADR-035 决策 8.1：切组读 dense 话题单元）"
        )
    if not transcript_path.exists():
        raise HardFailure(f"缺少转写结果 {transcript_path}。请先跑 asr 步骤")
    if not plan_path.exists():
        raise HardFailure(f"缺少分段计划 {plan_path}。请先跑 segment 步骤")

    try:
        units = parse_dense_units(
            _read_json(analysis_path),
            segment_starts=_load_segment_starts(_read_json(plan_path)),
        )
        sentences = parse_transcript_sentences(_read_json(transcript_path))
    except CopyError as exc:
        raise HardFailure(str(exc)) from exc

    if not units:
        raise HardFailure(f"{analysis_path} 里没有 dense 话题单元 —— 无需生成文案")

    segment_starts = _load_segment_starts(_read_json(plan_path))

    # ── 相邻卖点组聚类（dense 话题单元粒度，双约束 AND）────────────
    # ⚠️ **闸门作用在 dense 层**（ADR-035 决策 8.1）——读的是 A-2b 的
    # `dense_ranges`（话题单元），**不是**子片段。一个子片段可能含多个
    # dense（RES-027：66 个子片段里 23 个含多个）⇒ 子片段层的闸门会被
    # 单片段击穿（N=60 仍有 9–17 组超限、最长 127.8s）。
    # ⚠️ **成片时长 = unit 口径**（组内单元时长和），不是区间跨度。
    groups = group_dense_units_into_adjacent_groups(
        units,
        gap_seconds=cfg.group_gap_seconds,
        max_group_duration=cfg.max_group_duration,
        segment_starts=segment_starts,
    )
    if not groups:
        raise HardFailure("dense 话题单元聚类后没有相邻组 —— 无法生成文案")

    report.warning(
        "subcopy",
        "grouping",
        f"相邻组聚类：{len(units)} 个 dense 话题单元 → **{len(groups)} 个组**"
        f"（gap ≤ {cfg.group_gap_seconds:g}s **AND** 成片时长 ≤ "
        f"{cfg.max_group_duration:g}s，**宁拆不并**）",
        unit_count=len(units),
        group_count=len(groups),
        gap_seconds=cfg.group_gap_seconds,
        max_group_duration=cfg.max_group_duration,
    )

    # ── 孤组过滤（prompt §17.2 第 3 条）──────────────────────────────
    # ⚠️ **判据 = 卖点并集数 < 3**（`len(group.selling_points)`）——
    # **不依赖 `select_top_selling_points` 的兜底抽词**：兜底是从转写文本
    # 抓 n-gram 高频词、不是真卖点，拿它判孤组会把「只有 1 个真卖点」的
    # 组凑成 3 个 ⇒ 判不出来（这正是本条要治的病）。
    # ⚠️ **孤组不产出文案 / 不产出成片**，但**必须落盘**（不静默丢）。
    kept_groups, orphan_groups = split_orphan_groups(
        groups,
        min_selling_points=cfg.min_selling_points,
    )
    if orphan_groups:
        for orphan in orphan_groups:
            report.warning(
                "subcopy",
                f"orphan_{orphan.style_index}",
                f"孤组 {orphan.style_index} 被丢弃（{orphan.reason}）"
                f"｜区间 {orphan.start:.1f}-{orphan.end:.1f}s"
                f"｜卖点 {'、'.join(orphan.selling_points) or '（无）'}"
                f"｜**不产出文案 / 不产出成片**，清单已落盘供人工复核",
                style_index=orphan.style_index,
                segment_id=orphan.segment_id,
                start=orphan.start,
                end=orphan.end,
                selling_points=list(orphan.selling_points),
                unit_count=orphan.unit_count,
            )
        report.warning(
            "subcopy",
            "orphans",
            f"**{len(orphan_groups)} 个孤组被丢弃**（卖点并集 < "
            f"{cfg.min_selling_points}）—— 不出成片，清单见 "
            f"{ORPHAN_NAME}（人工复核可见）",
            orphan_count=len(orphan_groups),
            orphan_indices=[o.style_index for o in orphan_groups],
            min_selling_points=cfg.min_selling_points,
        )
    if not kept_groups:
        raise HardFailure(
            f"聚类后 {len(groups)} 个组**全部是孤组**（卖点并集 < "
            f"{cfg.min_selling_points}）—— 无可产出的文案"
        )

    # ── 只跑选中的组（§25 决策 3 / prompt §31.2）────────────────────
    # ⚠️ **位置必须在孤组过滤之后、LLM 循环之前** —— 孤组先丢（不产文案），
    # 再按选中的组缩量 ⇒ **省的是 LLM 调用次数**，不是切组逻辑。
    # ⚠️ **组号口径**：`style_index` **==** 打分 `quality_score.json` 的
    # `group_id`（`probe_scoring.py` 已确认）⇒ 直接匹配，**不重排、不转 0-based**。
    if only_styles is not None:
        wanted = set(only_styles)
        before = len(kept_groups)
        kept_groups = tuple(g for g in kept_groups if g.style_index in wanted)
        if not kept_groups:
            raise HardFailure(
                f"only_styles={sorted(wanted)} 指定的组**一个都不在可产出的组里**"
                f"（聚类得 {len(groups)} 组、孤组过滤后 {before} 组）—— "
                "请核对组号口径（style_index == quality_score.json 的 group_id）"
            )
        report.warning(
            "subcopy",
            "only_styles",
            f"**只跑选中的 {len(kept_groups)} 组**（only_styles={sorted(wanted)}）"
            f"｜过滤前 {before} 组 ⇒ 少 {before - len(kept_groups)} 次 LLM 调用",
            requested=sorted(wanted),
            kept_before=before,
            kept_after=len(kept_groups),
        )

    materials, empty = build_style_inputs(
        kept_groups,
        sentences,
        units,
        top_n=cfg.top_selling_points,
    )
    if empty:
        report.warning(
            "subcopy",
            "materials",
            f"{len(empty)} 个组没有可用素材（区间内无句或命中禁传内容）：{list(empty)[:10]}",
            skipped=len(empty),
        )
    if not materials:
        raise HardFailure("所有组都没有可用素材 —— 无法生成文案")

    # ── 语言判定（ADR-016 决策 3b 四级链复用）─────────────────────────
    # ⚠️ 2.0 没有 ``analysis._source``（那是开拍 chat 的字段），第 2 级落空 ⇒
    # 第 3 级（转写文本本身）是主力。
    try:
        language, language_source = resolve_language(
            smartedit_lang=cfg.smartedit_lang,
            analysis_language="",
            config_language=cfg.language,
            transcript_language=detect_material_language(sentences),
        )
    except CopyError as exc:
        # ⚠️ **判不出语言 ⇒ 停该场，不猜**（ADR-016 决策 3b）。
        # 语言是**场次属性**，不是组属性 ⇒ 一判不出，全场停。
        raise HardFailure(str(exc)) from exc
    report.warning(
        "subcopy",
        "language",
        f"文案语言 = {language}（判定来源：{language_source}）",
        language=language,
        language_source=language_source,
    )

    glossary = load_glossary(Path(cfg.glossary_path) if cfg.glossary_path else None)
    canonical_terms = glossary.canonical_words()

    # ── 封面禁词表（STD-005 §4.5，标题层）────────────────────────────
    # ⚠️ **与术语表同一份文档**（STD-005），但是**不同用途**：
    # §2 = 错词→正词映射；§4.5 = **禁词表**（只列词，无映射）。
    # ⇒ 绝不能把禁词喂进 `correct_text`（会把「爆款」当错词换掉）。
    # ⚠️ **同一份文档路径**（`cfg.glossary_path`）—— §4.5 与 §2 在同一个 md 里。
    cover_forbidden = load_cover_forbidden(Path(cfg.glossary_path) if cfg.glossary_path else None)

    if dry_run:
        # ⚠️ **dry-run 也覆盖封面禁词**（prompt §13.2 第 4 条）——
        # dry-run 不调 LLM、没有 title 可校验 ⇒ **改为预览「哪些组的卖点
        # 会带出封面禁词」**（那些词一旦被写进 title 就会被标注）。
        # 目的 = **花钱前**就知道风险，不必等真跑完才发现。
        for orphan in orphan_groups:
            print(
                f"[dry-run] ⚠️ 孤组 {orphan.style_index} 将被丢弃"
                f"（{orphan.reason}）｜区间 {orphan.start:.0f}-{orphan.end:.0f}s"
                f"｜卖点 {'、'.join(orphan.selling_points) or '（无）'}"
                f"｜**不出文案、不出成片**"
            )
        for material in materials:
            hits = scan_cover_forbidden(
                "、".join(r.word for r in material.point_refs),
                cover_forbidden,
            )
            hint = f"｜⚠️ 卖点含封面禁词（写进 title 会被标注）：{'、'.join(hits)}" if hits else ""
            print(
                f"[dry-run] 组 {material.style_index} ｜ 段 {material.segment_id} ｜ "
                f"{material.start:.0f}-{material.end:.0f}s ｜ "
                f"{len(material.selling_points)} 个卖点（Top{cfg.top_selling_points}）｜ "
                f"{len(material.sentences)} 句素材{hint}"
            )
        return StepOutcome(
            status="ok",
            exit_code=0,
            message=f"（dry-run）{len(materials)} 个组待生成，语言 {language}",
        )

    llm = client or _make_client(cfg.model, cfg.max_tokens, cfg.reasoning_effort)

    out_path = seg_dir / COPY_NAME
    usage_path = seg_dir / USAGE_NAME

    # ── 续跑：跳过已成功的组 ──────────────────────────────────────────
    # ⚠️ **一次 LLM 调用是真金白银** —— 限流后重跑全量等于重复付费。
    done: dict[int, StyleCopy] = {}
    if cfg.resume and out_path.exists():
        try:
            for row in _read_json_list(out_path):
                index = int(row.get("style_index", 0) or 0)
                done[index] = StyleCopy(
                    style_index=index,
                    style_code=str(row.get("style_code", "") or ""),
                    segment_id=int(row.get("segment_id", 0) or 0),
                    start=float(row.get("start", 0.0) or 0.0),
                    end=float(row.get("end", 0.0) or 0.0),
                    title=str(row.get("title", "") or ""),
                    description=str(row.get("description", "") or ""),
                    hashtags=tuple(str(t) for t in row.get("hashtags", []) or []),
                    specific_tag=str(row.get("specific_tag", "") or ""),
                    basis=tuple(
                        BasisRef(
                            start=float(b.get("start", 0.0) or 0.0),
                            end=float(b.get("end", 0.0) or 0.0),
                            claim=str(b.get("claim", "") or ""),
                        )
                        for b in row.get("basis", []) or []
                        if isinstance(b, dict)
                    ),
                    risk_flags=tuple(str(x) for x in row.get("risk_flags", []) or []),
                    term_fixes=tuple(
                        TermFix(
                            field=str(f.get("field", "")),
                            wrong=str(f.get("wrong", "")),
                            right=str(f.get("right", "")),
                            count=int(f.get("count", 1) or 1),
                        )
                        for f in row.get("term_fixes", []) or []
                        if isinstance(f, dict)
                    ),
                )
        except CopyError:
            done = {}
        if done:
            # ⚠️ **续跑读回的旧文案也要补封面禁词标注**（ADR-016 决策 8）——
            # 旧盘上的 ``risk_flags`` 是**加封面禁词之前**写的（缺标注），
            # 或词表后来又改过 ⇒ **统一重扫一遍 title**，保证两条路径口径一致。
            rescanned = 0
            for index, old in list(done.items()):
                refreshed = apply_cover_forbidden(old, cover_forbidden)
                if refreshed.risk_flags != old.risk_flags:
                    done[index] = refreshed
                    rescanned += 1
            if rescanned:
                report.warning(
                    "subcopy",
                    "resume",
                    f"续跑读回的 {rescanned} 条旧文案**补上了封面禁词标注**"
                    "（旧盘 risk_flags 缺这一层）",
                    rescanned=rescanned,
                )
            report.warning(
                "subcopy",
                "resume",
                f"续跑：跳过已成功的 {len(done)} 个组，只补缺的",
                skipped=len(done),
            )
            materials = tuple(m for m in materials if m.style_index not in done)

    results: list[StyleCopy] = []
    failed = 0
    calls = 0
    usages: list[dict[str, Any]] = []
    started = time.monotonic()

    for material in materials:
        prompt = build_style_prompt(
            material,
            language=language,
            canonical_terms=canonical_terms,
            title_max_chars=cfg.title_max_chars,
            hashtag_base=hashtag_base,
            hashtag_extra_languages=cfg.hashtag_extra_languages,
        )

        generated: StyleCopy | None = None
        last_error = ""
        for attempt in range(cfg.max_retry + 1):
            calls += 1
            try:
                raw, usage = llm(prompt)
            except RateLimitError as exc:
                # ⚠️ **限流 ⇒ 退避，不立刻重试** —— 立刻重试只是再吃一个 429。
                last_error = f"限流：{exc}"
                if attempt < cfg.max_retry:
                    delay = cfg.rate_limit_backoff_seconds * (attempt + 1)
                    report.warning(
                        "subcopy",
                        f"style_{material.style_index}",
                        f"触发限流，退避 {delay:.0f}s 后重试（第 {attempt + 1} 次）",
                        delay_s=delay,
                    )
                    time.sleep(delay)
                    continue
                break
            except Exception as exc:
                last_error = f"调用失败：{exc}"
                continue
            usages.append(
                {
                    "style_index": material.style_index,
                    "model": cfg.model,
                    "reasoning_effort": cfg.reasoning_effort or "max(默认)",
                    "max_tokens": cfg.max_tokens,
                    **usage.to_dict(),
                }
            )
            _write_usage_checkpoint(usage_path, cfg, usages)
            if usage.finish_reason == "length":
                # ⚠️ **被 max_tokens 截断** —— 降耗杠杆的判据（ADR-007 教训：
                # 拍低了会截断，必须实测，不拍脑袋）
                report.warning(
                    "subcopy",
                    f"style_{material.style_index}",
                    f"输出被上限 {cfg.max_tokens} 截断（finish_reason=length） —— 该值偏小",
                    finish_reason=usage.finish_reason,
                    max_tokens=cfg.max_tokens,
                    reasoning_effort=cfg.reasoning_effort or "max(默认)",
                )
            try:
                parsed = parse_style_response(raw, material.style_index)
            except CopyError as exc:
                last_error = str(exc)
                continue
            # ⚠️ **特有词不合规就重试**（ADR-017 回填）—— 带 # / 空格 /
            # 与固定格重复 / 超长 ⇒ 判失败，不落盘。
            ok_tag, why = check_specific_tag(parsed.specific_tag, hashtag_base)
            if not ok_tag:
                last_error = f"特有词不合规：{why}"
                continue
            generated = replace(
                parsed,
                hashtags=merge_hashtags(parsed.specific_tag, hashtag_base),
            )
            last_error = ""
            break

        if generated is None:
            failed += 1
            report.local_failure(
                "subcopy",
                f"style_{material.style_index}",
                f"文案生成失败（已重试 {cfg.max_retry} 次）：{last_error}",
            )
            continue

        # ── 词表层术语纠错（ADR-027）—— 纠错 + 留痕 ────────────────────
        corrected, fixes = apply_term_fixes(
            {
                "title": generated.title,
                "description": generated.description,
            },
            glossary,
        )
        # ⚠️ **固定格不纠错** —— 固定格是**账号级策略**（香云纱/丝绸/新加坡/
        # 马来西亚），术语纠错表里没有它们，纠了反而改掉账号策略。
        # ⇒ 只纠错**特有词**（LLM 产出的那一个）。
        fixed_specific = ""
        if generated.specific_tag:
            fixed_map, tag_hits = apply_term_fixes({"hashtag": generated.specific_tag}, glossary)
            fixed_specific = fixed_map["hashtag"]
            fixes = fixes + tag_hits
        fixed_tags = list(merge_hashtags(fixed_specific, hashtag_base))

        # ⚠️ **basis.claim 也走同一套词表纠错**（扩覆盖范围，纠错逻辑本身不变）——
        # 主张复述主播原话，同样会照抄 ASR 错字（实测 g16 claim 仍写「高织棉」）。
        # 留痕字段名 ``basis[<i>].claim`` 指明是哪条依据被纠。
        fixed_basis = generated.basis
        if generated.basis:
            claim_fields = {
                f"basis[{idx}].claim": basis.claim for idx, basis in enumerate(generated.basis)
            }
            fixed_claims, claim_fixes = apply_term_fixes(claim_fields, glossary)
            if claim_fixes:
                fixed_basis = tuple(
                    replace(basis, claim=fixed_claims[f"basis[{idx}].claim"])
                    for idx, basis in enumerate(generated.basis)
                )
                fixes = fixes + claim_fixes

        item = StyleCopy(
            style_index=material.style_index,
            segment_id=material.segment_id,
            start=material.start,
            end=material.end,
            title=corrected["title"],
            description=corrected["description"],
            hashtags=tuple(fixed_tags),
            specific_tag=fixed_specific,
            basis=fixed_basis,
            term_fixes=tuple(fixes),
        )

        ok, reason = check_style_copy(
            item,
            material,
            title_max_chars=cfg.title_max_chars,
            hashtag_base=hashtag_base,
        )
        if not ok:
            failed += 1
            report.local_failure(
                "subcopy",
                f"style_{material.style_index}",
                f"文案校验不通过：{reason}",
            )
            continue

        flags = scan_risk(f"{item.title}\n{item.description}\n{' '.join(item.hashtags)}")
        # ⚠️ **封面禁词只查 title**（ADR-016 决策 8 / STD-005 §4.5）——
        # 素材层与 description 层**不拦**（视频里能讲）。与 scan_risk 的结果
        # **叠加**（两者独立判断 —— STD-005 §4.5 明确「叠加标注」）。
        # ⚠️ **在术语纠错之后校验** —— 纠错可能改写 title（姆米等），
        # 校验对象必须是**最终落盘的 title**。
        cover_flags = scan_cover_forbidden(item.title, cover_forbidden)
        if cover_flags:
            flags = tuple(flags) + tuple(cover_flags)
            report.warning(
                "subcopy",
                f"style_{item.style_index}",
                f"封面禁词命中 {len(cover_flags)} 项（**标题层，只标注不改写、不硬拦**）："
                f"{'、'.join(cover_flags)}",
                cover_risk_flags=list(cover_flags),
            )
        if flags:
            # ⚠️ **只标注，不改写**（ADR-016 决策 6）
            report.warning(
                "subcopy",
                f"style_{item.style_index}",
                f"合规词表命中 {len(flags)} 项（**只标注，不改写**）：{'、'.join(flags)}",
                risk_flags=list(flags),
            )
        if item.term_fixes:
            # ⚠️ **纠错留痕**（N-13：不静默改）
            detail = "、".join(f"{f.wrong}→{f.right}({f.field})" for f in item.term_fixes)
            report.warning(
                "subcopy",
                f"style_{item.style_index}",
                f"术语词表层纠错 {len(item.term_fixes)} 处：{detail}",
                term_fixes=[f.to_dict() for f in item.term_fixes],
            )

        results.append(
            StyleCopy(
                style_index=item.style_index,
                segment_id=item.segment_id,
                start=item.start,
                end=item.end,
                title=item.title,
                description=item.description,
                hashtags=item.hashtags,
                specific_tag=item.specific_tag,
                basis=item.basis,
                risk_flags=flags,
                term_fixes=item.term_fixes,
            )
        )

        # ⚠️ **每成功一组就增量落盘** —— 实测教训：一次跑 19 组要 30 分钟，
        # 进程被环境杀掉 ⇒ 末尾统一落盘会**丢掉全部已完成的工作**
        # （真金白银的 LLM 调用）。增量落盘 ⇒ 续跑能接上。
        _write_checkpoint(out_path, done, results)

    elapsed = time.monotonic() - started

    # ── 落盘 ──────────────────────────────────────────────────────────
    # ⚠️ **续跑时合并已有结果** —— 否则只补了缺的会把已成功的冲掉。
    merged = sorted(
        {**done, **{item.style_index: item for item in results}}.values(),
        key=lambda x: x.style_index,
    )
    _write_checkpoint(out_path, done, results)

    # ── usage 落盘（降耗对比的前提）─────────────────────────────────
    totals = _sum_usage(usages)
    usage_path.write_text(
        json.dumps(
            {
                "model": cfg.model,
                "reasoning_effort": cfg.reasoning_effort or "max(默认)",
                "max_tokens": cfg.max_tokens,
                "calls": calls,
                "elapsed_s": round(elapsed, 1),
                "totals": totals,
                "usages": usages,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    for item in results:
        report.success(
            "subcopy",
            f"style_{item.style_index}",
            f"文案已生成（title {len(item.title)} 字符，hashtags {len(item.hashtags)} 个，"
            f"basis {len(item.basis)} 条）",
            segment_id=item.segment_id,
            start=item.start,
            end=item.end,
            basis_count=len(item.basis),
            risk_flags=list(item.risk_flags),
            term_fix_count=len(item.term_fixes),
        )

    report.warning(
        "subcopy",
        "summary",
        f"LLM 调用 {calls} 次、耗时 {elapsed:.1f}s、"
        f"token 总量 {totals.get('total_tokens', 0)}"
        f"（输入 {totals.get('input_tokens', 0)} / 输出 {totals.get('output_tokens', 0)}）",
        calls=calls,
        elapsed_s=round(elapsed, 1),
        model=cfg.model,
        reasoning_effort=cfg.reasoning_effort or "max(默认)",
        max_tokens=cfg.max_tokens,
        **totals,
    )

    # ── 孤组清单落盘（prompt §17.2 第 3 条：不静默丢）────────────────
    # ⚠️ **落盘时机在最后** —— 万一中途被 kill，已成功的文案靠增量落盘保住，
    # 但**孤组清单没落** ⇒ 重跑时又会把孤组算一遍（幂等，不花钱）⇒ 可接受。
    orphan_path = seg_dir / ORPHAN_NAME
    _write_orphans(orphan_path, orphan_groups, kept_groups, cfg)

    return StepOutcome(
        status="warn" if failed else "ok",
        exit_code=0,
        artifacts=(out_path, usage_path, orphan_path),
        message=(
            f"文案 {len(merged)} 条（相邻组级）写入 {out_path}"
            f"（本轮新增 {len(results)} 条｜失败 {failed} 个｜"
            f"LLM 调用 {calls} 次、耗时 {elapsed:.1f}s、token {totals.get('total_tokens', 0)}）"
            + (
                f"｜丢弃孤组 {len(orphan_groups)} 个（清单见 {orphan_path.name}）"
                if orphan_groups
                else ""
            )
        ),
    )


def _write_orphans(
    path: Path,
    orphans: Sequence[OrphanGroup],
    kept: Sequence[AdjacentGroup],
    cfg: SubCopyConfig,
) -> None:
    """落盘**孤组清单**（gate 人工复核可见，**不静默丢**）。

    ⚠️ **即使 0 个孤组也落盘** —— 文件存在本身就是一个信号：
    「这一步跑过了、当时没有孤组」，而不是「文件缺失，不知道有没有孤组」。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "min_selling_points": cfg.min_selling_points,
                "group_gap_seconds": cfg.group_gap_seconds,
                "max_group_duration": cfg.max_group_duration,
                "kept_group_count": len(kept),
                "orphan_count": len(orphans),
                "orphan_groups": [orphan.to_dict() for orphan in orphans],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _write_checkpoint(
    path: Path,
    done: dict[int, StyleCopy],
    results: list[StyleCopy],
) -> None:
    """增量落盘文案（合并续跑已有的 + 本轮已成功的）。

    ⚠️ **每成功一组就调一次** —— 长跑被 kill 时，已完成的部分仍在盘上。
    """
    merged = sorted(
        {**done, **{item.style_index: item for item in results}}.values(),
        key=lambda x: x.style_index,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([item.to_dict() for item in merged], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_usage_checkpoint(
    path: Path,
    cfg: SubCopyConfig,
    usages: list[dict[str, Any]],
) -> None:
    """增量落盘 token 用量（用法同上）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "model": cfg.model,
                "reasoning_effort": cfg.reasoning_effort or "max(默认)",
                "max_tokens": cfg.max_tokens,
                "calls": len(usages),
                "totals": _sum_usage(usages),
                "usages": usages,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _sum_usage(usages: list[dict[str, Any]]) -> dict[str, int]:
    """汇总 token 用量。缺失字段按 0（**不猜**）。"""
    totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cached_tokens": 0,
        "total_tokens": 0,
    }
    for row in usages:
        for key in totals:
            totals[key] += int(row.get(key, 0) or 0)
    return totals


def _load_segment_starts(plan: dict[str, Any]) -> dict[int, float]:
    """从 ``plan.json`` 取每段的起始绝对秒。

    **段序号 = ``ledger.segments[]`` 数组下标 + 1**（与 ``prescreen.json``
    的 index 对齐，RES-016 已实测一致）。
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


def _read_json(path: Path) -> dict[str, Any]:
    """读 JSON 对象。失败 ⇒ :class:`CopyError`。"""
    if not path.exists():
        raise CopyError(f"文件不存在：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CopyError(f"JSON 读取失败：{path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise CopyError(f"JSON 根节点必须是对象：{path}")
    return payload


def _read_json_list(path: Path) -> list[dict[str, Any]]:
    """读 JSON 数组（``copy.json``）。失败 ⇒ :class:`CopyError`。"""
    if not path.exists():
        raise CopyError(f"文件不存在：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CopyError(f"JSON 读取失败：{path}: {exc}") from exc
    if not isinstance(payload, list):
        raise CopyError(f"JSON 根节点必须是数组：{path}")
    return [row for row in payload if isinstance(row, dict)]


def _make_client(
    model_id: str,
    max_tokens: int,
    reasoning_effort: str = "",
) -> UsageClient:
    """造 MiniMax 客户端（复用 1.0 的既有通道，**不新增依赖**）。

    ⚠️ **返回 ``(文本, usage)``** —— usage 逐次落盘是降耗对比的前提
    （ADR-016 2.0 修订决策 3）。
    """
    from liveclip.copy import make_usage_client

    # ⚠️ **空串 = 不传** —— 服务端默认 max 档。
    # 传 "max" 与不传等价，但显式写出来更利于读 usage 记录。
    return make_usage_client(
        model_id,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort or None,
    )
