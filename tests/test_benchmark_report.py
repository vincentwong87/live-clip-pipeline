"""``liveclip.benchmark.report`` 单测 —— md/json 渲染 + 基线 diff 展示 + 往返。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from liveclip.benchmark.eval import EvalResult
from liveclip.benchmark.report import render_markdown, render_report


def _result(
    *,
    diff: dict[str, Any] | None = None,
    overall: str = "不可判",
    baseline_dir: str | None = None,
) -> EvalResult:
    metrics: dict[str, Any] = {
        "selection": {
            "gold_annotated": 6,
            "keep_hit_rate": 0.75,
            "ndcg": 0.9,
            "avg_rank_of_keep": 2.0,
        },
        "lexicon": {"gold_l3_total": 6, "unmatched_count": 3, "typo_rate": None},
        "copy": {"gold_l2_groups": 6, "gold_usable_rate": 0.5, "issue_counts": {"夸大": 2}},
        "shape": {"trimmed_count": 8, "dropped_rate": 0.17},
    }
    conclusions: dict[str, Any] = {
        "overall": overall,
        "overall_reason": "示例说明",
        "layers": {
            "selection": {
                "conclusion": "不可判",
                "sample": 6,
                "min_samples": 5,
                "reason": "无基线",
            },
            "lexicon": {"conclusion": "不可判", "sample": 6, "min_samples": 5, "reason": "无基线"},
            "copy": {"conclusion": "不可判", "sample": 6, "min_samples": 5, "reason": "无基线"},
            "shape": {"conclusion": "观察项", "sample": 8, "min_samples": None, "reason": "辅助"},
        },
    }
    return EvalResult(
        benchmark_version="v1",
        generated_at="2026-12-27T15:30:00+08:00",
        version_dir="data/benchmark/v1",
        report_dir="data/benchmark/v1/reports",
        code_version="abc1234",
        config_sha256="deadbeef",
        baseline_dir=baseline_dir,
        sessions=(
            {
                "session_id": "s1",
                "gold_samples": {"L1": 6, "L3": 6, "L2": 6},
                "selection": {
                    "keep_hit_rate": 0.75,
                    "topk_overlap": 0.6,
                    "ndcg": 0.9,
                    "avg_rank_of_keep": 2.0,
                },
                "lexicon": {"unmatched_count": 3},
                "copy": {"gold_usable_rate": 0.5},
                "shape": {"trimmed_count": 8, "dropped_rate": 0.17},
            },
        ),
        metrics=metrics,
        diff=diff,
        conclusions=conclusions,
        llm_eval={
            "enabled": False,
            "model": "MiniMax-M3.1-Flash",
            "max_tokens_per_run": 20000,
            "max_calls": 20,
            "status": "disabled",
            "metrics": None,
            "note": "LLM 文案评分默认关闭",
        },
        notes=("首次运行：已落基线快照",),
    )


def test_render_markdown_contains_sections_and_no_baseline_notice() -> None:
    md = render_markdown(_result())
    assert "# benchmark 评测报告 — v1" in md
    assert "**总评：不可判**" in md
    assert "选片层（L1）" in md and "词库层（L3）" in md and "文案层（L2）" in md
    assert "形态层（辅助观察" in md
    assert "无基线对比" in md
    assert "LLM 评测" in md and "`disabled`" in md
    assert "s1" in md
    assert "夸大=2" in md
    assert "首次运行：已落基线快照" in md


def test_render_markdown_with_diff_table() -> None:
    diff = {
        "rows": [
            {
                "layer": "selection",
                "metric": "keep_hit_rate",
                "baseline": 0.5,
                "current": 0.75,
                "delta": 0.25,
                "direction": 1,
                "direction_label": "越高越好",
                "verdict": "改善",
            },
            {
                "layer": "lexicon",
                "metric": "unmatched_count",
                "baseline": 2,
                "current": 3,
                "delta": 1,
                "direction": -1,
                "direction_label": "越低越好",
                "verdict": "退化",
            },
        ]
    }
    md = render_markdown(
        _result(diff=diff, overall="退化", baseline_dir="data/benchmark/v1/baseline")
    )
    assert "与基线 diff" in md
    assert "keep_hit_rate" in md
    assert "改善" in md and "退化" in md
    assert "越高越好" in md and "越低越好" in md
    assert "无基线对比" not in md


def test_render_report_writes_md_and_json_idempotently(tmp_path: Path) -> None:
    report_dir = tmp_path / "reports"
    result = _result().to_dict()
    result["report_dir"] = report_dir.as_posix()
    eval_result = EvalResult.from_dict(result)

    md_path, json_path = render_report(eval_result)

    assert md_path == report_dir / "v1_20261227-153000.md"
    assert json_path == report_dir / "v1_20261227-153000.json"
    assert md_path.is_file() and json_path.is_file()
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["benchmark_version"] == "v1"
    assert payload["metrics"]["selection"]["keep_hit_rate"] == 0.75
    restored = EvalResult.from_dict(payload)
    assert restored.metrics == eval_result.metrics
    assert restored.llm_eval == eval_result.llm_eval

    # 重渲染：同名覆盖（幂等，不新增文件）
    md_again, json_again = render_report(restored)
    assert (md_again, json_again) == (md_path, json_path)
    assert sorted(p.name for p in report_dir.iterdir()) == [
        "v1_20261227-153000.json",
        "v1_20261227-153000.md",
    ]
