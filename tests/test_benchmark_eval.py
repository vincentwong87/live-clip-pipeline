"""``liveclip.benchmark.eval`` 单测 —— 三层指标 / diff / 结论三元 / 端到端只读评测。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from liveclip.benchmark.eval import (
    EvalResult,
    compute_conclusions,
    compute_diff,
    copy_metrics,
    finishing_metrics,
    lexicon_metrics,
    run_eval,
    selection_metrics,
    shape_metrics,
)
from liveclip.benchmark.label import write_gold
from liveclip.benchmark.manifest import add_version
from liveclip.core.config import BenchmarkLlmEvalConfig, ConfigError, load_benchmark_llm_config


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _gold_l1(pairs: list[tuple[int, str]]) -> list[dict[str, Any]]:
    return [
        {"group_id": gid, "keep": keep, "tier": "推荐" if keep == "keep" else "不要"}
        for gid, keep in pairs
    ]


def test_selection_metrics_perfect_ranking() -> None:
    scores = [
        {"group_id": 1, "final_score": 90.0},
        {"group_id": 2, "final_score": 80.0},
        {"group_id": 3, "final_score": 70.0},
    ]
    gold = _gold_l1([(1, "keep"), (2, "keep"), (3, "drop")])
    match = {"params": {"keep_top_n": 2}, "dedup": {"kept": [1, 2], "dropped": []}}

    out = selection_metrics(scores, gold, match)

    assert out["gold_annotated"] == 3
    assert out["gold_keep"] == 2
    assert out["gold_drop"] == 1
    assert out["candidate_count"] == 2
    assert out["keep_hit_rate"] == 1.0
    assert out["candidate_precision"] == 1.0
    assert out["topk_k"] == 2
    assert out["topk_overlap"] == 1.0
    assert out["topk_recall"] == 1.0
    assert out["ndcg"] == 1.0
    assert out["avg_rank_of_keep"] == 1.5
    assert out["gold_keep_missing_from_scores"] == 0


def test_selection_metrics_mismatched_ranking() -> None:
    scores = [
        {"group_id": 2, "final_score": 90.0},
        {"group_id": 3, "final_score": 80.0},
        {"group_id": 1, "final_score": 70.0},
    ]
    gold = _gold_l1([(1, "keep"), (2, "drop"), (3, "drop")])
    match = {"params": {"keep_top_n": 2}, "dedup": {"kept": [2, 3], "dropped": []}}

    out = selection_metrics(scores, gold, match)

    assert out["keep_hit_rate"] == 0.0
    assert out["candidate_precision"] == 0.0
    assert out["topk_overlap"] == 0.0
    assert out["topk_recall"] == 0.0
    assert out["ndcg"] == 0.5
    assert out["avg_rank_of_keep"] == 3.0


def test_selection_metrics_without_match_or_scores_are_none() -> None:
    gold = _gold_l1([(1, "keep")])
    out = selection_metrics(None, gold, None)
    assert out["topk_k"] == 0
    assert out["keep_hit_rate"] is None
    assert out["ndcg"] is None
    assert out["avg_rank_of_keep"] is None
    assert out["gold_keep_missing_from_scores"] == 1


def test_selection_metrics_empty_gold() -> None:
    out = selection_metrics([{"group_id": 1, "final_score": 1.0}], [], None)
    assert out["gold_annotated"] == 0
    assert out["ndcg"] is None
    assert out["topk_overlap"] is None


def test_lexicon_metrics() -> None:
    unmatched: list[dict[str, Any]] = [{"word": "a", "count": 2}, {"word": "b", "count": 1}]
    gold: list[dict[str, Any]] = [
        {"word": "a", "decision": "不收"},
        {"word": "b", "decision": "收", "asr_wrong": True},
    ]
    out = lexicon_metrics(unmatched, gold)
    assert out["unmatched_count"] == 2
    assert out["unmatched_occurrences"] == 3
    assert out["gold_l3_total"] == 2
    assert out["gold_l3_accept"] == 1
    assert out["gold_l3_reject"] == 1
    assert out["gold_l3_reject_rate"] == 0.5
    assert out["gold_l3_asr_wrong"] == 1
    assert out["typo_rate"] is None
    assert lexicon_metrics(None, [])["unmatched_count"] is None


def test_copy_metrics() -> None:
    gold = [
        {
            "group_id": 1,
            "title_usable": "可用",
            "desc_usable": "需改",
            "selling_usable": "不可用",
            "issues": ["错字：四经角踝", "夸大"],
        },
        {
            "group_id": 2,
            "title_usable": "可用",
            "desc_usable": "可用",
            "selling_usable": "可用",
            "issues": [],
        },
    ]
    out = copy_metrics(gold)
    assert out["gold_l2_groups"] == 2
    assert out["items_total"] == 6
    assert out["items_usable"] == 4
    assert out["items_needs_fix"] == 1
    assert out["items_unusable"] == 1
    assert out["gold_usable_rate"] == round(4 / 6, 4)
    assert out["typo_hits"] == 1
    assert out["exaggeration_hits"] == 1
    assert out["issue_counts"]["错字：四经角踝"] == 1
    assert copy_metrics([])["gold_usable_rate"] is None


def test_copy_metrics_negative_examples_excluded_from_positive_stats() -> None:
    """反例（group_id >= 1000）不进正常统计，单独统计 negative_*。"""
    gold: list[dict[str, Any]] = [
        {
            "group_id": 1,
            "title_usable": "可用",
            "desc_usable": "可用",
            "selling_usable": "可用",
            "issues": ["错字：四经角踝", "夸大"],
        },
        {
            "group_id": 1001,
            "title_usable": "可用",
            "desc_usable": "可用",
            "selling_usable": "不可用",
            "issues": ["卖点不成立", "夸大"],
        },
        {
            "group_id": 1002,
            "title_usable": "可用",
            "desc_usable": "需改",
            "selling_usable": "可用",
            "issues": ["卖点不成立：编造工艺"],
        },
        {
            "group_id": 1003,
            "title_usable": "可用",
            "desc_usable": "可用",
            "selling_usable": "可用",
            "issues": [],
        },
    ]
    out = copy_metrics(gold)
    # 反例不进 gold_l2_groups / items_* / issue_counts / typo / exaggeration
    assert out["gold_l2_groups"] == 1
    assert out["items_total"] == 3
    assert out["items_usable"] == 3
    assert out["items_needs_fix"] == 0
    assert out["items_unusable"] == 0
    assert out["gold_usable_rate"] == 1.0
    assert out["typo_hits"] == 1
    assert out["exaggeration_hits"] == 1
    assert out["issue_counts"] == {"错字：四经角踝": 1, "夸大": 1}
    # 反例单独统计：1001（不可用）/ 1002（卖点不成立）被识别，1003 漏检
    assert out["negative_count"] == 3
    assert out["negative_correct"] == 2
    assert out["negative_correct_rate"] == round(2 / 3, 4)


def test_copy_metrics_no_negative_rate_none_and_missing_group_id_is_positive() -> None:
    no_neg = copy_metrics(
        [
            {
                "group_id": 1,
                "title_usable": "可用",
                "desc_usable": "可用",
                "selling_usable": "可用",
                "issues": [],
            }
        ]
    )
    assert no_neg["negative_count"] == 0
    assert no_neg["negative_correct"] == 0
    assert no_neg["negative_correct_rate"] is None

    # 缺 group_id 的旧 gold 行按正片统计（向后兼容）
    legacy = copy_metrics(
        [
            {
                "title_usable": "需改",
                "desc_usable": "可用",
                "selling_usable": "可用",
                "issues": ["错字：甲"],
            }
        ]
    )
    assert legacy["gold_l2_groups"] == 1
    assert legacy["items_total"] == 3
    assert legacy["items_needs_fix"] == 1
    assert legacy["items_usable"] == 2
    assert legacy["issue_counts"] == {"错字：甲": 1}
    assert legacy["negative_count"] == 0
    assert legacy["negative_correct_rate"] is None

    # 边界 1000 也算反例（>= 1000）；任一字段「不可用」即识别
    edge = copy_metrics(
        [
            {
                "group_id": 1000,
                "title_usable": "不可用",
                "desc_usable": "可用",
                "selling_usable": "可用",
                "issues": [],
            }
        ]
    )
    assert edge["gold_l2_groups"] == 0
    assert edge["items_total"] == 0
    assert edge["gold_usable_rate"] is None
    assert edge["negative_count"] == 1
    assert edge["negative_correct"] == 1
    assert edge["negative_correct_rate"] == 1.0


def test_shape_metrics() -> None:
    match = {"dedup": {"kept": [1, 2], "dropped": [{"group_id": 3}]}}
    trim = {
        "rows": [
            {"group": 1, "status": "ok", "duration": 10.0, "selling_points_hit": ["a", "b"]},
            {"group": 2, "status": "ok", "duration": 30.0, "selling_points_hit": ["c"]},
            {"group": 2, "status": "failed", "duration": 999.0},
        ],
        "groups_total": 2,
        "succeeded": 2,
        "failed": 1,
        "skipped": 0,
    }
    checklist = {
        "checklist": [
            {"group": 1, "selling_points": ["a", "b"]},
            {"group": 2, "selling_points": ["c", "d", "e"]},
        ]
    }
    out = shape_metrics(None, match, trim, checklist)
    assert out["trimmed_count"] == 2
    assert out["duration_mean"] == 20.0
    assert out["duration_median"] == 20.0
    assert out["duration_min"] == 10.0
    assert out["duration_max"] == 30.0
    assert out["dropped_rate"] == round(1 / 3, 4)
    assert out["selling_point_retention"] == 0.6
    assert out["trim_groups_total"] == 2 and out["trim_failed"] == 1
    empty = shape_metrics(None, None, None, None)
    assert empty["trimmed_count"] == 0
    assert empty["dropped_rate"] is None
    assert empty["selling_point_retention"] is None


def test_finishing_metrics() -> None:
    gold_l4: list[dict[str, Any]] = [
        # 正片 3：2 对 1 错（含 1 个 selling_complete=部分）
        {
            "group_id": 7,
            "selling_complete": "完整",
            "no_chitchat": True,
            "no_wrong_style": True,
            "no_overlap": True,
            "verdict": "对",
        },
        {
            "group_id": 8,
            "selling_complete": "完整",
            "no_chitchat": True,
            "no_wrong_style": True,
            "no_overlap": True,
            "verdict": "对",
        },
        {
            "group_id": 20,
            "selling_complete": "部分",
            "no_chitchat": True,
            "no_wrong_style": True,
            "no_overlap": True,
            "verdict": "错",
        },
        # 反例 2（group_id >= 1000）：均 verdict=错
        {
            "group_id": 1007,
            "selling_complete": "缺失",
            "no_chitchat": True,
            "no_wrong_style": True,
            "no_overlap": True,
            "verdict": "错",
        },
        {
            "group_id": 1008,
            "selling_complete": "部分",
            "no_chitchat": False,
            "no_wrong_style": True,
            "no_overlap": True,
            "verdict": "错",
        },
    ]
    out = finishing_metrics(gold_l4)
    assert out["positive_count"] == 3
    assert out["positive_correct"] == 2
    assert out["positive_correct_rate"] == round(2 / 3, 4)
    assert out["negative_count"] == 2
    assert out["negative_correct"] == 2
    assert out["negative_correct_rate"] == 1.0
    assert out["selling_complete_missing"] == 0
    assert out["selling_complete_partial"] == 1
    assert out["has_chitchat"] == 0

    # 边界：无正片 / 无反例 ⇒ 对应 rate 为 None
    only_negative = [row for row in gold_l4 if row["group_id"] >= 1000]
    out_neg = finishing_metrics(only_negative)
    assert out_neg["positive_count"] == 0
    assert out_neg["positive_correct_rate"] is None
    assert out_neg["negative_correct_rate"] == 1.0

    only_positive = [row for row in gold_l4 if row["group_id"] < 1000]
    out_pos = finishing_metrics(only_positive)
    assert out_pos["positive_correct_rate"] == round(2 / 3, 4)
    assert out_pos["negative_count"] == 0
    assert out_pos["negative_correct_rate"] is None

    empty = finishing_metrics([])
    assert empty["positive_count"] == 0 and empty["negative_count"] == 0
    assert empty["positive_correct_rate"] is None and empty["negative_correct_rate"] is None


def _metrics(
    sample: int = 6, *, hit: float = 0.5, unmatched: int = 10, rate: float = 0.5
) -> dict[str, Any]:
    return {
        "selection": {
            "gold_annotated": sample,
            "gold_keep": 3,
            "gold_drop": 3,
            "keep_hit_rate": hit,
            "topk_overlap": 0.5,
            "ndcg": 0.8,
            "avg_rank_of_keep": 2.0,
        },
        "lexicon": {
            "gold_l3_total": sample,
            "unmatched_count": unmatched,
            "gold_l3_reject_rate": 0.3,
        },
        "copy": {
            "gold_l2_groups": sample,
            "items_total": 18,
            "items_needs_fix": 2,
            "items_unusable": 1,
            "gold_usable_rate": rate,
            "typo_hits": 0,
            "exaggeration_hits": 0,
        },
        "shape": {"trimmed_count": 8, "dropped_rate": 0.17, "selling_point_retention": 0.9},
    }


def test_compute_diff_and_conclusions_improved_is_pass() -> None:
    base = _metrics(hit=0.5, unmatched=10)
    cur = _metrics(hit=0.8, unmatched=8)
    diff = compute_diff(cur, base)

    rows = {(r["layer"], r["metric"]): r for r in diff["rows"]}
    assert rows[("selection", "keep_hit_rate")]["delta"] == 0.3
    assert rows[("selection", "keep_hit_rate")]["verdict"] == "改善"
    assert rows[("lexicon", "unmatched_count")]["delta"] == -2
    assert rows[("lexicon", "unmatched_count")]["verdict"] == "改善"
    assert rows[("shape", "dropped_rate")]["verdict"] == "观察"

    conc = compute_conclusions(cur, diff)
    assert conc["layers"]["selection"]["conclusion"] == "通过"
    assert conc["layers"]["lexicon"]["conclusion"] == "通过"
    assert conc["layers"]["copy"]["conclusion"] == "通过"
    assert conc["overall"] == "通过"


def test_compute_conclusions_degraded() -> None:
    base = _metrics(hit=0.8, unmatched=8)
    cur = _metrics(hit=0.5, unmatched=12)
    diff = compute_diff(cur, base)
    conc = compute_conclusions(cur, diff)
    assert conc["layers"]["selection"]["conclusion"] == "退化"
    assert conc["layers"]["lexicon"]["conclusion"] == "退化"
    assert conc["overall"] == "退化"


def test_compute_conclusions_insufficient_sample_or_no_baseline() -> None:
    small = _metrics(sample=3)
    conc_small = compute_conclusions(small, compute_diff(small, small))
    assert conc_small["layers"]["selection"]["conclusion"] == "不可判"
    assert "样本量" in conc_small["layers"]["selection"]["reason"]
    assert conc_small["overall"] == "不可判"

    enough = _metrics()
    conc_no_base = compute_conclusions(enough, None)
    assert conc_no_base["layers"]["selection"]["conclusion"] == "不可判"
    assert "无基线" in conc_no_base["layers"]["selection"]["reason"]


def _make_fixture_root(tmp_path: Path) -> Path:
    """最小数据树：一场 s1（manifest + v1 + 生产产物 + 少量 gold）。"""
    root = tmp_path / "data"
    sid = "s1"
    (root / "sessions" / sid).mkdir(parents=True)
    recut = root / "recut" / sid
    _write_json(
        recut / "scoring" / "quality_score.json",
        {
            "scores": [
                {"group_id": 7, "final_score": 75.0, "verdict": "✅ 自动放行", "duration": 30.0},
                {"group_id": 8, "final_score": 60.0, "verdict": "⚠️ 需人看", "duration": 12.0},
            ]
        },
    )
    _write_json(recut / "scoring" / "unmatched_words.json", [{"word": "x", "count": 2}])
    _write_json(
        recut / "match" / "match_result.json",
        {
            "params": {"keep_top_n": 1},
            "dedup": {"kept": [7], "dropped": [{"group_id": 8, "reason": "超出出片上限"}]},
        },
    )
    (recut / "trimmed").mkdir(parents=True)
    _write_json(
        recut / "trimmed" / "trim_report.json",
        {
            "rows": [{"group": 7, "status": "ok", "duration": 30.0, "selling_points_hit": ["a"]}],
            "groups_total": 1,
            "succeeded": 1,
            "failed": 0,
            "skipped": 0,
        },
    )
    _write_json(
        recut / "quality_checklist.json",
        {"checklist": [{"group": 7, "selling_points": ["a", "b"]}]},
    )
    assert add_version(root, [sid], "fixture") == "v1"
    version_dir = root / "benchmark" / "v1"
    write_gold(
        version_dir,
        "L1",
        [
            {"group_id": 7, "keep": "keep", "tier": "推荐", "annotator": "t", "annotated_at": "t"},
            {"group_id": 8, "keep": "drop", "tier": "不要", "annotator": "t", "annotated_at": "t"},
        ],
        session_id=sid,
    )
    write_gold(
        version_dir,
        "L3",
        [{"word": "x", "decision": "不收", "annotator": "t", "annotated_at": "t"}],
        session_id=sid,
    )
    write_gold(
        version_dir,
        "L2",
        [
            {
                "group_id": 7,
                "title_usable": "可用",
                "desc_usable": "可用",
                "selling_usable": "需改",
                "issues": ["夸大"],
                "annotator": "t",
                "annotated_at": "t",
            }
        ],
        session_id=sid,
    )
    return root


def test_run_eval_end_to_end_first_run_and_baseline_diff(tmp_path: Path) -> None:
    root = _make_fixture_root(tmp_path)
    version_dir = root / "benchmark" / "v1"

    first = run_eval(version_dir, None)
    assert first.benchmark_version == "v1"
    baseline_file = version_dir / "baseline" / "metrics.json"
    assert baseline_file.is_file()
    assert first.baseline_dir == (version_dir / "baseline").as_posix()
    assert first.diff is None
    assert first.conclusions["overall"] == "不可判"
    sel = first.metrics["selection"]
    assert sel["gold_annotated"] == 2
    assert sel["keep_hit_rate"] == 1.0
    assert sel["ndcg"] == 1.0
    assert first.metrics["lexicon"]["unmatched_count"] == 1
    assert first.metrics["lexicon"]["gold_l3_reject_rate"] == 1.0
    assert first.metrics["copy"]["gold_usable_rate"] == round(2 / 3, 4)
    assert first.metrics["copy"]["exaggeration_hits"] == 1
    assert first.metrics["shape"]["dropped_rate"] == 0.5
    assert first.metrics["shape"]["selling_point_retention"] == 0.5
    assert first.llm_eval["status"] == "disabled"
    assert any("s1_baseline.json" in n for n in first.notes)

    # 确定性：再跑一次（无 --baseline）指标逐字段一致，且不覆盖已有基线
    second = run_eval(version_dir, None)
    assert second.metrics == first.metrics
    assert any("未覆盖" in n for n in second.notes)

    # 带基线：diff 出现、指标一致 → 持平（样本不足仍不可判）
    third = run_eval(version_dir, version_dir / "baseline")
    assert third.diff is not None
    assert third.metrics == first.metrics
    assert any(r["verdict"] == "持平" for r in third.diff["rows"])

    # json 往返
    restored = EvalResult.from_dict(third.to_dict())
    assert restored.metrics == third.metrics
    assert restored.conclusions == third.conclusions
    assert restored.sessions == third.sessions


def test_run_eval_missing_version_raises(tmp_path: Path) -> None:
    version_dir = tmp_path / "data" / "benchmark" / "v9"
    version_dir.mkdir(parents=True)
    with pytest.raises(ValueError, match="manifest"):
        run_eval(version_dir, None)


def test_benchmark_llm_config_loader(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        "[benchmark.llm_eval]\nenabled = false\nmax_tokens_per_run = 1234\n", encoding="utf-8"
    )
    cfg = load_benchmark_llm_config(cfg_path)
    assert isinstance(cfg, BenchmarkLlmEvalConfig)
    assert cfg.enabled is False
    assert cfg.model == "MiniMax-M3.1-Flash"
    assert cfg.max_tokens_per_run == 1234
    assert cfg.max_calls == 20

    bad = tmp_path / "bad.toml"
    bad.write_text("[benchmark.llm_eval]\nunknown_field = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_benchmark_llm_config(bad)

    empty = tmp_path / "empty.toml"
    empty.write_text("", encoding="utf-8")
    assert load_benchmark_llm_config(empty) == BenchmarkLlmEvalConfig()


def test_compute_diff_cross_style_forces_unjudgeable() -> None:
    base = {**_metrics(hit=0.9, unmatched=5), "style": "dense"}
    cur = {**_metrics(hit=0.5, unmatched=12), "style": "original"}
    diff = compute_diff(cur, base)

    assert diff["style_mismatch"] is True
    assert "跨风格不可比" in str(diff.get("reason", ""))
    # 数值 diff 仍可列出
    rows = {(r["layer"], r["metric"]): r for r in diff["rows"]}
    assert rows[("selection", "keep_hit_rate")]["delta"] == -0.4
    # 判定行强制不可判，不产出「退化」/「改善」
    verdicts = {r["verdict"] for r in diff["rows"] if r["direction"] != 0}
    assert verdicts == {"不可判"}
    assert all(r["verdict"] != "退化" for r in diff["rows"])

    conc = compute_conclusions(cur, diff)
    assert conc["overall"] == "不可判"
    assert "跨风格不可比" in conc["overall_reason"]
    for layer in ("selection", "lexicon", "copy"):
        assert conc["layers"][layer]["conclusion"] == "不可判"
        assert "跨风格不可比" in conc["layers"][layer]["reason"]


def test_compute_diff_same_style_still_judges() -> None:
    base = {**_metrics(hit=0.5, unmatched=10), "style": "dense"}
    cur = {**_metrics(hit=0.8, unmatched=8), "style": "dense"}
    diff = compute_diff(cur, base)
    assert diff["style_mismatch"] is False
    assert "reason" not in diff
    assert compute_conclusions(cur, diff)["overall"] == "通过"


def test_run_eval_records_style_from_manifest(tmp_path: Path) -> None:
    root = _make_fixture_root(tmp_path)
    version_dir = root / "benchmark" / "v1"
    manifest_payload = json.loads(
        (root / "benchmark" / "manifest.json").read_text(encoding="utf-8")
    )
    manifest_payload["versions"][0]["sessions"][0]["style"] = "original"
    (root / "benchmark" / "manifest.json").write_text(
        json.dumps(manifest_payload, ensure_ascii=False), encoding="utf-8"
    )

    first = run_eval(version_dir, None)
    assert first.style == "original"
    assert first.to_dict()["style"] == "original"
    assert first.metrics["style"] == "original"
    baseline = json.loads((version_dir / "baseline" / "metrics.json").read_text(encoding="utf-8"))
    assert baseline["style"] == "original"
    assert baseline["metrics"]["style"] == "original"
