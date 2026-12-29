"""2.0 选片打分单测（``steps/scoring.py`` + ``steps/match._select_groups``）。

**纯函数层 + tmp_path 落盘断言** —— 不碰 ffmpeg / 网络 / LLM。

覆盖：
- 搬迁等价：八维权重（合计 1.0）与校准阈值 == ADR-036 第一轮校准值（逐字一致）
- 拆筐：``over_n``（质检清单里的 ``duration_over_n``）是**纯展示字段** —— 超时不降分
  （``final_score == quality_score``）、无「时长超 N」淘汰档
- 硬淘汰过滤（``match._select_groups``）：取 TopN 前过滤 ``❌ 故障`` / ``❌ 孤组``；
  超时组可进；候选不足 TopN 时**不回填**淘汰组
- 未命中词：``unmatched_words.json`` = ``[{word, count}]``，按 count 降序、word 升序
- 切组三参数单一来源 = ``config.toml [steps.grouping]``（scoring/subcopy/trim15concat 同值）
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from liveclip.core.config import (
    MatchConfig,
    ScoreConfig,
    SubCopyConfig,
    Trim15ConcatConfig,
    load_step_config,
)
from liveclip.core.errors import HardFailure
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.steps import scoring
from liveclip.steps.match import _select_groups

REPO_ROOT = Path(__file__).resolve().parents[1]


# ── 搬迁等价（权重 / 阈值 / 词库）─────────────────────────────────────────────


def test_default_weights_match_adr036_first_round() -> None:
    """八维权重 == ADR-036 决策 3 第 1 轮校准值（合计 1.0）。"""
    expected = {
        "duration_fit": 0.10,
        "selling_density": 0.15,
        "topic_entry": 0.17,
        "unit_switch": 0.10,
        "silence_ratio": 0.08,
        "selling_richness": 0.15,
        "strong_selling": 0.15,
        "topic_completeness": 0.10,
    }
    assert expected == scoring.DEFAULT_WEIGHTS
    assert len(scoring.DEFAULT_WEIGHTS) == 8
    assert sum(scoring.DEFAULT_WEIGHTS.values()) == pytest.approx(1.0)
    assert scoring._weights_from_cfg(ScoreConfig()) == expected


def test_score_config_thresholds_match_adr036_first_round() -> None:
    """阈值（满分线 / 插值锚点）与台账校准值逐字一致 —— 搬迁不许改数值。"""
    cfg = ScoreConfig()
    assert cfg.selling_density_full == 12.0
    assert cfg.selling_density_low == 1.0
    assert cfg.unit_switch_full_min == 3.0
    assert cfg.unit_switch_full_max == 5.0
    assert cfg.unit_switch_high == 6.0
    assert cfg.silence_full == 0.03
    assert cfg.silence_low == 0.30
    assert cfg.richness_full == 10.0
    assert cfg.richness_base == 3.0
    assert cfg.richness_base_score == 5.0
    assert cfg.strong_full == 0.60
    assert cfg.strong_low == 0.40
    assert cfg.duration_ideal_min == 30.0
    assert cfg.duration_ideal_max == 60.0
    assert cfg.duration_short == 4.0
    assert cfg.duration_mid_min == 7.0
    assert cfg.duration_long_decay == 0.2
    assert cfg.duration_long_min == 75.0
    assert cfg.duration_long_max == 90.0
    assert cfg.duration_long_score_max == 7.0
    assert cfg.duration_long_score_min == 3.0
    assert cfg.duration_overlong_score == 2.0
    assert cfg.entry_fast == 5.0
    assert cfg.entry_slow == 20.0
    assert cfg.entry_slow_score == 3.0
    assert cfg.freshness_over_30_days == 1.0
    assert cfg.freshness_15_to_30_days == 0.95
    assert cfg.freshness_7_to_15_days == 0.90
    assert cfg.freshness_under_7_days == 0.80


def test_weights_not_summing_to_one_hard_fails() -> None:
    """权重合计 ≠ 1.0 ⇒ 报错停（权重漂了分数没意义）。"""
    bad = dataclasses.replace(ScoreConfig(), weight_duration_fit=0.50)
    with pytest.raises(HardFailure, match=r"1\.0"):
        scoring._weights_from_cfg(bad)


def test_score_function_anchor_values() -> None:
    """八维函数的锚点值（ADR-036 决策 3）。"""
    cfg = ScoreConfig()
    assert scoring.score_duration_fit(45.0, cfg) == 10.0
    assert scoring.score_duration_fit(20.0, cfg) == 7.0
    assert scoring.score_duration_fit(100.0, cfg) == 2.0
    assert scoring.score_topic_completeness(3) == 10.0
    assert scoring.score_topic_completeness(1) == 5.0
    assert scoring.score_topic_completeness(5) == 8.0
    assert scoring.score_topic_completeness(7) == 6.0
    assert scoring.score_topic_completeness(8) == 4.0
    assert scoring.score_selling_density(6, 30.0, cfg) == 10.0  # 12 个/分 = 满分线
    assert scoring.score_silence_ratio(0.02, cfg) == 10.0
    assert scoring.score_silence_ratio(0.31, cfg) == 3.0
    assert scoring.freshness_factor(None, cfg) == 1.0
    assert scoring.freshness_factor(40.0, cfg) == 1.0
    assert scoring.freshness_factor(20.0, cfg) == 0.95
    assert scoring.freshness_factor(10.0, cfg) == 0.90
    assert scoring.freshness_factor(3.0, cfg) == 0.80


# ── 打分主流程夹具（tmp_path，纯本地 JSON）──────────────────────────────────


def _write_scoring_inputs(ws: Workspace, checklist_rows: list[dict[str, Any]]) -> None:
    ws.segments.mkdir(parents=True, exist_ok=True)
    ws.recut.mkdir(parents=True, exist_ok=True)
    (ws.segments / "plan.json").write_text(
        json.dumps({"ledger": {"segments": [{"start": 0.0, "end": 400.0, "style_code": ""}]}}),
        encoding="utf-8",
    )
    # 两个 dense 单元间隔 90s > gap 50 ⇒ 切成两组（style_index = 1, 2）
    analysis = {
        "segments": [
            {
                "segment_id": 1,
                "dense_ranges": [
                    {
                        "start": 0.0,
                        "end": 10.0,
                        "selling_points": ["火星词甲", "火星词乙", "火星词丙"],
                    },
                    {
                        "start": 100.0,
                        "end": 110.0,
                        "selling_points": ["火星词乙", "火星词丙", "火星词丁"],
                    },
                ],
            }
        ]
    }
    (ws.segments / "analysis_llm.json").write_text(json.dumps(analysis), encoding="utf-8")
    (ws.segments / "transcript.json").write_text(
        json.dumps(
            {
                "sentences": [
                    {"start": 0.0, "end": 4.0, "text": "火星词甲很好"},
                    {"start": 100.0, "end": 104.0, "text": "火星词乙不错"},
                ]
            }
        ),
        encoding="utf-8",
    )
    (ws.recut / "quality_checklist.json").write_text(
        json.dumps({"checklist": checklist_rows}, ensure_ascii=False), encoding="utf-8"
    )


def _default_checklist() -> list[dict[str, Any]]:
    return [
        {
            "group": 1,
            "group_range": [0.0, 10.0],
            "unit_count": 1,
            "final_duration": 10.0,
            "selling_points": ["火星词甲", "火星词乙"],
            "input_duration": 12.0,
            "saved_seconds": 1.0,
            "verdict": "✅ 自动放行",
        },
        {
            "group": 2,
            "group_range": [100.0, 110.0],
            "unit_count": 1,
            "final_duration": 70.0,  # > max_group_duration 60 ⇒ 超时，但仅展示
            "selling_points": ["火星词乙", "火星词丙"],
            "input_duration": 80.0,
            "saved_seconds": 1.0,
            "verdict": "✅ 自动放行",
        },
    ]


def _run_scoring(tmp_path: Path, checklist_rows: list[dict[str, Any]]) -> dict[str, Any]:
    ws = Workspace(root=tmp_path, session_id="s1")
    _write_scoring_inputs(ws, checklist_rows)
    outcome = scoring.run(ws, ScoreConfig(), ReportWriter(run_id="t", stage="scoring"))
    assert outcome.exit_code == 0
    payload: dict[str, Any] = json.loads(
        (ws.recut / "scoring" / "quality_score.json").read_text(encoding="utf-8")
    )
    return payload


def test_over_n_is_display_only_and_does_not_lower_score(tmp_path: Path) -> None:
    """超时组只标 ``over_n=true``，不降分（final_score == quality_score）、不淘汰。"""
    payload = _run_scoring(tmp_path, _default_checklist())
    rows = {row["group_id"]: row for row in payload["scores"]}

    over_row = rows[2]
    assert over_row["over_n"] is True
    assert over_row["verdict"] == "✅ 自动放行"
    assert over_row["final_score"] == over_row["quality_score"]
    assert any("仅展示字段" in note for note in over_row["notes"])
    assert any("不淘汰" in note for note in over_row["notes"])

    # 未超时的组 over_n=False，且同样 final == quality（无发布历史 ⇒ 系数 1.0）
    assert rows[1]["over_n"] is False
    assert rows[1]["final_score"] == rows[1]["quality_score"]


def test_hard_elimination_verdict_notes_only_two_tiers(tmp_path: Path) -> None:
    """verdict 只有 ❌ 故障 / ❌ 孤组 两档硬淘汰 —— 无「时长超 N」淘汰档。"""
    bad_rows = _default_checklist()
    bad_rows[0]["verdict"] = "❌ 故障"
    bad_rows[1]["verdict"] = "❌ 孤组"
    payload = _run_scoring(tmp_path, bad_rows)
    for row in payload["scores"]:
        # 硬淘汰只是 notes 留痕（真正过滤在 match._select_groups）
        assert any("质检硬淘汰" in note for note in row["notes"]), row
        assert row["verdict"] in ("❌ 故障", "❌ 孤组")


def test_unmatched_words_sorted_by_count_desc_then_word_asc(tmp_path: Path) -> None:
    """未命中词清单 = [{word, count}]，按 count 降序、word 升序。"""
    _run_scoring(tmp_path, _default_checklist())
    path = tmp_path / "work" / "s1" / "recut" / "scoring" / "unmatched_words.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == [
        {"word": "火星词乙", "count": 2},
        {"word": "火星词丙", "count": 1},
        {"word": "火星词甲", "count": 1},
    ]
    # 结构：每项只含 word/count；排序键单调
    for item in data:
        assert set(item) == {"word", "count"}
    keys = [(-item["count"], item["word"]) for item in data]
    assert keys == sorted(keys)


# ── 硬淘汰过滤（match._select_groups）─────────────────────────────────────


def _write_scores(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text(json.dumps({"scores": rows}, ensure_ascii=False), encoding="utf-8")
    return path


def test_select_groups_filters_hard_eliminated_but_keeps_over_n(tmp_path: Path) -> None:
    """取 TopN 前过滤 ❌ 故障 / ❌ 孤组；超时组可进；不足 TopN 不回填淘汰组。"""
    rows = [
        {"group_id": 1, "final_score": 90.0, "verdict": "✅ 自动放行", "over_n": False},
        {"group_id": 2, "final_score": 99.0, "verdict": "❌ 故障", "over_n": False},
        {"group_id": 3, "final_score": 98.0, "verdict": "❌ 孤组", "over_n": False},
        {"group_id": 4, "final_score": 80.0, "verdict": "✅ 自动放行", "over_n": True},
        {"group_id": 5, "final_score": 70.0, "verdict": "⚠️ 需人看", "over_n": False},
    ]
    path = _write_scores(tmp_path / "quality_score.json", rows)

    selected = _select_groups(path, MatchConfig(top_n=3), None)
    assert [g["group_id"] for g in selected] == [1, 4, 5]
    # 超时组（4）能进 TopN
    assert selected[1]["over_n"] is True

    # 候选不足 TopN 时不回填淘汰组：top_n=10 仍只有 3 个
    selected_big = _select_groups(path, MatchConfig(top_n=10), None)
    assert [g["group_id"] for g in selected_big] == [1, 4, 5]

    # top_n=1 只取最高分的合法组
    selected_top1 = _select_groups(path, MatchConfig(top_n=1), None)
    assert [g["group_id"] for g in selected_top1] == [1]


# ── 切组参数单一来源 [steps.grouping] ─────────────────────────────────────


def test_grouping_params_single_source_in_real_config() -> None:
    """scoring / subcopy / trim15concat 都读 [steps.grouping] 同一组值。"""
    scoring_cfg = load_step_config(REPO_ROOT / "config.toml", "scoring", ScoreConfig)
    subcopy_cfg = load_step_config(REPO_ROOT / "config.toml", "subcopy", SubCopyConfig)
    trim_cfg = load_step_config(REPO_ROOT / "config.toml", "trim15concat", Trim15ConcatConfig)
    assert (
        scoring_cfg.group_gap_seconds,
        scoring_cfg.max_group_duration,
        scoring_cfg.min_selling_points,
    ) == (50.0, 60.0, 3)
    assert (
        subcopy_cfg.group_gap_seconds,
        subcopy_cfg.max_group_duration,
        subcopy_cfg.min_selling_points,
    ) == (50.0, 60.0, 3)
    assert (
        trim_cfg.group_gap_seconds,
        trim_cfg.max_group_duration,
        trim_cfg.min_selling_points,
    ) == (50.0, 60.0, 3)


def test_grouping_params_injected_from_tmp_config(tmp_path: Path) -> None:
    """改 [steps.grouping] 三个值 ⇒ 三个步骤类读到同一组新值（不各自带默认值）。"""
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        'default_account = "t"\n'
        "[accounts.t]\n"
        "[steps.grouping]\ngap_seconds = 33.0\nmax_group_duration = 45.0\nmin_selling_points = 2\n",
        encoding="utf-8",
    )
    scoring_cfg = load_step_config(cfg_path, "scoring", ScoreConfig)
    subcopy_cfg = load_step_config(cfg_path, "subcopy", SubCopyConfig)
    trim_cfg = load_step_config(cfg_path, "trim15concat", Trim15ConcatConfig)
    for group in (
        (
            scoring_cfg.group_gap_seconds,
            scoring_cfg.max_group_duration,
            scoring_cfg.min_selling_points,
        ),
        (
            subcopy_cfg.group_gap_seconds,
            subcopy_cfg.max_group_duration,
            subcopy_cfg.min_selling_points,
        ),
        (trim_cfg.group_gap_seconds, trim_cfg.max_group_duration, trim_cfg.min_selling_points),
    ):
        assert group == (33.0, 45.0, 2)


def test_scoring_loads_word_tables_from_std005(tmp_path: Path) -> None:
    """词库加载与 glossary（STD-005 唯一权威源）一致 —— 不在 scoring 里存镜像词。"""
    from liveclip.glossary import (
        load_carrier_words,
        load_strong_selling_points,
        load_weak_selling_points,
    )

    payload = _run_scoring(tmp_path, _default_checklist())
    params = payload["params"]
    assert params["strong_word_count"] == len(load_strong_selling_points())
    assert params["carrier_word_count"] == len(load_carrier_words())
    assert params["weak_word_count"] == len(load_weak_selling_points())
    assert params["strong_word_count"] > 0
