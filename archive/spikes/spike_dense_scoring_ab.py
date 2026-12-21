"""prompt-03-dense-scoring-ab-compare：dense 选片打分 A 方案纯对比取证（一次性探针）。

零豆 / 零剪辑 / 零 LLM —— 纯本地算 json 字段：

- 输入 1：``data/recut/<session>/scoring/quality_score.json``（40 组八维分 + final_score）
- 输入 2：``data/spike/dense/full-e2e/stage1_stats.json``（40 组 ``subclause_total_s`` = dense 精剪预估时长）

做什么：只把 ``duration_fit`` 一维从「组时长」换成「``subclause_total_s``」，
其余 7 维 ``dim_scores`` 原样复用，按 config.toml ``[steps.scoring]`` 的八维权重
重算 ``final_score``，重排 Top7，并与现状 Top7 对比；另做 3 套分段敏感性。

用法::

    uv run python archive/spikes/spike_dense_scoring_ab.py
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from liveclip.core.config import ScoreConfig, load_step_config

ROOT = Path(__file__).resolve().parent.parent
SESSION = "7719888801599179541"
QUALITY_PATH = ROOT / f"data/recut/{SESSION}/scoring/quality_score.json"
STAGE1_PATH = ROOT / "data/spike/dense/full-e2e/stage1_stats.json"
CONFIG_PATH = ROOT / "config.toml"
DEST = ROOT / "data/spike/dense/scoring-ab"

#: 八维权重字段名（config.toml [steps.scoring] 的 weight_*）。
DIMS: tuple[str, ...] = (
    "duration_fit",
    "selling_density",
    "topic_entry",
    "unit_switch",
    "silence_ratio",
    "selling_richness",
    "strong_selling",
    "topic_completeness",
)

#: dense 挑句层地板（与 trim15concat._DENSE_MIN_OUT_SECONDS 同口径，硬编码在 prompt 里）。
MIN_OUT_SECONDS = 15.0
#: 核心判据阈值（subclause_total_s ≥ 15s 的组 = 「精剪够长」）。
FLOOR_SECONDS = 15.0


def dense_duration_fit_default(t: float) -> float:
    """默认分段（02 给）：<15→0；15–18→4；18–30→10；>30 每超 1s −0.2，下限 3。"""
    if t < 15.0:
        return 0.0
    if t < 18.0:
        return 4.0
    if t <= 30.0:
        return 10.0
    return max(3.0, 10.0 - 0.2 * (t - 30.0))


def dense_duration_fit_a(t: float) -> float:
    """敏感性 a：放宽下界到 15 —— 15–30s 满分。"""
    if t < 15.0:
        return 0.0
    if t <= 30.0:
        return 10.0
    return max(3.0, 10.0 - 0.2 * (t - 30.0))


def dense_duration_fit_b(t: float) -> float:
    """敏感性 b：收紧下界到 20 —— 20–30s 满分；15–20s 沿用「贴线 4 分」；<15→0。"""
    if t < 15.0:
        return 0.0
    if t < 20.0:
        return 4.0
    if t <= 30.0:
        return 10.0
    return max(3.0, 10.0 - 0.2 * (t - 30.0))


def dense_duration_fit_b_strict(t: float) -> float:
    """敏感性 b 的严格读法（补充观察）：<20s 直接记 0；20–30s 满分。"""
    if t < 20.0:
        return 0.0
    if t <= 30.0:
        return 10.0
    return max(3.0, 10.0 - 0.2 * (t - 30.0))


VARIANTS: dict[str, tuple[str, Callable[[float], float]]] = {
    "default": ("18–30s 满分（<15→0；15–18→4；>30 每超 1s −0.2 下限 3）", dense_duration_fit_default),
    "a": ("15–30s 满分（放宽下界到 15；<15→0）", dense_duration_fit_a),
    "b": ("20–30s 满分（收紧下界到 20；15–20→4；<15→0）", dense_duration_fit_b),
    "b_strict": ("20–30s 满分（严格读法：<20→0）—— 补充观察，非 prompt 要求", dense_duration_fit_b_strict),
}


def _weights(cfg: ScoreConfig) -> dict[str, float]:
    """从 config.toml 读八维权重（不写死）；合计 ≠1.0 直接报错停。"""
    weights = {dim: float(getattr(cfg, f"weight_{dim}")) for dim in DIMS}
    total = sum(weights.values())
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"config.toml [steps.scoring] 八维权重合计 = {total:.6f}（应为 1.0）")
    return weights


def _weighted_quality(dim_scores: dict[str, float], weights: dict[str, float]) -> float:
    """与 liveclip.steps.scoring 同口径：Σ(dim×weight) × 10（未舍入）。"""
    return sum(dim_scores[dim] * weights[dim] for dim in DIMS) * 10.0


def _top(n: int, rows: list[dict[str, Any]], key: str, baseline_key: str) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: (-r[key], -r[baseline_key], int(r["group_id"])))[:n]


def main() -> int:
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    cfg = load_step_config(CONFIG_PATH, "scoring", ScoreConfig)
    weights = _weights(cfg)

    quality = json.loads(QUALITY_PATH.read_text(encoding="utf-8"))
    stage1 = json.loads(STAGE1_PATH.read_text(encoding="utf-8"))
    q_rows: list[dict[str, Any]] = list(quality["scores"])
    s_rows: list[dict[str, Any]] = list(stage1["rows"])

    # ── 步骤 1：对齐 ────────────────────────────────────────────────
    q_by = {int(r["group_id"]): r for r in q_rows}
    s_by = {int(r["group"]): r for r in s_rows}
    missing_in_stage1 = sorted(set(q_by) - set(s_by))
    missing_in_quality = sorted(set(s_by) - set(q_by))
    if missing_in_stage1 or missing_in_quality or len(q_by) != len(q_rows) or len(s_by) != len(s_rows):
        raise ValueError(
            f"对齐失败：quality 有而 stage1 无 {missing_in_stage1}；"
            f"stage1 有而 quality 无 {missing_in_quality}；"
            f"条数 {len(q_rows)}/{len(s_rows)}；唯一 {len(q_by)}/{len(s_by)}"
        )

    aligned: list[dict[str, Any]] = []
    baseline_mismatch: list[dict[str, Any]] = []
    for gid in sorted(q_by):
        q = q_by[gid]
        s = s_by[gid]
        sub_total = round(float(s["subclause_total_s"]), 3)
        dims = {dim: float(q["dim_scores"][dim]) for dim in DIMS}
        # 自检：用落盘（已舍入 3 位）的 dim_scores 复算，应回到原 quality_score
        recheck = round(_weighted_quality(dims, weights) * float(q.get("freshness_factor", 1.0)), 2)
        if abs(recheck - float(q["final_score"])) > 0.011:
            baseline_mismatch.append(
                {"group_id": gid, "recheck": recheck, "stored_final": q["final_score"]}
            )
        aligned.append(
            {
                "group_id": gid,
                "group_range": q["group_range"],
                "duration": float(q["duration"]),
                "subclause_total_s": sub_total,
                "passed_floor_15s": bool(s.get("passed_floor_15s")),
                "dim_scores_old": dims,
                "freshness_factor": float(q.get("freshness_factor", 1.0)),
                "quality_old": float(q["quality_score"]),
                "final_old": float(q["final_score"]),
                "rank_old": 0,  # 事后填
            }
        )

    # 现状排序（按落盘 final_score 降序；同分按 group_id 升序）
    order_old = sorted(aligned, key=lambda r: (-r["final_old"], r["group_id"]))
    for i, row in enumerate(order_old, start=1):
        row["rank_old"] = i

    # ── 步骤 3：每个变体重算 duration_fit + final ──────────────────
    variant_out: dict[str, Any] = {}
    for vname, (vdesc, vfunc) in VARIANTS.items():
        rows: list[dict[str, Any]] = []
        for base in aligned:
            dims_new = dict(base["dim_scores_old"])
            dims_new["duration_fit"] = vfunc(base["subclause_total_s"])
            q_new = _weighted_quality(dims_new, weights)
            final_new = round(q_new * base["freshness_factor"], 2)
            rows.append(
                {
                    "group_id": base["group_id"],
                    "group_range": base["group_range"],
                    "duration": base["duration"],
                    "subclause_total_s": base["subclause_total_s"],
                    "duration_fit_old": round(base["dim_scores_old"]["duration_fit"], 3),
                    "duration_fit_new": dims_new["duration_fit"],
                    "final_old": base["final_old"],
                    "final_new": final_new,
                    "rank_old": base["rank_old"],
                }
            )
        ranked = sorted(rows, key=lambda r: (-r["final_new"], -r["final_old"], r["group_id"]))
        for i, row in enumerate(ranked, start=1):
            row["rank_new"] = i
        top7 = [r for r in ranked if r["rank_new"] <= 7]
        cutoff = ranked[6]["final_new"]
        tie_at_cut = [r["group_id"] for r in ranked if abs(r["final_new"] - cutoff) < 1e-9]
        tie_below = (
            ranked[7]["final_new"] if len(ranked) > 7 else None
        )
        top_ids = [r["group_id"] for r in top7]
        old_ids = [r["group_id"] for r in order_old[:7]]
        variant_out[vname] = {
            "desc": vdesc,
            "top7": top7,
            "top10_ids": [r["group_id"] for r in ranked[:10]],
            "top7_ids": top_ids,
            "overlap_with_baseline": sorted(set(top_ids) & set(old_ids)),
            "overlap_count_with_baseline": len(set(top_ids) & set(old_ids)),
            "ge15_count_in_top7": sum(1 for r in top7 if r["subclause_total_s"] >= FLOOR_SECONDS),
            "ge15_groups_in_top7": [r["group_id"] for r in top7 if r["subclause_total_s"] >= FLOOR_SECONDS],
            "cutoff_score_rank7": cutoff,
            "rank8_score": tie_below,
            "tie_group_ids_at_rank7_score": tie_at_cut,
            "full_ranking": [
                {
                    "rank": r["rank_new"],
                    "group_id": r["group_id"],
                    "final_new": r["final_new"],
                    "final_old": r["final_old"],
                    "subclause_total_s": r["subclause_total_s"],
                    "duration": r["duration"],
                }
                for r in ranked
            ],
        }

    # ── 步骤 2：现状 Top7 明细 ───────────────────────────────────────
    base_top7 = []
    for r in aligned:
        if r["rank_old"] <= 7:
            base_top7.append(
                {
                    "group_id": r["group_id"],
                    "duration": r["duration"],
                    "subclause_total_s": r["subclause_total_s"],
                    "final_old": r["final_old"],
                    "duration_fit_old": round(r["dim_scores_old"]["duration_fit"], 3),
                }
            )

    # ── 分布 / 覆盖集 ────────────────────────────────────────────────
    subs = sorted(r["subclause_total_s"] for r in aligned)
    ge15_groups = sorted(r["group_id"] for r in aligned if r["subclause_total_s"] >= FLOOR_SECONDS)
    ge18_groups = sorted(r["group_id"] for r in aligned if r["subclause_total_s"] >= 18.0)
    ge20_groups = sorted(r["group_id"] for r in aligned if r["subclause_total_s"] >= 20.0)
    ge30_groups = sorted(r["group_id"] for r in aligned if r["subclause_total_s"] >= 30.0)
    gt30_groups = sorted(r["group_id"] for r in aligned if r["subclause_total_s"] > 30.0)

    # 各变体 top7 对 ge15 集合的覆盖
    for v in variant_out.values():
        covered = sorted(set(v["top7_ids"]) & set(ge15_groups))
        v["coverage_of_ge15_groups"] = covered
        v["coverage_count"] = len(covered)
        v["coverage_of_ge15_text"] = f"{len(covered)}/{len(ge15_groups)}"

    # 变体之间 Top7 两两重叠
    vnames = list(variant_out)
    pairwise = {
        f"{a} vs {b}": sorted(set(variant_out[a]["top7_ids"]) & set(variant_out[b]["top7_ids"]))
        for i, a in enumerate(vnames)
        for b in vnames[i + 1 :]
    }

    dist: dict[str, Any] = {
        "subclause_total_s_sorted": subs,
        "min": subs[0],
        "median": (subs[19] + subs[20]) / 2 if len(subs) % 2 == 0 else subs[len(subs) // 2],
        "max": subs[-1],
        "count_lt15": sum(1 for x in subs if x < 15.0),
        "count_ge15": len(ge15_groups),
        "count_ge18": len(ge18_groups),
        "count_ge20": len(ge20_groups),
        "count_ge30": len(ge30_groups),
        "count_gt30": len(gt30_groups),
        "ge15_groups": ge15_groups,
        "ge15_detail": [
            {"group_id": r["group_id"], "subclause_total_s": r["subclause_total_s"]}
            for r in sorted(aligned, key=lambda x: -x["subclause_total_s"])
            if r["subclause_total_s"] >= FLOOR_SECONDS
        ],
        "ge20_groups": ge20_groups,
        "gt30_groups": gt30_groups,
    }
    payload = {
        "generated_at": now,
        "session": SESSION,
        "sources": {
            "quality_score": str(QUALITY_PATH.relative_to(ROOT)),
            "stage1_stats": str(STAGE1_PATH.relative_to(ROOT)),
            "config": str(CONFIG_PATH.relative_to(ROOT)),
        },
        "weights_from_config": weights,
        "checks": {
            "n_quality": len(q_rows),
            "n_stage1": len(s_rows),
            "n_aligned": len(aligned),
            "missing_in_stage1": missing_in_stage1,
            "missing_in_quality": missing_in_quality,
            "baseline_recheck_mismatch": baseline_mismatch,
        },
        "distribution": dist,
        "baseline_top7": base_top7,
        "variants": variant_out,
        "pairwise_top7_overlap": pairwise,
    }
    DEST.mkdir(parents=True, exist_ok=True)
    out_path = DEST / "scoring_ab.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ── 控制台摘要 ──────────────────────────────────────────────────
    print(f"对齐 {len(aligned)} 组；baseline 复算不一致 {len(baseline_mismatch)} 条；权重 {weights}")
    print(f"subclause_total_s: min {subs[0]} / median {dist['median']} / max {subs[-1]}")
    print(
        f"  <15s: {dist['count_lt15']} | >=15s: {len(ge15_groups)} {ge15_groups} | "
        f">=18s: {len(ge18_groups)} | >=20s: {len(ge20_groups)} | >=30s: {len(ge30_groups)}"
    )
    print("baseline Top7:", [(r["group_id"], r["final_old"], r["subclause_total_s"]) for r in base_top7])
    for vname, v in variant_out.items():
        print(f"[{vname}] overlap_with_baseline={v['overlap_count_with_baseline']} {v['overlap_with_baseline']}")
        print(f"  top7={v['top7_ids']}  ge15_in_top7={v['ge15_count_in_top7']}/7  cover={v['coverage_of_ge15_text']}")
        print(
            f"  rank7_score={v['cutoff_score_rank7']} rank8_score={v['rank8_score']} "
            f"tie_at_rank7={v['tie_group_ids_at_rank7_score']}"
        )
    print("pairwise:", pairwise)
    print(f"落盘 -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
