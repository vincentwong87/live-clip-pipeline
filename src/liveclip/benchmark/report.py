"""benchmark 报告生成 —— md（人读）+ json（机读）+ 基线 diff（ADR-051 决策 4）。

**只读重渲染**：``benchmark report`` 从已落盘的指标 json 还原 :class:`EvalResult`
再调 :func:`render_report` —— 不重跑评测、不读生产产物。

落点：``<version_dir>/reports/<version>_<ts>.md`` + 同名 ``.json``（``ts`` 取
``generated_at`` 的 ``%Y%m%d-%H%M%S`` ⇒ 同一结果重渲染覆盖同名文件，幂等）。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from liveclip.benchmark.eval import EvalResult

__all__ = ["LAYER_TITLES", "METRIC_LABELS", "render_markdown", "render_report"]

#: 层标题（顺序即报告顺序）
LAYER_TITLES: dict[str, str] = {
    "selection": "选片层（L1）",
    "lexicon": "词库层（L3）",
    "copy": "文案层（L2）",
    "shape": "形态层（辅助观察）",
    "finishing": "精剪层（L4）",
}

_LAYER_SHORT: dict[str, str] = {
    "selection": "选片 L1",
    "lexicon": "词库 L3",
    "copy": "文案 L2",
    "shape": "形态（辅助）",
    "finishing": "精剪 L4",
}

#: 指标中文名（报告表格用；未收录的 key 原样展示）
METRIC_LABELS: dict[str, str] = {
    # selection
    "gold_annotated": "gold 标注组数",
    "gold_keep": "gold keep 数",
    "gold_drop": "gold drop 数",
    "keep_hit_rate": "gold keep 命中率",
    "candidate_precision": "候选精确率（标注内）",
    "candidate_count": "系统候选数（dedup.kept）",
    "topk_k": "Top-k",
    "topk_overlap": "Top-k 重合度（Jaccard）",
    "topk_recall": "Top-k 召回率",
    "ndcg": "NDCG",
    "avg_rank_of_keep": "gold keep 平均名次",
    "gold_keep_missing_from_scores": "gold keep 未出现在 scoring 排序",
    # lexicon
    "unmatched_count": "未命中词数",
    "unmatched_occurrences": "未命中词出现次数",
    "gold_l3_total": "gold 标注词数",
    "gold_l3_accept": "人判收",
    "gold_l3_reject": "人判不收",
    "gold_l3_reject_rate": "人判不收比例（S-2 候选误报率）",
    "gold_l3_asr_wrong": "人判 ASR 错字",
    "typo_rate": "错字率（对比基线）",
    # copy
    "gold_l2_groups": "gold 标注组数",
    "items_total": "文案项总数",
    "items_usable": "可用项",
    "items_needs_fix": "需改项",
    "items_unusable": "不可用项",
    "gold_usable_rate": "gold 可用率",
    "typo_hits": "错字命中",
    "exaggeration_hits": "夸大命中",
    "issue_counts": "issues 分布",
    # shape
    "trimmed_count": "成片条数",
    "duration_mean": "时长均值(s)",
    "duration_median": "时长中位数(s)",
    "duration_min": "最短(s)",
    "duration_max": "最长(s)",
    "dropped_rate": "dropped 率",
    "selling_point_retention": "卖点保留率",
    "trim_groups_total": "trim 输入组数",
    "trim_succeeded": "trim 成功",
    "trim_failed": "trim 失败",
    "trim_skipped": "trim 跳过",
    # finishing（L4 精剪对错）
    "positive_count": "正片数",
    "positive_correct": "正片判对数",
    "positive_correct_rate": "正片对率",
    "negative_count": "反例数",
    "negative_correct": "反例正确识别数",
    "negative_correct_rate": "反例识别率",
    "selling_complete_missing": "正片卖点缺失数",
    "selling_complete_partial": "正片卖点部分数",
    "has_chitchat": "正片含闲聊数",
}


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:.4f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))
    if isinstance(value, dict):
        if not value:
            return "—"
        return "、".join(f"{k}={v}" for k, v in value.items())
    return str(value)


def _label(key: str) -> str:
    return METRIC_LABELS.get(key, key)


def _layer_table(metrics: dict[str, Any], layer: str) -> list[str]:
    data = metrics.get(layer)
    if not isinstance(data, dict) or not data:
        return ["（无数据）"]
    lines = ["| 指标 | 值 |", "|---|---|"]
    for key, val in data.items():
        lines.append(f"| {_label(key)}（`{key}`） | {_fmt(val)} |")
    return lines


def render_markdown(result: EvalResult) -> str:
    """把 :class:`EvalResult` 渲染成 md 文本（纯函数，不写文件）。"""
    lines: list[str] = [f"# benchmark 评测报告 — {result.benchmark_version}", ""]
    lines.append("- benchmark 版本：`" + result.benchmark_version + "`")
    lines.append("- 剪辑风格：" + (result.style or "未知（manifest 未记录 style）"))
    lines.append("- 生成时间：" + result.generated_at)
    lines.append("- 代码版本：" + (result.code_version or "未知（非 git 目录）"))
    lines.append(
        "- 配置指纹：" + ("sha256:" + result.config_sha256 if result.config_sha256 else "未知")
    )
    lines.append("- 基线：" + (result.baseline_dir or "无"))
    lines.append("")

    # ── 结论 ────────────────────────────────────────────────────────────
    lines.append("## 结论")
    lines.append("")
    lines.append("| 层 | 结论 | 样本量 | 最少样本 | 说明 |")
    lines.append("|---|---|---|---|---|")
    layers_obj = result.conclusions.get("layers", {})
    for layer in ("selection", "lexicon", "copy", "shape", "finishing"):
        info = layers_obj.get(layer, {})
        lines.append(
            f"| {_LAYER_SHORT[layer]} | {info.get('conclusion', '—')} | "
            f"{_fmt(info.get('sample'))} | {_fmt(info.get('min_samples'))} | "
            f"{info.get('reason', '')} |"
        )
    lines.append("")
    lines.append(
        f"**总评：{result.conclusions.get('overall', '不可判')}** —— "
        f"{result.conclusions.get('overall_reason', '')}"
    )
    lines.append("")

    # ── 三层指标 ────────────────────────────────────────────────────────
    lines.append("## 三层指标（跨场聚合）")
    lines.append("")
    for layer in ("selection", "lexicon", "copy"):
        lines.append(f"### {LAYER_TITLES[layer]}")
        lines.append("")
        lines.extend(_layer_table(result.metrics, layer))
        lines.append("")

    lines.append("## 形态层（辅助观察，不参与通过/退化判定）")
    lines.append("")
    lines.extend(_layer_table(result.metrics, "shape"))
    lines.append("")

    lines.append("## 精剪层（L4）（辅助观察，不参与判定）")
    lines.append("")
    lines.extend(_layer_table(result.metrics, "finishing"))
    lines.append("")

    # ── 基线 diff ───────────────────────────────────────────────────────
    lines.append("## 与基线 diff")
    lines.append("")
    if result.diff and result.diff.get("style_mismatch"):
        lines.append(
            f"> ⚠️ {result.diff.get('reason', '跨风格不可比')} —— 数值仅供参照，结论强制「不可判」。"
        )
        lines.append("")
    if result.diff and isinstance(result.diff.get("rows"), list) and result.diff["rows"]:
        lines.append("| 层 | 指标 | 基线 | 当前 | 变化 | 方向 | 判定 |")
        lines.append("|---|---|---|---|---|---|---|")
        for row in result.diff["rows"]:
            layer = str(row.get("layer", ""))
            metric = str(row.get("metric", ""))
            lines.append(
                f"| {_LAYER_SHORT.get(layer, layer)} | {_label(metric)} | "
                f"{_fmt(row.get('baseline'))} | {_fmt(row.get('current'))} | "
                f"{_fmt(row.get('delta'))} | {row.get('direction_label', '')} | "
                f"{row.get('verdict', '')} |"
            )
    else:
        lines.append("无基线对比（首次运行或基线不可读）⇒ 结论不可判。")
    lines.append("")

    # ── LLM 评测 ────────────────────────────────────────────────────────
    llm = result.llm_eval
    lines.append("## LLM 评测（默认关闭）")
    lines.append("")
    lines.append(f"- 状态：`{llm.get('status', 'disabled')}`（enabled={llm.get('enabled')}）")
    lines.append(f"- 模型：{llm.get('model', '—')}")
    lines.append(
        f"- 预算上限：max_tokens_per_run={_fmt(llm.get('max_tokens_per_run'))}，"
        f"max_calls={_fmt(llm.get('max_calls'))}（建议初值，待 03 实测标定）"
    )
    lines.append(f"- 说明：{llm.get('note', '')}")
    lines.append("")

    # ── 各场次明细 ──────────────────────────────────────────────────────
    lines.append("## 各场次明细")
    lines.append("")
    if result.sessions:
        header = (
            "| 场次 | L1 样本 | L3 样本 | L2 样本 | keep 命中率 | Top-k 重合 | NDCG | "
            "平均名次 | 未命中词 | 文案可用率 | 成片数 | dropped 率 |"
        )
        lines.append(header)
        lines.append("|" + "---|" * 12)
        for s in result.sessions:
            gs = s.get("gold_samples", {})
            sel = s.get("selection", {})
            lex = s.get("lexicon", {})
            cpy = s.get("copy", {})
            shp = s.get("shape", {})
            lines.append(
                f"| {s.get('session_id', '')} | {_fmt(gs.get('L1'))} | {_fmt(gs.get('L3'))} | "
                f"{_fmt(gs.get('L2'))} | {_fmt(sel.get('keep_hit_rate'))} | "
                f"{_fmt(sel.get('topk_overlap'))} | {_fmt(sel.get('ndcg'))} | "
                f"{_fmt(sel.get('avg_rank_of_keep'))} | {_fmt(lex.get('unmatched_count'))} | "
                f"{_fmt(cpy.get('gold_usable_rate'))} | {_fmt(shp.get('trimmed_count'))} | "
                f"{_fmt(shp.get('dropped_rate'))} |"
            )
    else:
        lines.append("（该版本没有场次）")
    lines.append("")

    # ── 备注 ────────────────────────────────────────────────────────────
    if result.notes:
        lines.append("## 备注")
        lines.append("")
        for note in result.notes:
            lines.append(f"- {note}")
        lines.append("")

    return "\n".join(lines) + "\n"


def _report_stem(result: EvalResult) -> str:
    try:
        ts = datetime.fromisoformat(result.generated_at).strftime("%Y%m%d-%H%M%S")
    except ValueError:
        safe = "".join(ch for ch in result.generated_at if ch.isalnum() or ch in "-_")
        ts = safe or "unknown"
    return f"{result.benchmark_version}_{ts}"


def render_report(result: EvalResult) -> tuple[Path, Path]:
    """把结果落盘为 md + json，返回 ``(md_path, json_path)``（覆盖同名，幂等）。"""
    report_dir = Path(result.report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = _report_stem(result)
    md_path = report_dir / f"{stem}.md"
    json_path = report_dir / f"{stem}.json"
    json_path.write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_markdown(result), encoding="utf-8")
    return md_path, json_path
