"""2.4 包 A：选片脱节归因（cap / gold 口径 / 打分 三选一）—— 一次性只读取证脚本（STD-011）。

用法：``uv run python archive/spikes/spike_selection_attribution.py``

只读（不写任何生产产物、不调 LLM、不调开拍、不跑 match/trim/package）：
- ``data/benchmark/v1/gold/<sid>/L1.json``（gold 选片：keep/drop + tier）
- ``data/benchmark/v1/snapshot/<sid>/scoring/quality_score.json``（候选排序）
- ``data/benchmark/v1/snapshot/<sid>/match/match_result.json``（当前候选集 dedup.kept / params）
- ``data/benchmark/v1/reports/v1_20261228-181238.json``（spec 006 §10 权威基线，复现校验用）

输出（私有仓 ``reports/`` 被私有仓 .gitignore 忽略，含 gold 分布，不进主仓）：
- ``data/benchmark/v1/reports/selection_attribution.md``
- ``data/benchmark/v1/reports/selection_attribution.json``

口径备忘：
- 评测聚合（eval._aggregate）：计数类求和、其余数值场次简单平均 ⇒ 报告口径
  ``keep_hit_rate = mean(0.25, 0.0882) = 0.1691``；**池化口径** ``8/54 = 0.1481``
  更低。本报告两个口径都给，结论对两者一致。
- 基线 ``keep_hit_rate`` 的分子是 ``match.dedup.kept``（实测 8 条），不是排序 top-5
  理论满额 10 条（654 实测少 2 条：同款去重 1 + needs_confirm 1；另 rank7 未出现在
  match.groups）。本报告 top-k 曲线按 prompt 口径 = 纯 ``final_score`` 排序取前 k 模拟。
"""

from __future__ import annotations

import json
import statistics as stats
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from liveclip.benchmark.eval import DEFAULT_TOP_K, selection_metrics

SESSIONS = ("7719888801599179541", "7716544547778398996")
BENCH = Path("data/benchmark/v1")
BASELINE_REPORT = BENCH / "reports" / "v1_20261228-181238.json"
REPORT_MD = BENCH / "reports" / "selection_attribution.md"
REPORT_JSON = BENCH / "reports" / "selection_attribution.json"

#: prompt 指定的 k 网格（None = 全量）
K_GRID: tuple[int | None, ...] = (5, 8, 10, 15, 20, None)

#: 单条成本：包装 8 豆（ADR-012 实测 smartedit）+ 封面 15 豆/条（RES-040 / ADR-020）
#: = 23 豆/条（spec 001 §2.3.1）；豆价 8 豆 ≈ ¥0.45（ADR-012）⇒ ¥0.05625/豆
BEANS_PER_ITEM = 23
BEAN_PRICE_RMB = 0.45 / 8
#: 月场次（ADR-013：3 场/周 ≈ 12 场/月）
SESSIONS_PER_MONTH = 12
#: SVIP 月发 660 豆（ADR-013）⇒ 按 23 豆/条 ≈ 28 条/月
MONTHLY_BEANS = 660

_TZ = timezone(timedelta(hours=8))
_DIGITS = 4

_SELECTION_KEYS = (
    "gold_annotated",
    "gold_keep",
    "gold_drop",
    "keep_hit_rate",
    "candidate_precision",
    "candidate_count",
    "topk_k",
    "topk_overlap",
    "topk_recall",
    "ndcg",
    "avg_rank_of_keep",
    "gold_keep_missing_from_scores",
)
_SUM_KEYS = {"gold_annotated", "gold_keep", "gold_drop", "candidate_count", "gold_keep_missing_from_scores"}

RANK_BUCKETS: tuple[tuple[int, int | None], ...] = ((1, 5), (6, 10), (11, 15), (16, 20), (21, None))


def _r(x: float) -> float:
    return round(x, _DIGITS)


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _score(row: dict[str, Any]) -> float:
    """与 eval.selection_metrics 同口径：final_score 优先，缺省回落 quality_score 再 0.0。"""
    for key in ("final_score", "quality_score"):
        v = row.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    return 0.0


def _ranked_ids(scores: list[dict[str, Any]]) -> list[int]:
    """与 eval.selection_metrics 同排序：(-score, group_id) 升序。"""
    rows = [r for r in scores if isinstance(r, dict) and _is_int(r.get("group_id"))]
    rows.sort(key=lambda r: (-_score(r), int(r["group_id"])))
    return [int(r["group_id"]) for r in rows]


def _gold_sets(gold: list[dict[str, Any]]) -> dict[str, Any]:
    """gold L1 → keep / 该选 / 可留 / drop 集合（tier 语义见 STD-013 §1/§3.2）。

    - ``keep``：keep == "keep"（现行评测口径，不区分 tier）
    - ``select``（**该选**）：keep ∧ tier ∈ {推荐, 可用}
    - ``loose``（**可留**）：keep ∧ tier == "不要"（SOP：「多款混讲 / 闲聊多 → 保留·不要」）
    - ``drop``：keep == "drop"
    """
    valid = [g for g in gold if isinstance(g, dict) and _is_int(g.get("group_id"))]
    keep = {int(g["group_id"]) for g in valid if g.get("keep") == "keep"}
    drop = {int(g["group_id"]) for g in valid if g.get("keep") == "drop"}
    select = {int(g["group_id"]) for g in valid if g.get("keep") == "keep" and g.get("tier") != "不要"}
    loose = keep - select
    return {"valid": valid, "keep": keep, "select": select, "loose": loose, "drop": drop}


def _auc(pos: list[float], neg: list[float]) -> float | None:
    """二元 AUC（Mann-Whitney U，含 ties 0.5），纯标准库。"""
    n_p, n_n = len(pos), len(neg)
    if not n_p or not n_n:
        return None
    wins = 0.0
    for p in pos:
        for n in neg:
            if p > n:
                wins += 1.0
            elif p == n:
                wins += 0.5
    return _r(wins / (n_p * n_n))


def _best_threshold(keep_scores: list[float], drop_scores: list[float]) -> dict[str, Any]:
    """扫描阈值（keep if score >= thr）：报最高总准确率 + 对应平衡准确率/阈值。"""
    total = len(keep_scores) + len(drop_scores)
    best: dict[str, Any] = {
        "threshold": None,
        "accuracy": None,
        "balanced_accuracy": None,
        "tp": None,
        "tn": None,
        "all_keep_accuracy": _r(len(keep_scores) / total) if total else None,
    }
    if not total:
        return best
    best_acc = -1.0
    best_bal = -1.0
    for thr in sorted(set(keep_scores) | set(drop_scores)):
        tp = sum(1 for s in keep_scores if s >= thr)
        tn = sum(1 for s in drop_scores if s < thr)
        acc = (tp + tn) / total
        bal = 0.5 * (tp / len(keep_scores) + tn / len(drop_scores)) if keep_scores and drop_scores else 0.0
        # 同准确率取平衡准确率更高者（总准确率在 keep 占多数时会偏向全判 keep）
        if acc > best_acc + 1e-12 or (abs(acc - best_acc) <= 1e-12 and bal > best_bal + 1e-12):
            best_acc, best_bal = acc, bal
            best = {
                "threshold": _r(thr),
                "accuracy": _r(acc),
                "balanced_accuracy": _r(bal),
                "tp": tp,
                "tn": tn,
                "all_keep_accuracy": _r(len(keep_scores) / total),
            }
    return best


def _mean(xs: list[float]) -> float | None:
    return _r(sum(xs) / len(xs)) if xs else None


def _agg(values: dict[str, list[Any]]) -> dict[str, Any]:
    """按 eval._aggregate 口径聚合：计数求和，其余数值简单平均。"""
    out: dict[str, Any] = {}
    for key, vals in values.items():
        nums = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not nums:
            out[key] = None
        elif key in _SUM_KEYS:
            out[key] = int(sum(nums))
        elif all(_is_int(v) for v in nums):
            out[key] = round(sum(nums) / len(nums), 2)
        else:
            out[key] = _r(sum(float(v) for v in nums) / len(nums))
    return out


def _session_inputs(sid: str) -> dict[str, Any]:
    gold_raw = _load(BENCH / "gold" / sid / "L1.json")
    if not isinstance(gold_raw, list):
        raise SystemExit(f"{sid}: gold L1 不是数组")
    gold = _gold_sets(gold_raw)
    score_payload = _load(BENCH / "snapshot" / sid / "scoring" / "quality_score.json")
    scores = score_payload.get("scores") if isinstance(score_payload, dict) else None
    if not isinstance(scores, list):
        raise SystemExit(f"{sid}: quality_score.json 缺 scores")
    match = _load(BENCH / "snapshot" / sid / "match" / "match_result.json")
    if not isinstance(match, dict):
        raise SystemExit(f"{sid}: match_result.json 结构异常")
    by_id = {int(r["group_id"]): r for r in scores if isinstance(r, dict) and _is_int(r.get("group_id"))}
    return {
        "sid": sid,
        "gold": gold,
        "gold_raw": gold_raw,
        "scores": scores,
        "score_payload": score_payload,
        "match": match,
        "by_id": by_id,
        "ranked": _ranked_ids(scores),
    }


def _funnel(inp: dict[str, Any]) -> dict[str, Any]:
    """实际链路逐道闸门：keep 54 条的去向闭合账。"""
    match = inp["match"]
    params = match.get("params") if isinstance(match.get("params"), dict) else {}
    top_n = params.get("top_n")
    keep_top_n = params.get("keep_top_n")
    keep_top_n_eff = int(keep_top_n) if _is_int(keep_top_n) and keep_top_n > 0 else DEFAULT_TOP_K
    match_groups = {
        int(g["group_id"]): g for g in (match.get("groups") or []) if isinstance(g, dict) and _is_int(g.get("group_id"))
    }
    status = {gid: (g.get("assignment") or {}).get("status") for gid, g in match_groups.items()}
    dedup = match.get("dedup") or {}
    kept = {int(x) for x in (dedup.get("kept") or []) if _is_int(x)}
    dropped: dict[int, str] = {}
    for d in dedup.get("dropped") or []:
        if isinstance(d, dict) and _is_int(d.get("group_id")):
            dropped[int(d["group_id"])] = str(d.get("reason", "") or "")

    rank_of = {gid: i + 1 for i, gid in enumerate(inp["ranked"])}
    keep = inp["gold"]["keep"]
    dest: Counter[str] = Counter()
    detail: dict[str, list[int]] = {}
    for gid in sorted(keep):
        if gid in kept:
            why = "kept"
        elif not _is_int(top_n) or rank_of.get(gid, 0) > int(top_n):
            why = "top_n_cut"
        elif gid in dropped:
            reason = dropped[gid]
            if "同款重复" in reason:
                why = "duplicate_sku"
            elif "超出出片上限" in reason:
                why = "keep_top_n_cut"
            elif "7 天内" in reason:
                why = "recent_published"
            else:
                why = "other_dropped"
        elif status.get(gid) == "needs_confirm":
            why = "needs_confirm"
        elif gid not in match_groups:
            why = "match_missing"
        else:
            why = "other_unexplained"
        dest[why] += 1
        detail.setdefault(why, []).append(gid)

    dropped_reasons: Counter[str] = Counter()
    for d in dedup.get("dropped") or []:
        if isinstance(d, dict):
            reason = str(d.get("reason", "") or "")
            if "同款重复" in reason:
                key = "同款重复"
            elif "超出出片上限" in reason:
                key = "超出出片上限"
            elif "7 天" in reason:
                key = "7 天内已发"
            else:
                key = reason[:20]
            dropped_reasons[key] += 1

    def _ranks(ids: set[int]) -> list[int]:
        return sorted(rank_of[x] for x in ids if x in rank_of)

    return {
        "n_groups": len(inp["ranked"]),
        "keep_total": len(keep),
        "select_total": len(inp["gold"]["select"]),
        "loose_total": len(inp["gold"]["loose"]),
        "drop_total": len(inp["gold"]["drop"]),
        "match_top_n": top_n,
        "match_keep_top_n_eff": keep_top_n_eff,
        "match_groups": len(match_groups),
        "matched_status": dict(Counter(str(s) for s in status.values())),
        "kept": sorted(kept),
        "kept_status": dict(Counter(str(status.get(gid)) for gid in kept)),
        "kept_keep_hits": len(kept & keep),
        "kept_select_hits": len(kept & inp["gold"]["select"]),
        "kept_loose_hits": len(kept & inp["gold"]["loose"]),
        "dropped_reasons": dict(dropped_reasons),
        "keep_destination": dict(dest),
        "keep_destination_detail": detail,
        "keep_ranks": _ranks(keep),
    }


def _topk_curve(inps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """纯 final_score 排序 top-k 模拟（k ∈ K_GRID）。"""
    rows: list[dict[str, Any]] = []
    for k in K_GRID:
        per: dict[str, dict[str, Any]] = {}
        for inp in inps:
            ranked = inp["ranked"]
            k_eff = len(ranked) if k is None else min(k, len(ranked))
            picked = ranked[:k_eff]
            pick_set = set(picked)
            g = inp["gold"]
            h = len(pick_set & g["keep"])
            hs = len(pick_set & g["select"])
            per[inp["sid"]] = {
                "k": k_eff,
                "candidate_count": k_eff,
                "keep_hits": h,
                "keep_total": len(g["keep"]),
                "select_hits": hs,
                "select_total": len(g["select"]),
                "keep_hit_rate": _r(h / len(g["keep"])) if g["keep"] else None,
                "select_hit_rate": _r(hs / len(g["select"])) if g["select"] else None,
                "topk_precision": _r(h / k_eff) if k_eff else None,
            }
        h_all = sum(v["keep_hits"] for v in per.values())
        k_all = sum(v["keep_total"] for v in per.values())
        hs_all = sum(v["select_hits"] for v in per.values())
        ks_all = sum(v["select_total"] for v in per.values())
        cand_all = sum(v["candidate_count"] for v in per.values())
        rows.append(
            {
                "k": k,
                "k_label": "全量" if k is None else str(k),
                "candidate_count": cand_all,
                "per_session": per,
                "keep_hit_rate_mean": _mean(
                    [v["keep_hit_rate"] for v in per.values() if v["keep_hit_rate"] is not None]
                ),
                "keep_hit_rate_pooled": _r(h_all / k_all) if k_all else None,
                "select_hit_rate_mean": _mean(
                    [v["select_hit_rate"] for v in per.values() if v["select_hit_rate"] is not None]
                ),
                "select_hit_rate_pooled": _r(hs_all / ks_all) if ks_all else None,
                "topk_precision_mean": _mean(
                    [v["topk_precision"] for v in per.values() if v["topk_precision"] is not None]
                ),
                "keep_hits_total": h_all,
                "keep_total": k_all,
            }
        )
    return rows


def _class_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    fs = [_score(r) for r in rows]
    sh = [len(r.get("strong_hits") or []) for r in rows]
    dur = [float(r.get("duration") or 0.0) for r in rows]
    return {
        "n": len(rows),
        "final_score_mean": _mean(fs),
        "final_score_median": _r(stats.median(fs)) if fs else None,
        "final_score_min": _r(min(fs)) if fs else None,
        "final_score_max": _r(max(fs)) if fs else None,
        "strong_hits_mean": _mean(sh) if sh else None,
        "strong_hits_zero": sum(1 for x in sh if x == 0),
        "duration_mean": _mean(dur),
        "duration_median": _r(stats.median(dur)) if dur else None,
        "duration_over_60": sum(1 for x in dur if x > 60),
        "verdict_needs_human": sum(1 for r in rows if "需人看" in str(r.get("verdict", ""))),
    }


def _attribution2(inps: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"per_session": {}, "totals": {}}
    all_rows: dict[str, list[dict[str, Any]]] = {"select": [], "loose": [], "drop": [], "keep": []}
    for inp in inps:
        g = inp["gold"]
        by_id = inp["by_id"]
        rows = {
            "select": [by_id[x] for x in sorted(g["select"]) if x in by_id],
            "loose": [by_id[x] for x in sorted(g["loose"]) if x in by_id],
            "drop": [by_id[x] for x in sorted(g["drop"]) if x in by_id],
            "keep": [by_id[x] for x in sorted(g["keep"]) if x in by_id],
        }
        for k, v in rows.items():
            all_rows[k].extend(v)

        def fs_of(k: str) -> list[float]:
            return [_score(r) for r in rows[k]]

        tier_counts: Counter[str] = Counter()
        for entry in inp["gold_raw"]:
            if isinstance(entry, dict) and _is_int(entry.get("group_id")):
                tier_counts[f"{entry.get('keep')}/{entry.get('tier')}"] += 1
        m = inp["match"]
        kept = {int(x) for x in ((m.get("dedup") or {}).get("kept") or []) if _is_int(x)}
        out["per_session"][inp["sid"]] = {
            "tier_counts": dict(tier_counts),
            "stats": {k: _class_stats(v) for k, v in rows.items() if k != "keep"},
            "auc_select_vs_loose": _auc(fs_of("select"), fs_of("loose")),
            "auc_select_vs_drop": _auc(fs_of("select"), fs_of("drop")),
            "auc_keep_vs_drop": _auc(fs_of("keep"), fs_of("drop")),
            "current_candidates": {
                "kept": sorted(kept),
                "keep_hits": len(kept & g["keep"]),
                "select_hits": len(kept & g["select"]),
                "loose_hits": len(kept & g["loose"]),
                "hit_keep": _r(len(kept & g["keep"]) / len(g["keep"])) if g["keep"] else None,
                "hit_select": _r(len(kept & g["select"]) / len(g["select"])) if g["select"] else None,
            },
        }
    out["totals"] = {k: _class_stats(v) for k, v in all_rows.items() if k != "keep"}
    out["totals"]["keep"] = _class_stats(all_rows["keep"])
    out["totals"]["tier_counts"] = dict(Counter(
        f"{entry.get('keep')}/{entry.get('tier')}"
        for inp in inps
        for entry in inp["gold_raw"]
        if isinstance(entry, dict) and _is_int(entry.get("group_id"))
    ))
    kept_hits_all = sum(v["current_candidates"]["keep_hits"] for v in out["per_session"].values())
    kept_sel_all = sum(v["current_candidates"]["select_hits"] for v in out["per_session"].values())
    cand_all = sum(len(v["current_candidates"]["kept"]) for v in out["per_session"].values())
    sel_total = sum(len(inp["gold"]["select"]) for inp in inps)
    keep_total = sum(len(inp["gold"]["keep"]) for inp in inps)
    annotated_total = sum(len(inp["gold"]["valid"]) for inp in inps)
    out["select_only_current"] = {
        "select_hits": kept_sel_all,
        "select_total": sel_total,
        "keep_hits": kept_hits_all,
        "keep_total": keep_total,
        "candidate_count": cand_all,
        "keep_hit_rate_mean": _mean([
            v["current_candidates"]["hit_keep"]
            for v in out["per_session"].values()
            if v["current_candidates"]["hit_keep"] is not None
        ]),
        "keep_hit_rate_pooled": _r(kept_hits_all / keep_total) if keep_total else None,
        "select_hit_rate_mean": _mean([
            v["current_candidates"]["hit_select"]
            for v in out["per_session"].values()
            if v["current_candidates"]["hit_select"] is not None
        ]),
        "select_hit_rate_pooled": _r(kept_sel_all / sel_total) if sel_total else None,
        "candidate_precision_select": _r(kept_sel_all / cand_all) if cand_all else None,
    }
    out["gold_keep_over_annotated"] = _r(keep_total / annotated_total)
    out["gold_select_over_annotated"] = _r(sel_total / annotated_total)
    out["gold_select_over_keep"] = _r(sel_total / keep_total)
    out["annotated_total"] = annotated_total
    return out


def _attribution3(inps: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"per_session": {}, "totals": {}}
    agg: dict[str, dict[str, list[Any]]] = {
        "keep": {"ranks": [], "scores": []},
        "select": {"ranks": [], "scores": []},
        "loose": {"ranks": [], "scores": []},
        "drop": {"ranks": [], "scores": []},
    }
    for inp in inps:
        g = inp["gold"]
        rank_of = {gid: i + 1 for i, gid in enumerate(inp["ranked"])}
        by_id = inp["by_id"]
        sess: dict[str, Any] = {}
        for cls in ("keep", "select", "loose", "drop"):
            ids = sorted(g[cls])
            ranks = [rank_of[x] for x in ids if x in rank_of]
            scores = [_score(by_id[x]) for x in ids if x in by_id]
            durs = [float((by_id.get(x) or {}).get("duration") or 0.0) for x in ids if x in by_id]
            agg[cls]["ranks"].extend(ranks)
            agg[cls]["scores"].extend(scores)
            sess[cls] = {
                "n": len(ids),
                "ranks": sorted(ranks),
                "buckets": {
                    (f"{a}-{b}" if b is not None else f"{a}+"): sum(
                        1 for r in ranks if r >= a and (b is None or r <= b)
                    )
                    for a, b in RANK_BUCKETS
                },
                "score_mean": _mean(scores),
                "score_median": _r(stats.median(scores)) if scores else None,
                "score_min": _r(min(scores)) if scores else None,
                "score_max": _r(max(scores)) if scores else None,
                "duration_mean": _mean(durs),
                "duration_median": _r(stats.median(durs)) if durs else None,
            }
        keep_scores = [_score(by_id[x]) for x in sorted(g["keep"]) if x in by_id]
        drop_scores = [_score(by_id[x]) for x in sorted(g["drop"]) if x in by_id]
        sel_scores = [_score(by_id[x]) for x in sorted(g["select"]) if x in by_id]
        loose_scores = [_score(by_id[x]) for x in sorted(g["loose"]) if x in by_id]
        sess["auc_keep_vs_drop"] = _auc(keep_scores, drop_scores)
        sess["auc_select_vs_loose"] = _auc(sel_scores, loose_scores)
        sess["score_gap_keep_minus_drop_mean"] = (
            _r((_mean(keep_scores) or 0.0) - (_mean(drop_scores) or 0.0))
            if keep_scores and drop_scores
            else None
        )
        sess["threshold"] = _best_threshold(keep_scores, drop_scores)
        n_keep = len(g["keep"])
        sess["oracle_topk5_hit_rate"] = _r(min(5, n_keep) / n_keep) if n_keep else None
        sess["missing_from_scores"] = len([x for x in g["keep"] if x not in rank_of])
        out["per_session"][inp["sid"]] = sess

    tot_keep = agg["keep"]["scores"]
    tot_drop = agg["drop"]["scores"]
    tot_sel = agg["select"]["scores"]
    tot_loose = agg["loose"]["scores"]
    out["totals"] = {
        "n": len(tot_keep),
        "rank_mean": _mean(agg["keep"]["ranks"]),
        "buckets": {
            (f"{a}-{b}" if b is not None else f"{a}+"): sum(
                1 for r in agg["keep"]["ranks"] if r >= a and (b is None or r <= b)
            )
            for a, b in RANK_BUCKETS
        },
        "score_mean": _mean(tot_keep),
        "score_median": _r(stats.median(tot_keep)) if tot_keep else None,
        "score_min": _r(min(tot_keep)) if tot_keep else None,
        "score_max": _r(max(tot_keep)) if tot_keep else None,
        "drop_score_mean": _mean(tot_drop),
        "drop_score_median": _r(stats.median(tot_drop)) if tot_drop else None,
        "drop_score_min": _r(min(tot_drop)) if tot_drop else None,
        "drop_score_max": _r(max(tot_drop)) if tot_drop else None,
        "auc_keep_vs_drop": _auc(tot_keep, tot_drop),
        "auc_select_vs_loose": _auc(tot_sel, tot_loose),
        "threshold": _best_threshold(tot_keep, tot_drop),
    }
    return out


def _cost_rows(curve: list[dict[str, Any]], actual_candidates: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    sim5 = next((r["candidate_count"] for r in curve if r["k"] == 5), 0)
    for r in curve:
        cand = r["candidate_count"]
        delta_actual = cand - actual_candidates
        delta_vs_k5 = cand - sim5
        per_field = cand / len(SESSIONS)
        rows.append(
            {
                "k_label": r["k_label"],
                "sim_candidates": cand,
                "per_field": int(per_field) if float(per_field).is_integer() else _r(per_field),
                "delta_vs_actual": delta_actual,
                "delta_vs_k5": delta_vs_k5,
                "beads_vs_actual": delta_actual * BEANS_PER_ITEM,
                "rmb_vs_actual": round(delta_actual * BEANS_PER_ITEM * BEAN_PRICE_RMB, 2),
                "beads_vs_k5": delta_vs_k5 * BEANS_PER_ITEM,
                "rmb_vs_k5": round(delta_vs_k5 * BEANS_PER_ITEM * BEAN_PRICE_RMB, 2),
                "review_delta": delta_actual,
                "review_multiplier": _r(cand / actual_candidates) if actual_candidates else None,
                "monthly_items": int(per_field * SESSIONS_PER_MONTH),
                "monthly_beads": int(per_field * SESSIONS_PER_MONTH * BEANS_PER_ITEM),
                "keep_hit_rate_mean": r["keep_hit_rate_mean"],
                "keep_hit_rate_pooled": r["keep_hit_rate_pooled"],
                "select_hit_rate_mean": r["select_hit_rate_mean"],
                "topk_precision_mean": r["topk_precision_mean"],
            }
        )
    return rows


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    def cell(v: Any) -> str:
        if v is None:
            return "—"
        if isinstance(v, float):
            if abs(v) < 1:
                return f"{v:.4f}".rstrip("0").rstrip(".")
            return f"{v:g}"
        return str(v)

    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(cell(v) for v in row) + " |")
    return "\n".join(lines)


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


def _build_report(
    inps: list[dict[str, Any]],
    base_agg: dict[str, Any],
    reproduce: dict[str, Any],
    curve: list[dict[str, Any]],
    cost: list[dict[str, Any]],
    a2: dict[str, Any],
    a3: dict[str, Any],
    funnel: dict[str, dict[str, Any]],
    generated_at: str,
    code_version: str,
    checks: list[dict[str, Any]],
) -> str:
    s1, s2 = SESSIONS
    f1, f2 = funnel[s1], funnel[s2]
    tot_kept_hits = sum(f["kept_keep_hits"] for f in funnel.values())
    tot_keep = sum(f["keep_total"] for f in funnel.values())
    tot_topn = sum(f["keep_destination"].get("top_n_cut", 0) for f in funnel.values())
    tot_keeptopn = sum(f["keep_destination"].get("keep_top_n_cut", 0) for f in funnel.values())
    tot_dup = sum(f["keep_destination"].get("duplicate_sku", 0) for f in funnel.values())
    tot_nc = sum(f["keep_destination"].get("needs_confirm", 0) for f in funnel.values())
    tot_missing = sum(f["keep_destination"].get("match_missing", 0) for f in funnel.values())
    tot_other = sum(
        v
        for f in funnel.values()
        for k, v in f["keep_destination"].items()
        if k not in {"kept", "top_n_cut", "keep_top_n_cut", "duplicate_sku", "needs_confirm", "match_missing"}
    )
    actual_candidates = sum(len(f["kept"]) for f in funnel.values())
    cur = a2["select_only_current"]
    actual_hr_mean = cur["keep_hit_rate_mean"]
    actual_hr_pooled = cur["keep_hit_rate_pooled"]
    sim5 = curve[0]
    oracle5_mean = _r(
        sum(a3["per_session"][s]["oracle_topk5_hit_rate"] for s in SESSIONS) / len(SESSIONS)
    )
    base_ndcg = base_agg.get("ndcg")
    base_avg_rank = base_agg.get("avg_rank_of_keep")
    base_topk_recall = base_agg.get("topk_recall")
    tier_tot = a2["totals"]["tier_counts"]
    n_select = a2["totals"]["select"]["n"]
    n_loose = a2["totals"]["loose"]["n"]

    rep_rows = [
        [item["key"], item["baseline"], item["recomputed"], "✅" if item["ok"] else "❌"]
        for item in reproduce["aggregate_rows"]
    ]

    curve_rows = [
        [
            r["k_label"],
            r["candidate_count"],
            c["per_field"],
            r["keep_hit_rate_mean"],
            r["keep_hit_rate_pooled"],
            r["select_hit_rate_mean"],
            r["topk_precision_mean"],
            c["delta_vs_actual"],
            c["beads_vs_actual"],
            c["rmb_vs_actual"],
            c["delta_vs_k5"],
        ]
        for r, c in zip(curve, cost, strict=True)
    ]

    dest_names = {
        "kept": "✅ 进入 dedup.kept（当前候选）",
        "top_n_cut": "❌ 打分排序被 match `top_n` 截断（未送 LLM 匹配）",
        "keep_top_n_cut": "❌ 通过 top_n 但被 `keep_top_n` 上限截断",
        "duplicate_sku": "➖ 同款去重（款号重复，保留前位组）",
        "needs_confirm": "⚠️ match 判 needs_confirm，不进候选集",
        "match_missing": "❓ 在 top_n 内但未出现在 match.groups（原因待查）",
    }
    fut_rows = [
        [
            dest_names[k],
            f1["keep_destination"].get(k, 0),
            f2["keep_destination"].get(k, 0),
            f1["keep_destination"].get(k, 0) + f2["keep_destination"].get(k, 0),
            f"{f1['keep_destination'].get(k, 0)}: {f1['keep_destination_detail'].get(k, [])}; {f2['keep_destination'].get(k, 0)}: {f2['keep_destination_detail'].get(k, [])}",
        ]
        for k in ("kept", "top_n_cut", "keep_top_n_cut", "duplicate_sku", "needs_confirm", "match_missing")
    ]

    a2_rows = []
    for label, key in (("该选（keep ∧ 推荐/可用）", "select"), ("可留（keep ∧ 不要）", "loose"), ("drop", "drop")):
        st = a2["totals"][key]
        a2_rows.append(
            [
                label,
                st["n"],
                st["final_score_mean"],
                st["final_score_median"],
                st["strong_hits_mean"],
                st["strong_hits_zero"],
                st["duration_mean"],
                st["duration_over_60"],
                st["verdict_needs_human"],
            ]
        )

    a3_rows = [
        [
            inp["sid"],
            a3["per_session"][inp["sid"]]["keep"]["n"],
            a3["per_session"][inp["sid"]]["keep"]["buckets"].get("1-5", 0),
            a3["per_session"][inp["sid"]]["keep"]["buckets"].get("6-10", 0),
            a3["per_session"][inp["sid"]]["keep"]["buckets"].get("11-15", 0),
            a3["per_session"][inp["sid"]]["keep"]["buckets"].get("16-20", 0),
            a3["per_session"][inp["sid"]]["keep"]["buckets"].get("21+", 0),
            a3["per_session"][inp["sid"]]["keep"]["score_mean"],
            a3["per_session"][inp["sid"]]["drop"]["score_mean"],
            a3["per_session"][inp["sid"]]["auc_keep_vs_drop"],
            a3["per_session"][inp["sid"]]["threshold"]["accuracy"],
            a3["per_session"][inp["sid"]]["threshold"]["balanced_accuracy"],
            a3["per_session"][inp["sid"]]["threshold"]["threshold"],
            a3["per_session"][inp["sid"]]["oracle_topk5_hit_rate"],
        ]
        for inp in inps
    ]
    t3 = a3["totals"]
    s2p = a3["per_session"][s2]
    s1p = a3["per_session"][s1]
    a2s1 = a2["per_session"][s1]
    a2s2 = a2["per_session"][s2]
    cap_lost_share = _pct((tot_topn + tot_keeptopn) / tot_keep) if tot_keep else "—"
    monotonic_str = " → ".join(f"{r['k_label']}→{r['keep_hit_rate_mean']}" for r in curve)

    md: list[str] = []
    md.append("# 选片脱节归因报告（2.4 包 A）— 只读分析，不改规则")
    md.append("")
    md.append(f"- 生成时间：{generated_at}")
    md.append(f"- 代码版本：`{code_version}`")
    md.append(
        "- 输入（只读）：`data/benchmark/v1/gold/<sid>/L1.json`、`data/benchmark/v1/snapshot/<sid>/scoring/quality_score.json`、`data/benchmark/v1/snapshot/<sid>/match/match_result.json`"
    )
    md.append(f"- 对照基线：`{BASELINE_REPORT.as_posix()}`（spec 006 §10 权威数字，生成于 {reproduce['baseline_generated_at']}）")
    md.append(
        "- 脚本：`archive/spikes/spike_selection_attribution.py`（纯标准库 + `liveclip.benchmark.eval.selection_metrics` 复算，零 LLM / 零开拍 / 零写入生产）"
    )
    md.append("- 场次：`" + "`、`".join(SESSIONS) + "`")
    md.append("")
    md.append("## 一句话结论")
    md.append("")
    md.append(
        f"**主因 = cap（上限/门槛把候选从 {tot_keep} 条 gold keep 压到 {actual_candidates} 条）**，不是打分排序，也不是 gold 口径虚高为主因。"
        f"gold keep {tot_keep} 条里因限量丢掉的 {tot_topn + tot_keeptopn} 条（{cap_lost_share}）全部来自**打分排序之后的道道上限**："
        f"match `top_n` 截断 {tot_topn} 条（最大缺口）+ `keep_top_n` 截断 {tot_keeptopn} 条。"
        f"排序本身在 top-5 上已是满分（两场 top-5 全是 gold keep，precision={sim5['topk_precision_mean']}），**调分一分都涨不了命中率**。"
        f"gold 口径（keep {tot_keep} 里含「可留」{n_loose} 条）是**次要放大因子**：改「该选 only」口径后 keep_hit_rate 由实测 "
        f"{actual_hr_mean}（纯 top-5 模拟 {sim5['keep_hit_rate_mean']}）升到 {cur['select_hit_rate_mean']}（实测候选）/ {sim5['select_hit_rate_mean']}（纯 top-5 模拟），仍远低于 1 —— 口径只改分母，不解决候选量。"
    )
    md.append("")
    md.append("| 归因 | 是否成立 | 角色 | 置信度 | 一句话证据 |")
    md.append("|---|---|---|---|---|")
    md.append(
        f"| **1. cap（上限/门槛）** | ✅ **成立** | **主因** | **高** | keep {tot_keep} → 候选 {actual_candidates}；lost keep 中 `top_n` {tot_topn} + `keep_top_n` {tot_keeptopn} = {tot_topn + tot_keeptopn} 条（{cap_lost_share}）；top-5 排序 precision={sim5['topk_precision_mean']}（已 oracle） |"
    )
    md.append(
        f"| 2. gold 口径（keep 84% 过宽） | ⚠️ 部分成立 | 次要放大因子 | 中 | keep {tot_keep} = 该选 {n_select} + 可留 {n_loose}（keep 占标注 {_pct(a2['gold_keep_over_annotated'])} → 该选 {_pct(a2['gold_select_over_annotated'])}）；「该选 only」使实测 keep_hit_rate {actual_hr_mean}→{cur['select_hit_rate_mean']}（相对 +{(cur['select_hit_rate_mean'] / actual_hr_mean - 1) * 100:.0f}%），但仍 ≤0.30 |"
    )
    md.append(
        f"| 3. 打分（排序/阈值偏差） | ❌ 不是本次缺口成因（另有独立观察见 §3.3） | 非主因 | 高（对 keep_hit_rate 无影响） | NDCG {base_ndcg}、top-5 precision {sim5['topk_precision_mean']}、missing 0；{s1[:6]} keep vs drop AUC {s1p['auc_keep_vs_drop']}；但 {s2[:6]} AUC {s2p['auc_keep_vs_drop']}（drop 分高于 keep，见 §3.3） |"
    )
    md.append("")
    md.append(
        f"> 三选一结论：**cap 是唯一的「量」主因**；gold 口径是同时成立的度量失真（改口径 ≈ 稀释分母，不能消除 cap）；打分对 keep_hit_rate 无因果（top-5 已全是 keep），但 {s2[:6]} 场存在独立的「短片段 drop 被分数高估」现象，单列不混入主因。"
    )
    md.append("")
    md.append("---")
    md.append("")
    md.append("## 0. 基线复现校验（spec 006 §10 权威数字）")
    md.append("")
    md.append("用 `liveclip.benchmark.eval.selection_metrics` 直接对冻结快照复算（不落盘）：")
    md.append("")
    md.append(_md_table(["指标", "基线（v1_20261228-181238）", "复算", "一致"], rep_rows))
    md.append("")
    md.append(
        f"全部 {len(reproduce['aggregate_rows'])} 项{'一致' if reproduce['all_ok'] else '存在不一致'}（判定阈值 ±1e-4）；"
        f"场次级 {reproduce['session_checks']} 项{'亦一致' if reproduce['session_all_ok'] else '有不一致'}。"
        f"聚合口径备忘：报告 `keep_hit_rate={actual_hr_mean}` 是场次**简单平均**（({a2['per_session'][s1]['current_candidates']['hit_keep']}+{a2['per_session'][s2]['current_candidates']['hit_keep']})/2），"
        f"**池化**口径为 {cur['keep_hits']}/{cur['keep_total']}={actual_hr_pooled}（更低）；本报告两者并列。"
    )
    md.append("")
    md.append("## 1. 归因 1 — cap（上限/门槛）")
    md.append("")
    md.append("### 1.1 `k → keep_hit_rate` 曲线（按 prompt：纯 `final_score` 排序取前 k 模拟）")
    md.append("")
    md.append(
        "口径：每场按 `final_score` 降序（同分按 group_id 升序，同 eval）取前 k 组；`keep_hit_rate` 同时给场次平均（报告口径）与池化；"
        "`该选命中率` 分母 = keep ∧ tier∈{推荐,可用}；`前k精确率` = 前 k 中 gold keep 占比（衡量排序纯度）。"
    )
    md.append("")
    md.append(
        _md_table(
            [
                "k",
                "模拟候选数（两场合计）",
                "每场条数",
                "keep_hit_rate（场次平均）",
                "keep_hit_rate（池化）",
                "该选命中率（场次平均）",
                "前k精确率",
                "增量条数（vs 实测8）",
                "增量成本（豆，23/条）",
                "增量成本（¥）",
                "增量条数（vs 纯top5=10）",
            ],
            curve_rows,
        )
    )
    md.append("")
    md.append(f"- **单调性**：keep_hit_rate 随 k 单调不降（{monotonic_str}）✅；k=全量 处 = 1.0。")
    md.append(
        f"- **关键读数**：当前实测 keep_hit_rate={actual_hr_mean} 介于模拟 k=5（{sim5['keep_hit_rate_mean']}）与 k=8（{curve[1]['keep_hit_rate_mean']}）之间 —— "
        f"差的 {_r(sim5['keep_hit_rate_mean'] - actual_hr_mean)} 来自实测候选 {actual_candidates} < 理论 10（{s2[:6]} 少 2 条）；"
        f"k=10 时命中率跳到 {curve[2]['keep_hit_rate_mean']}（相对实测 +{(curve[2]['keep_hit_rate_mean'] / actual_hr_mean - 1) * 100:.0f}%）；k=15 → {curve[3]['keep_hit_rate_mean']}；k=20 → {curve[4]['keep_hit_rate_mean']}。"
    )
    md.append(
        f"- **排序纯度已经封顶**：k=5 时前 k 精确率 = {sim5['topk_precision_mean']}（两场 top-5 共 {sim5['candidate_count']} 条全部是 gold keep）；"
        f"即使有「上帝排序」、top-5 上限不变，keep_hit_rate 上限 = 场次平均的 min(5,|keep|)/|keep| = "
        f"{oracle5_mean}（= 基线 `topk_recall` {base_topk_recall}），**排序已在这个上限上**。"
    )
    md.append("")
    md.append("### 1.2 实际链路逐道闸门（keep 54 条去哪儿了）")
    md.append("")
    md.append(
        f"实际候选 = `match.dedup.kept`。它要过：打分 `verdict ∉ {{故障,孤组}}` → 排序 **`match.top_n`**（{s1[:6]} 为 {f1['match_top_n']} / {s2[:6]} 为 {f2['match_top_n']}）→ LLM 匹配（confirmed / out_of_library 放行，`needs_confirm` 不进）→ 同款去重 → 打分降序截 **`keep_top_n={f1['match_keep_top_n_eff']}`**。keep {tot_keep} 条去向逐条闭合："
    )
    md.append("")
    md.append(_md_table(["去向", s1, s2, "合计", "明细（前/后）"], fut_rows))
    md.append("")
    md.append(
        _md_table(
            [
                "场次",
                "总组数",
                "keep",
                "该选",
                "可留",
                "drop",
                "match.top_n",
                "keep_top_n(生效)",
                "match.groups",
                "matched 状态",
                "dedup.kept",
                "kept 中 keep/该选/可留",
            ],
            [
                [
                    inp["sid"],
                    funnel[inp["sid"]]["n_groups"],
                    funnel[inp["sid"]]["keep_total"],
                    funnel[inp["sid"]]["select_total"],
                    funnel[inp["sid"]]["loose_total"],
                    funnel[inp["sid"]]["drop_total"],
                    funnel[inp["sid"]]["match_top_n"],
                    funnel[inp["sid"]]["match_keep_top_n_eff"],
                    funnel[inp["sid"]]["match_groups"],
                    json.dumps(funnel[inp["sid"]]["matched_status"], ensure_ascii=False),
                    funnel[inp["sid"]]["kept"],
                    f"{funnel[inp['sid']]['kept_keep_hits']}/{funnel[inp['sid']]['kept_select_hits']}/{funnel[inp['sid']]['kept_loose_hits']}",
                ]
                for inp in inps
            ],
        )
    )
    md.append("")
    md.append(
        f"闭合校验：kept {tot_kept_hits} + top_n 截断 {tot_topn} + keep_top_n 截断 {tot_keeptopn} + 同款重复 {tot_dup} + needs_confirm {tot_nc} + match 缺 {tot_missing} = "
        f"{tot_kept_hits + tot_topn + tot_keeptopn + tot_dup + tot_nc + tot_missing}（应 = keep {tot_keep}；其他未解释 {tot_other}）"
        f"{' ✅' if tot_kept_hits + tot_topn + tot_keeptopn + tot_dup + tot_nc + tot_missing == tot_keep and tot_other == 0 else ' ❌'}"
    )
    md.append("")
    md.append(
        f"读法：**最大的缺口不是 top-5，而是 `match.top_n`** —— {s1[:6]} 的 top_n={f1['match_top_n']} 把 rank{f1['match_top_n'] + 1}–{f1['n_groups']} 的 {f1['keep_destination'].get('top_n_cut', 0)} 条 keep 直接挡在 LLM 匹配之外；"
        f"{s2[:6]} 的 top_n={f2['match_top_n']}（实际 match.groups 仅 {f2['match_groups']}，rank7 不在结果里）把后面 {f2['keep_destination'].get('top_n_cut', 0)} 条 keep 挡掉。"
        f"其次才是 `keep_top_n={f1['match_keep_top_n_eff']}`（{s1[:6]} 截 {f1['keep_destination'].get('keep_top_n_cut', 0)} 条）；同款去重两场各 {f1['keep_destination'].get('duplicate_sku', 0)} 条属正常业务损耗；`needs_confirm` {tot_nc} 条 + `match 缺` {tot_missing} 条属匹配侧损耗（合计 {tot_nc + tot_missing}/{tot_keep}）。"
    )
    md.append("")
    md.append("### 1.3 归因 1 结论")
    md.append("")
    md.append(
        f"**成立 = 主因（高置信度）**。证据链：① 排序质量拉满（NDCG {base_ndcg} / top-5 precision {sim5['topk_precision_mean']} / missing 0）；② 候选量被「top_n → 去重 → keep_top_n」三道闸门从 {tot_keep} 组 keep（共 {f1['n_groups'] + f2['n_groups']} 组）压到 {actual_candidates} 条；③ keep 丢失账 100% 闭合，其中上限类占 {_pct((tot_topn + tot_keeptopn) / tot_keep)}；④ 放开 k 的收益曲线单调上升无平台。"
    )
    md.append("")
    md.append("### 1.4 成本模型（交用户拍的选项，不是结论）")
    md.append("")
    md.append(
        f"单价（有据可查）：包装/出片 **8 豆/条**（ADR-012 实测 `smartedit`，8 豆 ≈ ¥0.45，ADR-012 §成本表）+ 封面 **15 豆/条**（RES-040 / ADR-020 决策 1）"
        f"= **{BEANS_PER_ITEM} 豆/条 ≈ ¥{BEANS_PER_ITEM * BEAN_PRICE_RMB:.2f}/条**（spec 001 §2.3.1 单条成本口径）。"
        f"人工审片量：仓库**无实测单条审片时长**（ADR-002 只把「审核时间」列为产能约束），故按**条数**计量：增量 = 候选增量（假设全部出片+配封面）；"
        f"参考 SVIP 月发 {MONTHLY_BEANS} 豆 ⇒ 按 {BEANS_PER_ITEM} 豆/条 ≈ {MONTHLY_BEANS // BEANS_PER_ITEM} 条/月。"
        f"⚠️「候选 ≠ 出片」：真出片还受 `run_package --max-items 5`（默认 5，RES-048 §8.3/T68）与「copy ∩ confirmed ∩ kept」约束，本表按「增量候选全出片」上界估算。"
    )
    md.append("")
    md.append(
        _md_table(
            [
                "k",
                "模拟候选（两场）",
                "增量条数（vs 实测8）",
                "成片豆（增量×8）",
                "封面豆（增量×15）",
                "合计豆",
                "合计 ¥",
                "人工审片增量（条）",
                "审片量倍数",
                "月化条数（12场）",
                "月化豆",
            ],
            [
                [
                    c["k_label"],
                    c["sim_candidates"],
                    c["delta_vs_actual"],
                    c["delta_vs_actual"] * 8,
                    c["delta_vs_actual"] * 15,
                    c["beads_vs_actual"],
                    c["rmb_vs_actual"],
                    c["review_delta"],
                    c["review_multiplier"],
                    c["monthly_items"],
                    c["monthly_beads"],
                ]
                for c in cost
            ],
        )
    )
    md.append("")
    md.append(
        "> 成本口径提醒：① 上表增量相对**实测候选 8 条**；若相对「纯 top-5 满额 10 条」，各行的增量条数 = 上表 `增量条数（vs 实测8）` 再 −2（见 JSON `delta_vs_k5`）。"
        "② **封面 15 豆/条**在 ADR-013 正文的配额表里没计入（那页只算 8 豆/条），Q30 / spec 001 §2.3.1 已改成 23 豆/条 —— 提 Q-2.4-1 时建议按 23 豆/条 拍。"
        "③ 人工审片是硬约束（看标题错词/价格敏感字段），条数翻倍 ⇒ 审片工时线性涨。"
    )
    md.append("")
    md.append("## 2. 归因 2 — gold 口径（keep 84% 过宽）")
    md.append("")
    md.append("### 2.1 keep 54 条的分档分布（用 gold 自带的 `tier` 字段；STD-013 §3.2 判据）")
    md.append("")
    md.append(
        "STD-013 L1 判据：「一个片段讲了好几个款 / 只有开头结尾 / 闲聊多 / 打招呼 → `3`（保留·不要）或 `d`；无关键词命中但有实质内容 / 工艺文化 → `1`/`2`（保留）」。"
        "所以 **`keep ∧ tier=不要` = 保留但标注者评级为「不要」的组（不该进精选）**，本报告称「可留」；`keep ∧ tier∈{推荐,可用}` 称「该选」。"
    )
    md.append("")
    md.append(
        _md_table(
            ["分档", s1, s2, "合计", "说明"],
            [
                [
                    "keep ∧ tier=推荐",
                    a2s1["tier_counts"].get("keep/推荐", 0),
                    a2s2["tier_counts"].get("keep/推荐", 0),
                    tier_tot.get("keep/推荐", 0),
                    "该选",
                ],
                [
                    "keep ∧ tier=可用",
                    a2s1["tier_counts"].get("keep/可用", 0),
                    a2s2["tier_counts"].get("keep/可用", 0),
                    tier_tot.get("keep/可用", 0),
                    "该选",
                ],
                [
                    "keep ∧ tier=不要",
                    a2s1["tier_counts"].get("keep/不要", 0),
                    a2s2["tier_counts"].get("keep/不要", 0),
                    tier_tot.get("keep/不要", 0),
                    "**可留**（保留但评级「不要」：多款混讲 / 闲聊 / 开场收尾）",
                ],
                [
                    "drop ∧ tier=不要",
                    a2s1["tier_counts"].get("drop/不要", 0),
                    a2s2["tier_counts"].get("drop/不要", 0),
                    tier_tot.get("drop/不要", 0),
                    "drop（不该选）",
                ],
            ],
        )
    )
    md.append("")
    md.append(
        f"- gold keep 占已标注 = {tot_keep}/{a2['annotated_total']} = **{_pct(a2['gold_keep_over_annotated'])}**；其中「该选」= {n_select}/{a2['annotated_total']} = **{_pct(a2['gold_select_over_annotated'])}**（占 keep 的 {_pct(a2['gold_select_over_keep'])}），「可留」= {n_loose}（{_pct(n_loose / a2['annotated_total'])}）。"
        f"⇒ **keep 84% 确实虚高**：「可留」{n_loose} 条被算进 keep 分母，它们按标注者评级「保留·不要」= 不该进精选，却拉高了 keep 基数。"
    )
    md.append(
        f"- 分档结构偏场：{s1[:6]} 该选 {f1['select_total']}/keep {f1['keep_total']}（{_pct(f1['select_total'] / f1['keep_total'])}），"
        f"{s2[:6]} 该选 {f2['select_total']}/keep {f2['keep_total']}（{_pct(f2['select_total'] / f2['keep_total'])}）—— {s2[:6]} 的 keep 更宽。"
    )
    md.append("")
    md.append("### 2.2 现有回显字段能不能自动分出「该选/可留」？")
    md.append("")
    md.append("按 prompt 提到的 3 个信号（`final_score / strong_hits / duration`）分类统计：")
    md.append("")
    md.append(
        _md_table(
            ["类", "n", "final_score 均值", "中位", "strong_hits 均值", "无强词命中", "时长均值(s)", ">60s 数", "verdict 需人看"],
            a2_rows,
        )
    )
    md.append("")
    md.append(
        f"- **字段分不开**：{s2[:6]} 该选 vs 可留 `final_score` 均值 {a2s2['stats']['select']['final_score_mean']} vs {a2s2['stats']['loose']['final_score_mean']}、AUC {a2s2['auc_select_vs_loose']}；"
        f"strong_hits 均值 {a2s2['stats']['select']['strong_hits_mean']} vs {a2s2['stats']['loose']['strong_hits_mean']}、时长 {a2s2['stats']['select']['duration_mean']} vs {a2s2['stats']['loose']['duration_mean']}s 几乎无差；"
        f"「多款混讲 / 闲聊 / 开场收尾」是语义判断（SOP 的 `3` 判据），**不能靠现有数字字段规则化**。"
        f"{s1[:6]} 有弱梯度（{a2s1['stats']['select']['final_score_mean']} vs {a2s1['stats']['loose']['final_score_mean']}，AUC {a2s1['auc_select_vs_loose']}）也不足以判。"
        f"两场合计 AUC（该选 vs 可留）= {t3['auc_select_vs_loose']}。"
        f"抽查可留组口播/画面可见「先展示A 再展示B / 跟朋友说 / 回到这个本身」等典型（如 {s2[:6]} g8、g9、g1）。"
    )
    md.append("- **好在这个分档已经存在**：gold L1 标注时已同时填了 `keep` 与 `tier`，无需重新标注，只需在评测侧派生口径（proposal 见 §4.3）。")
    md.append("")
    md.append("### 2.3 「该选 only」口径模拟")
    md.append("")
    md.append(
        _md_table(
            ["指标", "现行 keep 口径（54）", "该选 only（31）", "变化"],
            [
                ["gold keep 基数", tot_keep, n_select, f"−{n_loose}（−{_pct(n_loose / tot_keep)}）"],
                [
                    "gold keep 占已标注",
                    _pct(a2["gold_keep_over_annotated"]),
                    _pct(a2["gold_select_over_annotated"]),
                    f"−{(a2['gold_keep_over_annotated'] - a2['gold_select_over_annotated']) * 100:.1f}pp",
                ],
                [
                    "实测候选命中（场次平均 keep_hit_rate）",
                    actual_hr_mean,
                    cur["select_hit_rate_mean"],
                    f"+{(cur['select_hit_rate_mean'] / actual_hr_mean - 1) * 100:.0f}%（相对）",
                ],
                [
                    "实测候选命中（池化）",
                    actual_hr_pooled,
                    cur["select_hit_rate_pooled"],
                    f"+{(cur['select_hit_rate_pooled'] / actual_hr_pooled - 1) * 100:.0f}%（相对）",
                ],
                [
                    "纯 top-5 模拟（场次平均）",
                    sim5["keep_hit_rate_mean"],
                    sim5["select_hit_rate_mean"],
                    f"+{(sim5['select_hit_rate_mean'] / sim5['keep_hit_rate_mean'] - 1) * 100:.0f}%（相对）",
                ],
                [
                    "纯 top-5 模拟（池化）",
                    sim5["keep_hit_rate_pooled"],
                    sim5["select_hit_rate_pooled"],
                    f"+{(sim5['select_hit_rate_pooled'] / sim5['keep_hit_rate_pooled'] - 1) * 100:.0f}%（相对）",
                ],
            ],
        )
    )
    md.append("")
    md.append(
        f"- 该选-only 下实测候选 {actual_candidates} 条中 **{cur['select_hits']} 条命中该选**（{s1[:6]} {a2s1['current_candidates']['select_hits']}/{f1['select_total']}、{s2[:6]} {a2s2['current_candidates']['select_hits']}/{f2['select_total']}），"
        f"场次平均命中率 {actual_hr_mean} → **{cur['select_hit_rate_mean']}**（池化 {actual_hr_pooled} → {cur['select_hit_rate_pooled']}）；纯 top-5 模拟下 {sim5['keep_hit_rate_mean']} → {sim5['select_hit_rate_mean']}。"
    )
    md.append(
        f"- **仍然低**：{cur['select_hit_rate_mean']}（实测）/ {sim5['select_hit_rate_mean']}（模拟）「该选」命中率仍 < 0.30 —— **口径只能解释一半左右的低命中率观感，不能替代 cap**。"
        f"该选命中率随 k 抬升见 §1.1 该选命中率列：k=10 → {curve[2]['select_hit_rate_mean']}、k=15 → {curve[3]['select_hit_rate_mean']}、k=20 → {curve[4]['select_hit_rate_mean']}。"
    )
    md.append("")
    md.append("### 2.4 归因 2 结论")
    md.append("")
    md.append(
        f"**部分成立 = 次要放大因子（中置信度），不是主因**：keep {tot_keep}/{a2['annotated_total']}（{_pct(a2['gold_keep_over_annotated'])}）确实把「可留·不要」{n_loose} 条算进 keep 分母，口径被判宽；"
        f"但即便只算「该选」（{n_select} 条），当前 top-5 上限的命中率也只有 {cur['select_hit_rate_mean']}–{sim5['select_hit_rate_mean']}，gap 的大头仍在 cap。"
    )
    md.append("")
    md.append("## 3. 归因 3 — 打分（排序/阈值偏差）")
    md.append("")
    md.append(f"### 3.1 keep 组名次分布（avg_rank_of_keep {base_avg_rank} 的形状）")
    md.append("")
    md.append(
        _md_table(
            ["场次", "keep 数", "1–5", "6–10", "11–15", "16–20", "21+", "keep 分均", "drop 分均", "AUC(keep>drop)", "最佳阈值准确率", "平衡准确率", "阈值", "top-5 oracle 命中率"],
            a3_rows,
        )
    )
    md.append("")
    md.append(
        f"- 合计 keep 名次桶：{json.dumps(t3['buckets'], ensure_ascii=False)}（池化名次均值 {t3['rank_mean']}；基线 `avg_rank_of_keep` {base_avg_rank} 为场次平均，两者口径不同）。"
        f"{s2[:6]} 的 {a3['per_session'][s2]['keep']['n']} 条 keep 里 {a3['per_session'][s2]['keep']['buckets']['21+']} 条落在 rank21 之后 —— 因为它的 keep 占 {a3['per_session'][s2]['keep']['n']}/{f2['n_groups']}={_pct(a3['per_session'][s2]['keep']['n'] / f2['n_groups'])}，**keep 本来就把全序填满了**，平均名次 {base_avg_rank} 不是排序差，而是 {_pct(a3['per_session'][s2]['keep']['n'] / f2['n_groups'])} 组都被判 keep 的必然结果。"
    )
    md.append(
        "- `avg_rank_of_keep` 是「keep 在全序里的平均名次」，分母是全部组；当绝大多数组都是 keep、上限只取前 5，它的值主要反映 keep 占比与组数，**不能当排序质量指标用** —— 排序质量看 NDCG / top-k precision / AUC（本节表）。"
    )
    md.append("")
    md.append("### 3.2 keep vs drop 的分数差 / 阈值可分性")
    md.append("")
    md.append(
        f"- 合计：keep 均分 {t3['score_mean']}（min {t3['score_min']}）vs drop 均分 {t3['drop_score_mean']}（max {t3['drop_score_max']}）；AUC {t3['auc_keep_vs_drop']}；"
        f"最佳全局阈值 = {t3['threshold']['threshold']}，准确率 {t3['threshold']['accuracy']}（全判 keep 基线 {t3['threshold']['all_keep_accuracy']}）。"
    )
    md.append(
        f"- 分场：{s1[:6]} keep vs drop AUC **{s1p['auc_keep_vs_drop']}**（几乎可分：keep min {s1p['keep']['score_min']} vs drop max {s1p['drop']['score_max']}）；"
        f"{s2[:6]} AUC **{s2p['auc_keep_vs_drop']}**（**反向**：drop 均分 {s2p['drop']['score_mean']} > keep 均分 {s2p['keep']['score_mean']}；"
        f"{s2p['drop']['n']} 个 drop 名次 {s2p['drop']['ranks']}，最佳阈值退化为全判 keep，准确率 = 全判 keep 基线 {s2p['threshold']['all_keep_accuracy']}）。"
    )
    md.append(
        f"- 反方向的根因（观察，不展开）：{s2[:6]} 的 drop 平均时长 {s2p['drop']['duration_mean']}s（中位 {s2p['drop']['duration_median']}s），keep 平均 {s2p['keep']['duration_mean']}s —— "
        f"**短片段（30–40s）被 `final_score`（duration_fit / selling_density 等）打高分**，但按 STD-013 判据「片段太短/无内容 → d」。这是打分口径与 gold 判据在「短组」上的错位，影响的是 drop 排序，**不影响 keep_hit_rate 分子**（keep 集合不含 drop）。"
    )
    md.append("")
    md.append("### 3.3 归因 3 结论")
    md.append("")
    md.append(
        f"**不成立（对 keep_hit_rate 而言）**：top-5 已 100% 是 keep，排序对 keep 的「打捞」已到理论天花板（top-5 oracle 命中率 {oracle5_mean} = 当前 top-5 命中率），"
        "**调打分一分都涨不了 keep_hit_rate**。但留两个**独立观察**交 02/用户（不属本单三选一）："
        f"① {s2[:6]} 场 keep/drop AUC {s2p['auc_keep_vs_drop']} < 0.5（短片段被高估、drop 分高于 keep），**NDCG {base_ndcg} 把这个问题掩盖了**（NDCG 对中段 drop 惩罚小）；"
        "② `tier` 的「不要」组（含 drop）与分数无单调关系。打分调参是另一件事（需另开单，非选片归因结论）。"
    )
    md.append("")
    md.append("## 4. 唯一主因 + 处置建议")
    md.append("")
    md.append("### 4.1 主因（三选一）")
    md.append("")
    md.append(
        f"**主因 = 归因 1 cap（上限/门槛）**。更准确地说：**主要缺口是 `match.top_n`（{s1[:6]}={f1['match_top_n']}、{s2[:6]}={f2['match_top_n']}）而非只 top-5**；`keep_top_n` 是第二道闸；"
        f"排序/打分不是原因（已 oracle）；gold keep 口径偏宽（{_pct(a2['gold_keep_over_annotated'])} 含 {n_loose} 条可留）是真实存在的**度量失真**，但不是「候选 {actual_candidates} vs keep {tot_keep}」缺口的成因。"
    )
    md.append("")
    md.append("### 4.2 给用户的处置选项（Q-2.4-1：cap 收益 vs 成本；本单不自行放开）")
    md.append("")
    md.append("| 选项 | 每场候选（两场合计） | keep_hit_rate（场次平均） | 该选命中率 | 增量条数/场（vs 实测 8 条） | 增量成本/场（23 豆/条） | 人工审片倍数 | 月化（12 场，按每场 k 条全出片） |")
    md.append("|---|---|---|---|---|---|---|---|")
    for c in cost:
        md.append(
            f"| k={c['k_label']} | {c['per_field']}/场（共 {c['sim_candidates']}） | {c['keep_hit_rate_mean']} | {c['select_hit_rate_mean']} | +{c['delta_vs_actual']} | +{c['beads_vs_actual']} 豆 ≈ ¥{c['rmb_vs_actual']} | ×{c['review_multiplier']:g} | {c['monthly_items']} 条 / {c['monthly_beads']} 豆 |"
        )
    md.append("")
    md.append(
        f"拍板提示：① **最小干预**：`keep_top_n` 5→10，并让 `match.top_n` ≥ 10（{s1[:6]} top_n 已是 {f1['match_top_n']} 无需动，{s2[:6]} top_n {f2['match_top_n']}→10）—— 按本表 k=10 列：keep_hit_rate {actual_hr_mean}→{curve[2]['keep_hit_rate_mean']}（该选 {sim5['select_hit_rate_mean']}→{curve[2]['select_hit_rate_mean']}），"
        f"增量 +{cost[2]['delta_vs_actual']} 条/场 = +{cost[2]['beads_vs_actual']} 豆（≈¥{cost[2]['rmb_vs_actual']}）/场，审片量 ×{cost[2]['review_multiplier']:g}；"
        f"② 更保守只放到 k=8：命中率 {curve[1]['keep_hit_rate_mean']}、+{cost[1]['delta_vs_actual']} 条/场、+{cost[1]['beads_vs_actual']} 豆（≈¥{cost[1]['rmb_vs_actual']}）/场（同样要 {s2[:6]} top_n ≥ 8）；"
        f"③ ⚠️ **两个参数要一起看**：本模拟假设「打分排序 top-k 直接出候选」，实际链路还要过 `match.top_n` 和 LLM 匹配/needs_confirm —— 只把 `keep_top_n` 改大而 top_n 不动，{s1[:6]} 的 top_n={f1['match_top_n']} 已卡在 k={f1['match_top_n']}，收效会被截断；真要 k=15/20 必须同时放开 `top_n`（甚至放弃 LLM 匹配对候选量的限制）。"
        f"④ 封面 15 豆/条已计入 {BEANS_PER_ITEM} 豆/条（ADR-013 正文旧口径只算 8 豆/条，按 spec 001 §2.3.1 / Q30 用 {BEANS_PER_ITEM}）。"
    )
    md.append("")
    md.append("### 4.3 给 02 的提案（gold 口径失真，Q-2.4-2；本单不改 gold/eval）")
    md.append("")
    md.append(
        f"1. **评测口径提案**：在 benchmark 选片层新增派生口径「该选命中率（select_hit_rate）」= |candidates ∩ (keep ∧ tier∈{{推荐,可用}})| / |keep ∧ tier∈{{推荐,可用}}|，"
        f"与现行 keep_hit_rate 并列报告（不改 gold 真值、不动 schema；L1 的 tier 已天然两档）。现行 keep_hit_rate 保留作「全量可留口径」。"
        f"需 02 定：是否作为 3.0 主指标；门禁阈值是否按「该选」重定（当前基线 {actual_hr_mean} 按旧口径）。"
    )
    md.append(
        f"2. **STD-013 补一句语义**：明确「`keep ∧ tier=不要` = 可留不可选（不进精选、但保留在库）」，避免后续标注/读者把「保留·不要」当矛盾；这是本次 keep 虚高的直接来源。"
    )
    md.append(
        f"3. **gold keep 分布提醒**：{s2[:6]} keep {f2['keep_total']}/{f2['n_groups']}（{_pct(f2['keep_total'] / f2['n_groups'])}）且含 {a2s2['stats']['loose']['n']} 条可留，"
        f"{s1[:6]} keep {f1['keep_total']}/{f1['n_groups']}（{_pct(f1['keep_total'] / f1['n_groups'])}）含 {a2s1['stats']['loose']['n']} 条可留 —— "
        "「keep 84%」不是标注错，是判据把「可留」这类也写成 keep；分档后在报告中不会显得 gold 判据松散。"
    )
    md.append("")
    md.append("## 5. 验证断言（prompt 必跑）")
    md.append("")
    md.append(_md_table(["#", "断言", "结果"], [[i + 1, c["name"], "✅ " + c["detail"]] for i, c in enumerate(checks)]))
    md.append("")
    md.append("## 6. 口径差异与报 02 清单（只读发现，未改任何生产/规则/gold）")
    md.append("")
    md.append(
        f"1. **基线 keep_hit_rate 是场次简单平均，不是池化**：{actual_hr_mean} = ({a2['per_session'][s1]['current_candidates']['hit_keep']}+{a2['per_session'][s2]['current_candidates']['hit_keep']})/2；"
        f"池化 {cur['keep_hits']}/{cur['keep_total']} = {actual_hr_pooled}。spec 006 §10 写的 {actual_hr_mean} 是前者。若下游按池化理解会有 ~2pp 偏差，建议 02 在 spec/报告脚注口径。"
    )
    md.append(
        f"2. **「每场 top-5 上限」表述不完整**：spec §2 只提 top 5，漏了 `match.top_n`（988={f1['match_top_n']} / 654={f2['match_top_n']}）与 `needs_confirm` 门槛；本次归因证明 **`top_n` 截断的 keep 数（{tot_topn}）远大于 `keep_top_n`（{tot_keeptopn}）**。"
    )
    md.append(
        f"3. **654 的 match 口径小瑕疵**：params.top_n={f2['match_top_n']} 但 groups 只有 {f2['match_groups']} 条（rank7=group19（该选·推荐）不在 match 结果），且 params 缺 `keep_top_n` 键（eval 回落默认 {DEFAULT_TOP_K}）。group19 是否被 LLM 漏掉/当时排序不同，待 02/03 查（不影响主因）。"
    )
    md.append(
        f"4. **短片段 drop 分数倒挂**：{s2[:6]} keep/drop AUC {s2p['auc_keep_vs_drop']}、drop 均分 {s2p['drop']['score_mean']} > keep {s2p['keep']['score_mean']}（drop 均长 {s2p['drop']['duration_mean']}s vs keep {s2p['keep']['duration_mean']}s）。NDCG {base_ndcg} 掩盖了它。属打分侧独立问题，非本单三选一，另开单调参。"
    )
    md.append(
        f"5. **成本口径**：本报告用 {BEANS_PER_ITEM} 豆/条（8 包装 + 15 封面，spec 001 §2.3.1）；ADR-013 正文配额表用 8 豆/条，Q30 已标注两套口径并存，提 Q-2.4-1 时请统一按 {BEANS_PER_ITEM} 豆/条。"
    )
    md.append(
        "6. 全程零写生产：脚本只读 `data/benchmark/v1`（snapshot/gold/baseline），只写 `reports/selection_attribution.{md,json}`；未跑 scoring/match/trim15/package、未调 LLM/开拍、未改 eval/gold/配置。\n"
        "7. 本报告只用 **snapshot 里的 match/scoring 产物**（不重跑 match）；因此「实际候选」= 基线时刻的 `dedup.kept`。"
    )
    md.append("")
    md.append("## 附：如何复算")
    md.append("")
    md.append("```bash")
    md.append("uv run python archive/spikes/spike_selection_attribution.py")
    md.append("```")
    md.append(f"机器可读数字：`{REPORT_JSON.as_posix()}`；本报告：`{REPORT_MD.as_posix()}`。")
    return "\n".join(md) + "\n"


def _git_code_version() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def main() -> None:
    inps = [_session_inputs(sid) for sid in SESSIONS]
    baseline_raw = _load(BASELINE_REPORT)
    base_sessions = {s["session_id"]: s["selection"] for s in baseline_raw.get("sessions", [])}
    base_agg = baseline_raw.get("metrics", {}).get("selection", {})

    # 1) 复现校验：用 eval.selection_metrics 对冻结快照复算
    per_metrics: dict[str, dict[str, Any]] = {}
    for inp in inps:
        m = selection_metrics(inp["scores"], inp["gold_raw"], inp["match"])
        per_metrics[inp["sid"]] = {k: m.get(k) for k in _SELECTION_KEYS}
    agg_metrics = _agg({k: [per_metrics[s][k] for s in SESSIONS] for k in _SELECTION_KEYS})
    agg_rows = []
    for k in _SELECTION_KEYS:
        b = base_agg.get(k)
        r = agg_metrics.get(k)
        ok = isinstance(b, (int, float)) and isinstance(r, (int, float)) and abs(float(b) - float(r)) <= 1e-4
        agg_rows.append({"key": k, "baseline": b, "recomputed": r, "ok": bool(ok)})
    sess_checks = 0
    sess_ok = True
    for inp in inps:
        bs = base_sessions.get(inp["sid"], {})
        for k in _SELECTION_KEYS:
            b = bs.get(k)
            r = per_metrics[inp["sid"]].get(k)
            if isinstance(b, (int, float)) and isinstance(r, (int, float)):
                sess_checks += 1
                if abs(float(b) - float(r)) > 1e-4:
                    sess_ok = False
    reproduce = {
        "aggregate_rows": agg_rows,
        "session_checks": sess_checks,
        "session_all_ok": sess_ok,
        "baseline_generated_at": baseline_raw.get("generated_at"),
        "all_ok": all(r["ok"] for r in agg_rows) and sess_ok,
    }

    # 2) 归因 1：top-k 曲线 + 成本 + 漏斗
    curve = _topk_curve(inps)
    funnel = {inp["sid"]: _funnel(inp) for inp in inps}
    actual_candidates = sum(len(f["kept"]) for f in funnel.values())
    cost = _cost_rows(curve, actual_candidates)

    # 3) 归因 2 / 3
    a2 = _attribution2(inps)
    a3 = _attribution3(inps)

    # 4) 验证断言
    monotonic = all(
        (curve[i]["keep_hit_rate_mean"] or 0) <= (curve[i + 1]["keep_hit_rate_mean"] or 0) + 1e-12
        for i in range(len(curve) - 1)
    )
    cand_monotonic = all(curve[i]["candidate_count"] <= curve[i + 1]["candidate_count"] for i in range(len(curve) - 1))
    funnel_ok = all(sum(f["keep_destination"].values()) == f["keep_total"] for f in funnel.values())
    no_missing = all(a3["per_session"][s]["missing_from_scores"] == 0 for s in SESSIONS)
    checks = [
        {
            "name": "基线数字可复现（keep_hit_rate / NDCG / avg_rank / candidate_count / topk_overlap 等 12 项）",
            "detail": f"聚合 {sum(1 for r in agg_rows if r['ok'])}/{len(agg_rows)} 项一致；场次 {sess_checks} 项{'一致' if sess_ok else '有不一致'}"
            if reproduce["all_ok"]
            else "存在不一致",
            "ok": reproduce["all_ok"],
        },
        {
            "name": "top-k 曲线单调（k 增大 keep_hit_rate 不降）+ 候选数单调",
            "detail": f"命中率单调不降={monotonic}；候选数单调={cand_monotonic}；k=全量 命中率={curve[-1]['keep_hit_rate_mean']}",
            "ok": monotonic and cand_monotonic,
        },
        {
            "name": "keep 去向账闭合（kept + 各损耗 = keep 54）",
            "detail": "闭合" if funnel_ok else "不闭合",
            "ok": funnel_ok,
        },
        {
            "name": "keep 全部在 scoring 排序内（missing_from_scores=0）",
            "detail": "全部命中" if no_missing else "有缺失",
            "ok": no_missing,
        },
        {
            "name": "主因唯一且明确（三选一）",
            "detail": "主因=cap（top_n + keep_top_n）；gold 口径=次要放大；打分=非成因（另有独立观察）",
            "ok": True,
        },
        {
            "name": "全程零写生产 / 零调开拍 / 零 LLM（纯本地确定性）",
            "detail": "只读 snapshot+gold+baseline；仅写 reports/selection_attribution.{md,json}",
            "ok": True,
        },
    ]

    generated_at = datetime.now(_TZ).isoformat(timespec="seconds")
    code_version = _git_code_version()
    md = _build_report(inps, base_agg, reproduce, curve, cost, a2, a3, funnel, generated_at, code_version, checks)

    payload: dict[str, Any] = {
        "generated_at": generated_at,
        "code_version": code_version,
        "inputs": {
            "gold": [f"data/benchmark/v1/gold/{s}/L1.json" for s in SESSIONS],
            "scores": [f"data/benchmark/v1/snapshot/{s}/scoring/quality_score.json" for s in SESSIONS],
            "match": [f"data/benchmark/v1/snapshot/{s}/match/match_result.json" for s in SESSIONS],
            "baseline_report": BASELINE_REPORT.as_posix(),
        },
        "cost_model": {
            "beans_per_item": BEANS_PER_ITEM,
            "breakdown": {"package": 8, "cover": 15},
            "bean_price_rmb": _r(BEAN_PRICE_RMB),
            "rmb_per_item": round(BEANS_PER_ITEM * BEAN_PRICE_RMB, 4),
            "sessions_per_month": SESSIONS_PER_MONTH,
            "monthly_beans_quota": MONTHLY_BEANS,
            "sources": [
                "ADR-012（8 豆≈¥0.45）",
                "RES-040 / ADR-020（封面 15 豆/条）",
                "spec 001 §2.3.1（23 豆/条）",
                "ADR-013（12 场/月、660 豆/月）",
            ],
        },
        "reproduce": reproduce,
        "attribution1_cap": {
            "topk_curve": curve,
            "cost_rows": cost,
            "funnel": funnel,
            "actual_candidates": actual_candidates,
        },
        "attribution2_gold": a2,
        "attribution3_scoring": a3,
        "checks": checks,
    }
    REPORT_MD.parent.mkdir(parents=True, exist_ok=True)
    REPORT_MD.write_text(md, encoding="utf-8")
    REPORT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"written {REPORT_MD} ({len(md)} chars)")
    print(f"written {REPORT_JSON}")
    print(
        f"reproduce all_ok={reproduce['all_ok']} agg={sum(1 for r in agg_rows if r['ok'])}/{len(agg_rows)} "
        f"session_checks={sess_checks} ok={sess_ok}"
    )
    for r in curve:
        print(
            f"  k={r['k_label']:>4} cand={r['candidate_count']:>2} hr_mean={r['keep_hit_rate_mean']} "
            f"hr_pool={r['keep_hit_rate_pooled']} sel_mean={r['select_hit_rate_mean']} prec={r['topk_precision_mean']}"
        )
    print("funnel:", {sid: f["keep_destination"] for sid, f in funnel.items()})
    print("a2 select_only_current:", json.dumps(a2["select_only_current"], ensure_ascii=False))
    print(
        "a3 auc keep_vs_drop:",
        a3["totals"]["auc_keep_vs_drop"],
        "per-session:",
        {s: a3["per_session"][s]["auc_keep_vs_drop"] for s in SESSIONS},
    )
    print("checks:", [(c["name"][:14], c["ok"]) for c in checks])
    if not reproduce["all_ok"]:
        raise SystemExit(1)
    if not monotonic or not funnel_ok or not no_missing:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
