"""benchmark 评测内核 —— 三层确定性指标 + 基线 diff + LLM 评分接口（ADR-051 决策 5/6）。

**评测隔离**：只读生产产物（``data/sessions`` / ``data/recut`` / ``data/ledger``），
**不写任何生产目录**、不调开拍（不烧豆）；产出只落 ``<version_dir>/reports/`` 与
``<version_dir>/baseline/``。

**确定性优先级**：选片 / 词库 / 文案 / 形态 / 精剪（L4 静态快照）五组指标全部由生产产物 + gold 纯计算得出
（不调 LLM、不依赖随机数）⇒ 同一版本连跑两次指标 json 逐字段一致。

**LLM 文案评分**：接口预留、**默认关闭**（``[benchmark.llm_eval] enabled=false``）；
预算上限字段已在 config 落位（建议值，待 03 实测标定）；开启但未注入 scorer 时指标
如实记 ``None`` + 不可判，不伪造结果。

**结论三元**：``通过 / 退化 / 不可判``。任一层 gold 样本量 < :data:`MIN_GOLD_SAMPLES`
⇒ 该层如实「不可判」（不硬凑结论，ADR-051「最可能错的地方」第 1 条）。
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from liveclip.benchmark.label import L2_FIELDS, L2_USABLE, l2_copy_source, load_gold
from liveclip.benchmark.manifest import ManifestError, load_manifest
from liveclip.core.config import BenchmarkLlmEvalConfig, load_benchmark_llm_config

__all__ = [
    "DEFAULT_TOP_K",
    "MIN_GOLD_SAMPLES",
    "EvalError",
    "EvalResult",
    "compute_conclusions",
    "compute_diff",
    "copy_metrics",
    "finishing_metrics",
    "lexicon_metrics",
    "run_eval",
    "selection_metrics",
    "shape_metrics",
]

#: 任一层 gold 样本量 < 此值 ⇒ 该层结论「不可判」（ADR-051：样本太少不硬凑）
MIN_GOLD_SAMPLES = 5
#: 未配置 match.params.keep_top_n 时的 Top-k 默认（与 match 默认一致）
DEFAULT_TOP_K = 5

_BUSINESS_TZ = timezone(timedelta(hours=8))
_EPS = 1e-9

#: 计数类指标（跨场求和）；其余数值类跨场取简单平均
_SUM_KEYS = frozenset(
    {
        "gold_annotated",
        "gold_keep",
        "gold_drop",
        "candidate_count",
        "gold_keep_missing_from_scores",
        "unmatched_count",
        "unmatched_occurrences",
        "gold_l3_total",
        "gold_l3_accept",
        "gold_l3_reject",
        "gold_l3_asr_wrong",
        "gold_l2_groups",
        "items_total",
        "items_usable",
        "items_needs_fix",
        "items_unusable",
        "typo_hits",
        "exaggeration_hits",
        "trimmed_count",
        "trim_groups_total",
        "trim_succeeded",
        "trim_failed",
        "trim_skipped",
        "positive_count",
        "positive_correct",
        "negative_count",
        "negative_correct",
        "selling_complete_missing",
        "selling_complete_partial",
        "has_chitchat",
    }
)

#: 计入结论判定的指标方向（+1 越高越好；-1 越低越好；未列出 = 观察项，不参与通过/退化）
_DIRECTION: dict[tuple[str, str], int] = {
    ("selection", "keep_hit_rate"): 1,
    ("selection", "candidate_precision"): 1,
    ("selection", "topk_overlap"): 1,
    ("selection", "topk_recall"): 1,
    ("selection", "ndcg"): 1,
    ("selection", "avg_rank_of_keep"): -1,
    ("lexicon", "unmatched_count"): -1,
    ("copy", "gold_usable_rate"): 1,
    ("copy", "items_needs_fix"): -1,
    ("copy", "items_unusable"): -1,
    ("copy", "typo_hits"): -1,
    ("copy", "exaggeration_hits"): -1,
    ("shape", "selling_point_retention"): 1,
    ("finishing", "positive_correct_rate"): 1,
    ("finishing", "negative_correct_rate"): 1,
}

_DIRECTION_LABEL = {1: "越高越好", -1: "越低越好", 0: "观察项"}

#: 各层「样本量」取自哪个指标
_SAMPLE_KEY = {
    "selection": "gold_annotated",
    "lexicon": "gold_l3_total",
    "copy": "gold_l2_groups",
    "finishing": "positive_count",
}
_JUDGED_LAYERS: tuple[str, ...] = ("selection", "lexicon", "copy")
_ALL_LAYERS: tuple[str, ...] = ("selection", "lexicon", "copy", "shape", "finishing")

#: 反例 group_id 偏移（对齐 ``label.py`` 的 ``_NEGATIVE_GROUP_OFFSET``）：
#: 反例 ``group_id = 1000 + 原组号`` ⇒ ``group_id >= 1000`` 即反例。
#: L4（``finishing_metrics``）与 L2（``copy_metrics``）共用同一口径
#: （``label.py`` 的 ``_NEGATIVE_GROUP_OFFSET = 1000`` 全局唯一）。
_L4_NEGATIVE_OFFSET = 1000


class EvalError(ValueError):
    """评测参数 / 产物定位失败。"""


@dataclass(frozen=True, slots=True)
class EvalResult:
    """一次评测的完整结果（可落 json、可反序列化重渲染）。"""

    benchmark_version: str
    generated_at: str
    version_dir: str
    report_dir: str
    code_version: str | None
    config_sha256: str | None
    baseline_dir: str | None
    sessions: tuple[dict[str, Any], ...]
    metrics: dict[str, Any]
    diff: dict[str, Any] | None
    conclusions: dict[str, Any]
    llm_eval: dict[str, Any]
    notes: tuple[str, ...]
    style: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "benchmark_version": self.benchmark_version,
            "style": self.style,
            "generated_at": self.generated_at,
            "version_dir": self.version_dir,
            "report_dir": self.report_dir,
            "code_version": self.code_version,
            "config_sha256": self.config_sha256,
            "baseline_dir": self.baseline_dir,
            "sessions": [dict(s) for s in self.sessions],
            "metrics": self.metrics,
            "diff": self.diff,
            "conclusions": self.conclusions,
            "llm_eval": self.llm_eval,
            "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> EvalResult:
        """从报告 json 还原（``benchmark report`` 只读重渲染用）。"""
        try:
            return cls(
                benchmark_version=str(payload["benchmark_version"]),
                generated_at=str(payload["generated_at"]),
                version_dir=str(payload["version_dir"]),
                report_dir=str(payload["report_dir"]),
                code_version=_opt_str(payload.get("code_version")),
                config_sha256=_opt_str(payload.get("config_sha256")),
                baseline_dir=_opt_str(payload.get("baseline_dir")),
                sessions=tuple(dict(s) for s in _list_of_dicts(payload.get("sessions"))),
                metrics=_dict_field(payload.get("metrics")),
                diff=_opt_dict(payload.get("diff")),
                conclusions=_dict_field(payload.get("conclusions")),
                llm_eval=_dict_field(payload.get("llm_eval")),
                notes=tuple(str(x) for x in payload.get("notes", []) if isinstance(x, str)),
                style=_opt_str(payload.get("style")),
            )
        except (KeyError, TypeError) as exc:
            raise EvalError(f"报告 json 结构非法：{exc}") from exc


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _dict_field(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"期望 dict，实际 {type(value).__name__}")
    return dict(value)


def _opt_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TypeError(f"期望 dict/None，实际 {type(value).__name__}")
    return dict(value)


def _list_of_dicts(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise TypeError(f"期望 list，实际 {type(value).__name__}")
    return [dict(x) for x in value if isinstance(x, dict)]


def _round(value: float | None, nd: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    out = round(value, nd)
    return 0.0 if out == 0 else out


def _safe_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _prefer_snapshot(snap_dir: Path, prod: Path, rel: str) -> Path:
    """快照优先（ADR-055）：``snap_dir/rel`` 存在则用它，否则回退生产产物 ``prod``。"""
    snap = snap_dir / rel
    return snap if snap.is_file() else prod


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _match_kept(match: dict[str, Any] | None) -> set[int] | None:
    if not isinstance(match, dict):
        return None
    dedup = match.get("dedup")
    if not isinstance(dedup, dict):
        return None
    kept = dedup.get("kept")
    if not isinstance(kept, list):
        return None
    out: set[int] = set()
    for v in kept:
        if isinstance(v, bool):
            continue
        try:
            out.add(int(v))
        except (TypeError, ValueError):
            continue
    return out


def _match_top_k(match: dict[str, Any] | None) -> int:
    if isinstance(match, dict):
        params = match.get("params")
        if isinstance(params, dict):
            k = _as_int(params.get("keep_top_n"))
            if k is not None and k > 0:
                return k
    return DEFAULT_TOP_K


# ── 四组指标（纯函数，输入均为已解析 dict/list，便于 fixture 单测）──────────


def selection_metrics(
    scores: list[Any] | None,
    gold_l1: list[dict[str, Any]],
    match: dict[str, Any] | None = None,
    *,
    top_k: int | None = None,
) -> dict[str, Any]:
    """选片层指标：gold keep 命中率、Top-k 重合度、NDCG / 平均名次。

    - ``gold keep 命中率`` = ``|系统候选 ∩ gold_keep| / |gold_keep|``；系统候选 =
      ``match.dedup.kept``（最终出片候选集）；match 未跑 ⇒ ``None``
    - ``Top-k 重合度`` = Jaccard(``scoring 排序前 k``, ``gold_keep``)；``k`` 优先取
      ``match.params.keep_top_n``，否则 :data:`DEFAULT_TOP_K`
    - ``NDCG``：仅对已标注组排序，二元相关性（keep=1 / drop=0），全序 DCG/IDCG
    - ``平均名次``：gold keep 组在 scoring 全序里的 1-based 平均名次（越低越好）
    """
    gold_keep = sorted(
        {
            int(r["group_id"])
            for r in gold_l1
            if isinstance(r.get("group_id"), int)
            and not isinstance(r.get("group_id"), bool)
            and r.get("keep") == "keep"
        }
    )
    gold_drop = sorted(
        {
            int(r["group_id"])
            for r in gold_l1
            if isinstance(r.get("group_id"), int)
            and not isinstance(r.get("group_id"), bool)
            and r.get("keep") == "drop"
        }
    )
    keep_set = set(gold_keep)
    annotated = keep_set | set(gold_drop)

    ranked: list[tuple[float, int]] = []
    if scores is not None:
        for row in scores:
            if not isinstance(row, dict):
                continue
            gid = row.get("group_id")
            if isinstance(gid, bool) or not isinstance(gid, int):
                continue
            score = _as_float(row.get("final_score"))
            if score is None:
                score = _as_float(row.get("quality_score"))
            ranked.append((score if score is not None else 0.0, gid))
    ranked.sort(key=lambda t: (-t[0], t[1]))
    ranked_ids = [gid for _, gid in ranked]

    k_default = _match_top_k(match)
    if top_k is not None:
        k_default = top_k
    k = max(0, min(k_default, len(ranked_ids)))
    topk = ranked_ids[:k]

    out: dict[str, Any] = {
        "gold_annotated": len(annotated),
        "gold_keep": len(gold_keep),
        "gold_drop": len(gold_drop),
        "keep_hit_rate": None,
        "candidate_precision": None,
        "candidate_count": None,
        "topk_k": k,
        "topk_overlap": None,
        "topk_recall": None,
        "ndcg": None,
        "avg_rank_of_keep": None,
        "gold_keep_missing_from_scores": len(keep_set - set(ranked_ids)),
    }

    candidates = _match_kept(match)
    if candidates is not None:
        out["candidate_count"] = len(candidates)
        if keep_set:
            out["keep_hit_rate"] = _round(len(candidates & keep_set) / len(keep_set))
        annotated_candidates = candidates & annotated
        if annotated_candidates:
            out["candidate_precision"] = _round(
                len(annotated_candidates & keep_set) / len(annotated_candidates)
            )

    if keep_set and topk:
        inter = len(set(topk) & keep_set)
        union = len(set(topk) | keep_set)
        out["topk_overlap"] = _round(inter / union) if union else None
        out["topk_recall"] = _round(inter / len(keep_set))

    # NDCG：只对已标注组排序（未标注组的观感未知，不参与惩罚）
    ranked_annotated = [gid for gid in ranked_ids if gid in annotated]
    rels = [1.0 if gid in keep_set else 0.0 for gid in ranked_annotated]
    dcg = sum(rel / math.log2(i + 2) for i, rel in enumerate(rels))
    ideal = sorted(rels, reverse=True)
    idcg = sum(rel / math.log2(i + 2) for i, rel in enumerate(ideal))
    if idcg > 0:
        out["ndcg"] = _round(dcg / idcg)

    positions = {gid: i + 1 for i, gid in enumerate(ranked_ids)}
    ranks = [positions[gid] for gid in gold_keep if gid in positions]
    if ranks:
        out["avg_rank_of_keep"] = _round(sum(ranks) / len(ranks))
    return out


def lexicon_metrics(
    unmatched: Any | None,
    gold_l3: list[dict[str, Any]],
) -> dict[str, Any]:
    """词库层指标：未命中词数 + L3 人审统计（S-2 候选误报率 = 人判不收比例）。

    ⚠️ **错字率对比基线**：2.1 的 ``s1_baseline.json`` 随 ``data/spike/`` 清理已不在
    ⇒ ``typo_rate`` 如实记 ``None``（只报未命中词数，不硬凑基线）。
    """
    unmatched_count: int | None = None
    occurrences: int | None = None
    if isinstance(unmatched, list):
        unmatched_count = len(unmatched)
        occ = 0
        for row in unmatched:
            if isinstance(row, dict):
                c = _as_int(row.get("count"))
                occ += c if c is not None else 1
            else:
                occ += 1
        occurrences = occ

    total = len(gold_l3)
    accept = sum(1 for r in gold_l3 if r.get("decision") == "收")
    reject = sum(1 for r in gold_l3 if r.get("decision") == "不收")
    asr_wrong = sum(1 for r in gold_l3 if r.get("asr_wrong") is True)
    return {
        "unmatched_count": unmatched_count,
        "unmatched_occurrences": occurrences,
        "gold_l3_total": total,
        "gold_l3_accept": accept,
        "gold_l3_reject": reject,
        "gold_l3_reject_rate": _round(reject / total) if total else None,
        "gold_l3_asr_wrong": asr_wrong,
        "typo_rate": None,
    }


def copy_metrics(gold_l2: list[dict[str, Any]]) -> dict[str, Any]:
    """文案层指标：gold 可用率、需改/不可用项数、错字/夸大命中数。

    反例 ``group_id >= _L4_NEGATIVE_OFFSET``（对齐 L4 ``finishing_metrics`` 与
    ``label.py`` 的 ``_NEGATIVE_GROUP_OFFSET = 1000``，即 ``group_id = 1000 + 原组号``）
    **不进入正常项统计**（不计入 ``gold_l2_groups`` / ``items_*`` / ``issue_counts``），
    单独统计为 ``negative_count`` / ``negative_correct`` / ``negative_correct_rate``
    （与 L4 反例口径同构：反例被识别 = 被判出问题）。
    缺 ``group_id`` 的行按正片统计（向后兼容旧 gold）。
    """
    usable = 0
    needs_fix = 0
    unusable = 0
    typo_hits = 0
    exaggeration_hits = 0
    issue_counts: dict[str, int] = {}
    positive_groups = 0
    negative_count = 0
    negative_correct = 0
    for row in gold_l2:
        gid = _as_int(row.get("group_id"))
        issues = row.get("issues")
        if gid is not None and gid >= _L4_NEGATIVE_OFFSET:
            negative_count += 1
            flagged = any(row.get(field) == L2_USABLE[2] for field in L2_FIELDS) or (
                isinstance(issues, list) and any("卖点不成立" in str(x) for x in issues)
            )
            if flagged:
                negative_correct += 1
            continue
        positive_groups += 1
        for field in L2_FIELDS:
            val = row.get(field)
            if val == L2_USABLE[0]:
                usable += 1
            elif val == L2_USABLE[1]:
                needs_fix += 1
            elif val == L2_USABLE[2]:
                unusable += 1
        if isinstance(issues, list):
            for issue in issues:
                text = str(issue).strip()
                if not text:
                    continue
                issue_counts[text] = issue_counts.get(text, 0) + 1
                if "错字" in text:
                    typo_hits += 1
                if "夸大" in text:
                    exaggeration_hits += 1
    total = usable + needs_fix + unusable
    return {
        "gold_l2_groups": positive_groups,
        "items_total": total,
        "items_usable": usable,
        "items_needs_fix": needs_fix,
        "items_unusable": unusable,
        "gold_usable_rate": _round(usable / total) if total else None,
        "typo_hits": typo_hits,
        "exaggeration_hits": exaggeration_hits,
        "issue_counts": issue_counts,
        "negative_count": negative_count,
        "negative_correct": negative_correct,
        "negative_correct_rate": (
            _round(negative_correct / negative_count) if negative_count else None
        ),
    }


def shape_metrics(
    _scores: list[dict[str, Any]] | None,
    match: dict[str, Any] | None,
    trim: dict[str, Any] | None,
    checklist: dict[str, Any] | None,
) -> dict[str, Any]:
    """形态层（辅助观察）：成片时长分布、dropped 率、卖点保留率。"""
    durations: list[float] = []
    rows = trim.get("rows") if isinstance(trim, dict) else None
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict) or row.get("status") != "ok":
                continue
            dur = _as_float(row.get("duration"))
            if dur is not None:
                durations.append(dur)
    durations.sort()
    mean = sum(durations) / len(durations) if durations else None
    median: float | None = None
    if durations:
        mid = len(durations) // 2
        if len(durations) % 2 == 1:
            median = durations[mid]
        else:
            median = (durations[mid - 1] + durations[mid]) / 2

    dropped_rate: float | None = None
    if isinstance(match, dict) and isinstance(match.get("dedup"), dict):
        dedup = match["dedup"]
        kept = dedup.get("kept")
        dropped = dedup.get("dropped")
        if isinstance(kept, list) and isinstance(dropped, list):
            denom = len(kept) + len(dropped)
            if denom > 0:
                dropped_rate = _round(len(dropped) / denom)

    # 卖点保留率（dense 口径）：trim 命中卖点数 / 该组卖点并集（quality_checklist）
    sp_map: dict[int, set[str]] = {}
    if isinstance(checklist, dict):
        cl = checklist.get("checklist")
        if isinstance(cl, list):
            for item in cl:
                if not isinstance(item, dict):
                    continue
                gid = _as_int(item.get("group"))
                sps = item.get("selling_points")
                if gid is None or not isinstance(sps, list):
                    continue
                sp_map[gid] = {str(s) for s in sps if str(s).strip()}
    matched_total = 0
    sp_denom = 0
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict) or row.get("status") != "ok":
                continue
            gid = _as_int(row.get("group"))
            hits = row.get("selling_points_hit")
            if gid is None or gid not in sp_map or not isinstance(hits, list):
                continue
            expected = sp_map[gid]
            if not expected:
                continue
            matched_total += len({str(h) for h in hits} & expected)
            sp_denom += len(expected)
    retention = _round(matched_total / sp_denom) if sp_denom else None

    def _tcount(key: str) -> int:
        if not isinstance(trim, dict):
            return 0
        return _as_int(trim.get(key)) or 0

    return {
        "trimmed_count": len(durations),
        "duration_mean": _round(mean),
        "duration_median": _round(median),
        "duration_min": _round(min(durations)) if durations else None,
        "duration_max": _round(max(durations)) if durations else None,
        "dropped_rate": dropped_rate,
        "selling_point_retention": retention,
        "trim_groups_total": _tcount("groups_total"),
        "trim_succeeded": _tcount("succeeded"),
        "trim_failed": _tcount("failed"),
        "trim_skipped": _tcount("skipped"),
    }


def finishing_metrics(gold_l4: list[dict[str, Any]]) -> dict[str, Any]:
    """精剪层（L4）指标：正片对率 + 反例正确识别率 + 失败形态计数。

    静态质量快照观察层（没有 AI 预测可对账）；反例 ``group_id >= 1000``
    （对齐 ``label.py`` 的 ``_NEGATIVE_GROUP_OFFSET = 1000``），其余为正片。
    """
    positive_count = 0
    positive_correct = 0
    negative_count = 0
    negative_correct = 0
    selling_complete_missing = 0
    selling_complete_partial = 0
    has_chitchat = 0
    for row in gold_l4:
        gid = _as_int(row.get("group_id"))
        if gid is None:
            continue
        verdict = row.get("verdict")
        if gid >= _L4_NEGATIVE_OFFSET:
            negative_count += 1
            if verdict == "错":
                negative_correct += 1
            continue
        positive_count += 1
        if verdict == "对":
            positive_correct += 1
        if row.get("selling_complete") == "缺失":
            selling_complete_missing += 1
        elif row.get("selling_complete") == "部分":
            selling_complete_partial += 1
        if row.get("no_chitchat") is False:
            has_chitchat += 1
    return {
        "positive_count": positive_count,
        "positive_correct": positive_correct,
        "positive_correct_rate": (
            _round(positive_correct / positive_count) if positive_count else None
        ),
        "negative_count": negative_count,
        "negative_correct": negative_correct,
        "negative_correct_rate": (
            _round(negative_correct / negative_count) if negative_count else None
        ),
        "selling_complete_missing": selling_complete_missing,
        "selling_complete_partial": selling_complete_partial,
        "has_chitchat": has_chitchat,
    }


def _aggregate(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    """跨场聚合：计数类求和，其余数值取场次简单平均；``issue_counts`` 求和合并。"""
    out: dict[str, Any] = {}
    for layer in _ALL_LAYERS:
        layer_out: dict[str, Any] = {}
        keys: list[str] = []
        for s in sessions:
            layer_data = s.get(layer)
            if isinstance(layer_data, dict):
                for k in layer_data:
                    if k not in keys:
                        keys.append(k)
        for key in keys:
            vals = [
                (s.get(layer) or {}).get(key) if isinstance(s.get(layer), dict) else None
                for s in sessions
            ]
            if any(isinstance(v, dict) for v in vals):
                merged: dict[str, int] = {}
                for v in vals:
                    if isinstance(v, dict):
                        for kk, vv in v.items():
                            if isinstance(vv, int) and not isinstance(vv, bool):
                                merged[str(kk)] = merged.get(str(kk), 0) + vv
                layer_out[key] = merged
                continue
            nums = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if not nums:
                layer_out[key] = None
                continue
            if key in _SUM_KEYS:
                layer_out[key] = int(sum(nums))
            elif all(isinstance(n, int) for n in nums):
                layer_out[key] = _round(sum(nums) / len(nums), 2)
            else:
                layer_out[key] = _round(sum(float(n) for n in nums) / len(nums))
        out[layer] = layer_out
    return out


# ── 基线 diff 与结论三元 ────────────────────────────────────────────────────


def compute_diff(
    current_metrics: dict[str, Any],
    baseline_metrics: dict[str, Any],
) -> dict[str, Any]:
    """当前指标 vs 基线指标逐项对比（只比数值型、两边都非 None 的指标）。

    跨风格（``metrics["style"]`` 两边都是字符串且不相等）⇒ 数值 diff 仍列出，
    但判定行 verdict 强制「不可判」（ADR-054 决策 3：diff 只在同风格内可比），
    ``style_mismatch=True`` 由 :func:`compute_conclusions` 转成结论三元「不可判」。
    """
    cur_style = current_metrics.get("style")
    base_style = baseline_metrics.get("style")
    cross_style = (
        isinstance(cur_style, str) and isinstance(base_style, str) and cur_style != base_style
    )
    rows: list[dict[str, Any]] = []
    for layer in _ALL_LAYERS:
        cur_layer = current_metrics.get(layer)
        base_layer = baseline_metrics.get(layer)
        if not isinstance(cur_layer, dict) or not isinstance(base_layer, dict):
            continue
        for key, cur in cur_layer.items():
            base = base_layer.get(key)
            cur_num = _as_float(cur) if not isinstance(cur, int) else float(cur)
            base_num = _as_float(base) if not isinstance(base, int) else float(base)
            if cur_num is None or base_num is None:
                continue
            direction = _DIRECTION.get((layer, key), 0)
            delta = cur_num - base_num
            if direction == 0:
                verdict = "观察"
            elif abs(delta) <= _EPS:
                verdict = "持平"
            elif (delta > 0) == (direction > 0):
                verdict = "改善"
            else:
                verdict = "退化"
            cur_out: int | float | None = (
                int(cur) if isinstance(cur, int) and not isinstance(cur, bool) else _round(cur_num)
            )
            base_out: int | float | None = (
                int(base)
                if isinstance(base, int) and not isinstance(base, bool)
                else _round(base_num)
            )
            delta_out: int | float | None = (
                int(cur - base)
                if isinstance(cur, int)
                and isinstance(base, int)
                and not isinstance(cur, bool)
                and not isinstance(base, bool)
                else _round(delta)
            )
            if cross_style and direction != 0:
                verdict = "不可判"
            rows.append(
                {
                    "layer": layer,
                    "metric": key,
                    "baseline": base_out,
                    "current": cur_out,
                    "delta": delta_out,
                    "direction": direction,
                    "direction_label": _DIRECTION_LABEL[direction],
                    "verdict": verdict,
                }
            )
    out: dict[str, Any] = {
        "rows": rows,
        "style_mismatch": cross_style,
        "style": {
            "baseline": base_style if isinstance(base_style, str) else None,
            "current": cur_style if isinstance(cur_style, str) else None,
        },
    }
    if cross_style:
        out["reason"] = f"跨风格不可比（基线 {base_style} ≠ 当前 {cur_style}）"
    return out


def compute_conclusions(
    metrics: dict[str, Any],
    diff: dict[str, Any] | None,
) -> dict[str, Any]:
    """按层给结论三元 + 总评（三层 judged 层任一退化 ⇒ 退化；全通过 ⇒ 通过；否则不可判）。"""
    per_layer: dict[str, dict[str, Any]] = {}
    for layer in _JUDGED_LAYERS:
        sample = metrics.get(layer, {}).get(_SAMPLE_KEY[layer])
        n = sample if isinstance(sample, int) and not isinstance(sample, bool) else 0
        if n < MIN_GOLD_SAMPLES:
            per_layer[layer] = {
                "conclusion": "不可判",
                "sample": n,
                "min_samples": MIN_GOLD_SAMPLES,
                "reason": f"gold 样本量 {n} < {MIN_GOLD_SAMPLES}",
            }
            continue
        if diff is None or not diff.get("rows"):
            per_layer[layer] = {
                "conclusion": "不可判",
                "sample": n,
                "min_samples": MIN_GOLD_SAMPLES,
                "reason": "无基线对比（首次运行或基线不可读）",
            }
            continue
        rows = [r for r in diff["rows"] if r.get("layer") == layer and r.get("direction", 0) != 0]
        if not rows:
            per_layer[layer] = {
                "conclusion": "不可判",
                "sample": n,
                "min_samples": MIN_GOLD_SAMPLES,
                "reason": "无可比确定性指标",
            }
            continue
        degraded = [str(r["metric"]) for r in rows if r["verdict"] == "退化"]
        improved = [str(r["metric"]) for r in rows if r["verdict"] == "改善"]
        if degraded:
            conclusion, reason = "退化", "退化指标：" + "、".join(degraded)
        elif improved:
            conclusion, reason = "通过", "改善指标：" + "、".join(improved)
        else:
            conclusion, reason = "通过", "与基线一致（无变化）"
        per_layer[layer] = {
            "conclusion": conclusion,
            "sample": n,
            "min_samples": MIN_GOLD_SAMPLES,
            "reason": reason,
        }
    shape_metrics_data = metrics.get("shape")
    per_layer["shape"] = {
        "conclusion": "观察项",
        "sample": (
            shape_metrics_data.get("trimmed_count", 0)
            if isinstance(shape_metrics_data, dict)
            else 0
        ),
        "min_samples": None,
        "reason": "形态层为辅助观察，不参与通过/退化判定",
    }
    finishing_data = metrics.get("finishing")
    per_layer["finishing"] = {
        "conclusion": "观察项",
        "sample": (
            finishing_data.get("positive_count", 0) if isinstance(finishing_data, dict) else 0
        ),
        "min_samples": None,
        "reason": "精剪层为静态质量快照，不参与通过/退化判定",
    }

    style_mismatch = bool(diff is not None and diff.get("style_mismatch"))
    if style_mismatch:
        reason = str(diff.get("reason") or "跨风格不可比") if diff is not None else "跨风格不可比"
        for layer in _JUDGED_LAYERS:
            per_layer[layer] = {
                **per_layer[layer],
                "conclusion": "不可判",
                "reason": reason,
            }
        return {"overall": "不可判", "overall_reason": reason, "layers": per_layer}

    verdicts = [per_layer[layer]["conclusion"] for layer in _JUDGED_LAYERS]
    if "退化" in verdicts:
        overall, overall_reason = "退化", "至少一层判定退化"
    elif all(v == "通过" for v in verdicts):
        overall, overall_reason = "通过", "三层均通过"
    else:
        overall = "不可判"
        unclear = [
            f"{layer}（{per_layer[layer]['reason']}）"
            for layer in _JUDGED_LAYERS
            if per_layer[layer]["conclusion"] == "不可判"
        ]
        overall_reason = "存在不可判层：" + "；".join(unclear)
    return {"overall": overall, "overall_reason": overall_reason, "layers": per_layer}


# ── 运行 ────────────────────────────────────────────────────────────────────


def _resolve_baseline_path(baseline: Path) -> Path:
    if baseline.is_dir():
        return baseline / "metrics.json"
    return baseline


def _write_baseline(
    path: Path,
    version: str,
    generated_at: str,
    metrics: dict[str, Any],
    sessions: list[dict[str, Any]],
    style: str | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "benchmark_version": version,
        "generated_at": generated_at,
        "style": style,
        "metrics": metrics,
        "sessions": sessions,
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _git_code_version() -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    out = proc.stdout.strip()
    return out if proc.returncode == 0 and out else None


def _config_sha(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    return digest[:12]


def run_eval(
    version_dir: Path,
    baseline_dir: Path | None,
    *,
    config_path: Path | None = None,
    llm_scorer: Any | None = None,
) -> EvalResult:
    """跑一次 benchmark 版本评测（**只读生产产物**）。

    :param version_dir: benchmark 版本目录（如 ``data/benchmark/v1``）
    :param baseline_dir: 基线快照目录（内含 ``metrics.json``）或 json 文件路径；
        ``None`` ⇒ 首次运行：若 ``baseline/`` 不存在则落基线快照，不覆盖已存在基线
    :param config_path: ``config.toml`` 路径（读 ``[benchmark.llm_eval]``；默认关闭）
    :param llm_scorer: 可插拔 LLM 文案评分器占位（默认 ``None``；本轮不启用）
    :raises EvalError: 版本目录不存在 / manifest 无该版本 / manifest 损坏
    """
    version_dir = Path(version_dir)
    if not version_dir.is_dir():
        raise EvalError(f"benchmark 版本目录不存在：{version_dir}")
    root = version_dir.parent.parent
    version = version_dir.name
    try:
        manifest = load_manifest(root)
    except ManifestError as exc:
        raise EvalError(str(exc)) from exc
    entry = manifest.get(version)
    if entry is None:
        raise EvalError(f"manifest 里没有版本 {version}（先跑 benchmark init）")

    generated_at = datetime.now(_BUSINESS_TZ).isoformat(timespec="seconds")
    styles = {s.style for s in entry.sessions if s.style}
    style: str | None = next(iter(styles)) if len(styles) == 1 else None
    llm_cfg: BenchmarkLlmEvalConfig
    if config_path is not None and Path(config_path).exists():
        llm_cfg = load_benchmark_llm_config(Path(config_path))
    else:
        llm_cfg = BenchmarkLlmEvalConfig()

    notes: list[str] = []
    if len(styles) > 1:
        notes.append(f"版本内场次 style 不一致（{sorted(styles)}）⇒ 顶层 style 记 None")
    sessions_out: list[dict[str, Any]] = []

    for sess in entry.sessions:
        sid = sess.session_id
        session_dir = root / "sessions" / sid
        recut_dir = root / "recut" / sid
        snap_dir = version_dir / "snapshot" / sid

        gold_l1 = load_gold(version_dir, "L1", sid)
        gold_l3 = load_gold(version_dir, "L3", sid)
        gold_l2 = load_gold(version_dir, "L2", sid)
        gold_l4 = load_gold(version_dir, "L4", sid)

        score_payload = _safe_json(
            _prefer_snapshot(
                snap_dir, recut_dir / "scoring" / "quality_score.json", "scoring/quality_score.json"
            )
        )
        scores = score_payload.get("scores") if isinstance(score_payload, dict) else None
        if not isinstance(scores, list):
            scores = None
        unmatched = _safe_json(
            _prefer_snapshot(
                snap_dir,
                recut_dir / "scoring" / "unmatched_words.json",
                "scoring/unmatched_words.json",
            )
        )
        match_payload = _safe_json(
            _prefer_snapshot(
                snap_dir, recut_dir / "match" / "match_result.json", "match/match_result.json"
            )
        )
        if not isinstance(match_payload, dict):
            match_payload = None
        trim_payload = _safe_json(
            _prefer_snapshot(
                snap_dir, recut_dir / "trimmed" / "trim_report.json", "trimmed/trim_report.json"
            )
        )
        if not isinstance(trim_payload, dict):
            trim_payload = None
        checklist_payload = _safe_json(
            _prefer_snapshot(
                snap_dir, recut_dir / "quality_checklist.json", "quality_checklist.json"
            )
        )
        if not isinstance(checklist_payload, dict):
            checklist_payload = None

        if scores is None:
            notes.append(f"{sid}: 缺少 scoring/quality_score.json ⇒ 选片排序指标为 None")
        if match_payload is None:
            notes.append(f"{sid}: 缺少 match/match_result.json ⇒ 候选集/Top-k 指标为 None")
        if (
            gold_l2
            and l2_copy_source(session_dir, recut_dir) is None
            and not (snap_dir / "copy.json").is_file()
        ):
            notes.append(f"{sid}: 有 L2 gold 但未找到文案产物（copy.json）")

        sessions_out.append(
            {
                "session_id": sid,
                "gold_samples": {
                    "L1": len(gold_l1),
                    "L3": len(gold_l3),
                    "L2": len(gold_l2),
                    "L4": len(gold_l4),
                },
                "selection": selection_metrics(scores, gold_l1, match_payload),
                "lexicon": lexicon_metrics(unmatched, gold_l3),
                "copy": copy_metrics(gold_l2),
                "shape": shape_metrics(scores, match_payload, trim_payload, checklist_payload),
                "finishing": finishing_metrics(gold_l4),
            }
        )

    if not sessions_out:
        notes.append("该版本没有场次（manifest sessions 为空）")
    metrics: dict[str, Any] = _aggregate(sessions_out)
    metrics["style"] = style

    baseline_path_str: str | None = None
    diff: dict[str, Any] | None = None
    baseline_snapshot = version_dir / "baseline" / "metrics.json"
    if baseline_dir is not None:
        bpath = _resolve_baseline_path(Path(baseline_dir))
        baseline_path_str = bpath.as_posix()
        bpayload = _safe_json(bpath)
        bmetrics = bpayload.get("metrics") if isinstance(bpayload, dict) else None
        if isinstance(bmetrics, dict):
            diff = compute_diff(metrics, bmetrics)
        else:
            notes.append(f"基线不可读（{bpath}）⇒ 无 diff")
    elif not baseline_snapshot.exists():
        _write_baseline(baseline_snapshot, version, generated_at, metrics, sessions_out, style)
        baseline_path_str = baseline_snapshot.parent.as_posix()
        notes.append(
            f"首次运行（无 --baseline）：已落基线快照 {baseline_snapshot.as_posix()}；"
            "结论不可判（无基线对比）"
        )
    else:
        notes.append(
            f"基线快照已存在未覆盖（{baseline_snapshot.as_posix()}）；"
            f"要对比请传 --baseline {baseline_snapshot.parent.as_posix()}"
        )

    notes.append(
        "词库错字率：未找到 s1_baseline.json 基线（data/spike 已清理）⇒ 仅报未命中词数，不硬凑基线"
    )
    if not llm_cfg.enabled:
        llm_status = "disabled"
        llm_note = "LLM 文案评分默认关闭（[benchmark.llm_eval] enabled=false）"
    elif llm_scorer is None:
        llm_status = "not_run"
        llm_note = "LLM 文案评分已开启但未注入 scorer（本轮只留接口）⇒ 指标不可判"
    else:
        llm_status = "not_run"
        llm_note = "LLM 文案评分 scorer 已注入但本轮未启用执行路径 ⇒ 指标不可判"
    llm_eval: dict[str, Any] = {
        "enabled": llm_cfg.enabled,
        "model": llm_cfg.model,
        "max_tokens_per_run": llm_cfg.max_tokens_per_run,
        "max_calls": llm_cfg.max_calls,
        "status": llm_status,
        "metrics": None,
        "note": llm_note,
    }

    conclusions = compute_conclusions(metrics, diff)
    return EvalResult(
        benchmark_version=version,
        generated_at=generated_at,
        version_dir=version_dir.as_posix(),
        report_dir=(version_dir / "reports").as_posix(),
        code_version=_git_code_version(),
        config_sha256=_config_sha(Path(config_path) if config_path is not None else None),
        baseline_dir=baseline_path_str,
        sessions=tuple(sessions_out),
        metrics=metrics,
        diff=diff,
        conclusions=conclusions,
        llm_eval=llm_eval,
        notes=tuple(notes),
        style=style,
    )
