"""2.0 编排层单测（``run_batch.py`` / ``run_upload_prepare.py`` / ``run_cover.py`` / ``run_package.py``）。

**不真跑 pipeline（不烧豆）** —— 只调纯函数 / 构造步骤列表 / 写 tmp_path 假产物。
外部依赖（开拍 / LLM / 网络）一律不碰。

覆盖：
- 双线步骤序（``--line recut`` / ``--line preselect``，前半段相同）
- 关口：llm 无款号标注关口；manual 停/不停由 ``--apply-labels`` 决定；只透传 match
- 参数透传：``--max-items`` 只透传 package；``--resume-from`` 含 5 个新步名；
  cover 无 ``--category`` / 无 ``--max-items``，``--mode`` 跟 match 走
- match 默认档 llm
- D-2 AI 质检 role（``_evaluate_release``）：机械层 + 主观层 + 配置可改结果
- ``_publish_gate_state``：全 auto 不停 / 有 manual 停 / 缺失保守停
- resume mode 校验（``_check_resume_match_mode``）
- dedup 消费（``_matched_skus`` / ``_matched_cover_secs`` / ``_load_items_from_recut``）
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from liveclip.core.config import GateConfig, MatchConfig, load_step_config

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str) -> Any:
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"liveclip_test_script_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


RB = _load_script("run_batch")
RUP = _load_script("run_upload_prepare")
RPK = _load_script("run_package")
RCV = _load_script("run_cover")

COMMON_STEPS = [
    "download",
    "segment",
    "cut",
    "prescreen",
    "asr",
    "analyze",
    "entrypoint",
    "subclip",
]
RECUT_TAIL = [
    "recut_candidates",
    "subcopy",
    "scoring",
    "match",
    "trim15concat",
    "package",
    "cover",
    "upload_prepare",
]
PRESELECT_TAIL = [
    "chat_analysis",
    "merge",
    "resegment",
    "preselect",
    "copy",
    "package",
    "cleanup",
    "cover",
    "upload_prepare",
]


# ── 公共辅助 ────────────────────────────────────────────────────────────


def _write_config(path: Path, match_mode: str | None = "llm") -> Path:
    body = "" if match_mode is None else f'[steps.match]\nmode = "{match_mode}"\n'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _args(
    root: Path,
    config: Path,
    extra: list[str] | None = None,
) -> argparse.Namespace:
    argv = ["--session", "s1", "--root", str(root), "--config", str(config)]
    if extra:
        argv += extra
    return cast(argparse.Namespace, RB.build_parser().parse_args(argv))


def _steps(args: argparse.Namespace) -> list[tuple[str, list[str], str, list[Path]]]:
    result: list[tuple[str, list[str], str, list[Path]]] = RB._build_steps(args, "s1")
    return result


def _step_by_name(
    steps: list[tuple[str, list[str], str, list[Path]]], name: str
) -> tuple[str, list[str], str, list[Path]]:
    for step in steps:
        if step[0] == name:
            return step
    raise AssertionError(f"未找到步骤 {name}")


# ── 双线步骤序 ───────────────────────────────────────────────────────────


def test_recut_line_step_order(tmp_path: Path) -> None:
    args = _args(tmp_path, _write_config(tmp_path / "config.toml", "llm"))
    names = [s[0] for s in _steps(args)]
    assert names == COMMON_STEPS + RECUT_TAIL


def test_preselect_line_step_order_and_shared_prefix(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path / "config.toml", "llm")
    recut_names = [s[0] for s in _steps(_args(tmp_path, cfg))]
    preselect_names = [s[0] for s in _steps(_args(tmp_path, cfg, ["--line", "preselect"]))]
    assert preselect_names == COMMON_STEPS + PRESELECT_TAIL
    # 两条线前半段（download → subclip）完全相同
    assert recut_names[: len(COMMON_STEPS)] == preselect_names[: len(COMMON_STEPS)]


# ── 关口 ────────────────────────────────────────────────────────────────


def test_llm_mode_has_no_match_label_gate(tmp_path: Path) -> None:
    args = _args(tmp_path, _write_config(tmp_path / "config.toml", "llm"))
    steps = _steps(args)
    gates = {name: gate for name, _argv, gate, _needs in steps if gate}
    assert RB.GATE_MATCH_LABEL not in gates
    assert gates == {"upload_prepare": RB.GATE_PUBLISH}


def test_manual_mode_stops_at_match_gate_without_apply_labels(tmp_path: Path) -> None:
    args = _args(tmp_path, _write_config(tmp_path / "config.toml", "manual"))
    match_step = _step_by_name(_steps(args), "match")
    assert match_step[2] == RB.GATE_MATCH_LABEL


def test_manual_mode_with_apply_labels_does_not_stop_and_passes_arg(tmp_path: Path) -> None:
    labels = '{"group01": "101-25B31"}'
    args = _args(
        tmp_path,
        _write_config(tmp_path / "config.toml", "manual"),
        ["--apply-labels", labels],
    )
    steps = _steps(args)
    match_argv = _step_by_name(steps, "match")[1]
    assert _step_by_name(steps, "match")[2] == ""
    assert "--apply-labels" in match_argv
    assert match_argv[match_argv.index("--apply-labels") + 1] == labels
    # --apply-labels 只透传 match（其它步骤的 argv 不得含它）
    carriers = [name for name, argv, _gate, _needs in steps if "--apply-labels" in argv]
    assert carriers == ["match"]


# ── 参数透传 ─────────────────────────────────────────────────────────────


def test_max_items_forwarded_only_to_package(tmp_path: Path) -> None:
    args = _args(
        tmp_path,
        _write_config(tmp_path / "config.toml", "llm"),
        ["--max-items", "3"],
    )
    steps = _steps(args)
    package_argv = _step_by_name(steps, "package")[1]
    assert "--max-items" in package_argv
    assert package_argv[package_argv.index("--max-items") + 1] == "3"
    carriers = [name for name, argv, _gate, _needs in steps if "--max-items" in argv]
    assert carriers == ["package"]
    assert "--max-items" not in _step_by_name(steps, "cover")[1]


def test_resume_from_accepts_new_step_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _write_config(tmp_path / "config.toml", "llm")
    for step_name in ("recut_candidates", "subcopy", "scoring", "match", "trim15concat"):
        args = _args(
            tmp_path,
            cfg,
            ["--dry-run", "--resume-from", step_name],
        )
        code = RB._run_session(args, "s1")
        assert code == RB.EXIT_OK, step_name
    capsys.readouterr()


def test_resume_from_unknown_step_returns_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _write_config(tmp_path / "config.toml", "llm")
    args = _args(tmp_path, cfg, ["--dry-run", "--resume-from", "nope"])
    assert RB._run_session(args, "s1") == RB.EXIT_USAGE
    capsys.readouterr()


def test_cover_parser_has_mode_but_no_category_or_max_items() -> None:
    parser = RCV.build_parser()
    options = set(parser._option_string_actions)
    assert "--mode" in options
    assert "--category" not in options
    assert "--max-items" not in options
    ns = parser.parse_args(["--session", "s1"])
    assert ns.mode == "manual"


def test_cover_mode_follows_match_mode(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path / "config.toml", "llm")
    steps = _steps(_args(tmp_path, cfg))
    cover_argv = _step_by_name(steps, "cover")[1]
    assert cover_argv[cover_argv.index("--mode") + 1] == "llm"
    assert "--category" not in cover_argv


def test_package_parser_has_max_items() -> None:
    parser = RPK.build_parser()
    assert "--max-items" in parser._option_string_actions
    assert parser.parse_args(["--session", "s1"]).max_items == 5


# ── match 默认档 llm ────────────────────────────────────────────────────


def test_match_config_default_mode_is_llm(tmp_path: Path) -> None:
    assert MatchConfig().mode == "llm"
    cfg_path = _write_config(tmp_path / "empty.toml", None)
    assert load_step_config(cfg_path, "match", MatchConfig).mode == "llm"
    assert RB._match_mode(str(tmp_path / "missing.toml")) == "llm"


# ── D-2 AI 质检 role：_evaluate_release ─────────────────────────────────


def _release_fixture(
    tmp_path: Path,
    *,
    verdict: str = "✅ 自动放行",
    status: str = "confirmed",
    sku: str = "101-25B31",
    no_match: bool = False,
    cover: bool = True,
    with_copy: bool = True,
    with_checklist: bool = True,
    with_match: bool = True,
    stop_reason: str = "",
) -> dict[str, Any]:
    recut = tmp_path / "recut" / "s1"
    packaged = tmp_path / "clips" / "_packaged"
    packaged.mkdir(parents=True, exist_ok=True)
    (recut / "match").mkdir(parents=True, exist_ok=True)
    key = "s1@0.000"
    copy_path = tmp_path / "copy.json"
    if with_copy:
        copy_path.write_text(json.dumps([{"style_index": 1, "start": 0.0}]), encoding="utf-8")
    if with_checklist:
        (recut / "quality_checklist.json").write_text(
            json.dumps({"checklist": [{"group": 1, "verdict": verdict}]}, ensure_ascii=False),
            encoding="utf-8",
        )
    if with_match:
        (recut / "match" / "match_result.json").write_text(
            json.dumps(
                {
                    "groups": [
                        {
                            "group_id": 1,
                            "assignment": {"status": status, "sku": sku},
                            "no_match": no_match,
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    if cover:
        (packaged / f"{key}.cover.jpg").write_bytes(b"fake-cover")
    item = RUP.PrepareItem(key=key, stop_reason=stop_reason)
    return {
        "items": [item],
        "recut_dir": recut,
        "copy_path": copy_path,
        "packaged_dir": packaged,
    }


def _evaluate(fixture: dict[str, Any], gate_cfg: GateConfig | None = None) -> Any:
    RUP._evaluate_release(
        fixture["items"],
        recut_dir=fixture["recut_dir"],
        copy_path=fixture["copy_path"],
        packaged_dir=fixture["packaged_dir"],
        cover_suffix=".cover.jpg",
        gate_cfg=gate_cfg or GateConfig(),
    )
    return fixture["items"][0]


def test_evaluate_release_all_pass_is_auto(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path))
    assert item.release == "auto"
    assert item.release_reasons == []


def test_evaluate_release_hard_verdict_is_manual(tmp_path: Path) -> None:
    for index, verdict in enumerate(("❌ 故障", "❌ 孤组")):
        item = _evaluate(_release_fixture(tmp_path / f"v{index}", verdict=verdict))
        assert item.release == "manual"
        assert any("硬淘汰" in reason for reason in item.release_reasons)


def test_evaluate_release_subjective_layer_fails_is_manual(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path, verdict="⚠️ 需人看"))
    assert item.release == "manual"
    assert any("主观层" in reason for reason in item.release_reasons)


def test_evaluate_release_unconfirmed_sku_is_manual(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path, status="needs_confirm"))
    assert item.release == "manual"
    assert any("款号未确认" in reason for reason in item.release_reasons)


def test_evaluate_release_empty_sku_is_manual(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path, sku=""))
    assert item.release == "manual"


def test_evaluate_release_no_match_is_manual(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path, no_match=True))
    assert item.release == "manual"
    assert any("款号未确认" in reason for reason in item.release_reasons)


def test_evaluate_release_missing_cover_is_manual(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path, cover=False))
    assert item.release == "manual"
    assert any("缺封面产物" in reason for reason in item.release_reasons)


def test_evaluate_release_missing_checklist_entry_is_manual(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path, with_checklist=False))
    assert item.release == "manual"
    assert any("质检清单无该组条目" in reason for reason in item.release_reasons)


def test_evaluate_release_missing_group_mapping_is_manual(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path, with_copy=False))
    assert item.release == "manual"
    assert any("找不到对应组号" in reason for reason in item.release_reasons)


def test_evaluate_release_missing_match_result_is_manual(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path, with_match=False))
    assert item.release == "manual"
    assert any("match 无该组结果" in reason for reason in item.release_reasons)


def test_evaluate_release_stop_reason_is_manual(tmp_path: Path) -> None:
    item = _evaluate(_release_fixture(tmp_path, stop_reason="缺标题"))
    assert item.release == "manual"
    assert any("停线" in reason for reason in item.release_reasons)


def test_evaluate_release_gate_config_can_change_outcome(tmp_path: Path) -> None:
    # 改 pass_verdict ⇒ ⚠️ 需人看 也可自动放行
    fixture = _release_fixture(tmp_path / "a", verdict="⚠️ 需人看")
    item = _evaluate(fixture, GateConfig(pass_verdict="⚠️ 需人看"))
    assert item.release == "auto"
    assert item.release_reasons == []

    # 把通过档写进 forbid_verdicts ⇒ 全部判 manual（配置驱动，不硬编码）
    fixture_b = _release_fixture(tmp_path / "b", verdict="✅ 自动放行")
    item_b = _evaluate(fixture_b, GateConfig(forbid_verdicts=("✅ 自动放行",)))
    assert item_b.release == "manual"

    # require_cover=False ⇒ 缺封面也可自动放行
    fixture_c = _release_fixture(tmp_path / "c", cover=False)
    item_c = _evaluate(fixture_c, GateConfig(require_cover=False))
    assert item_c.release == "auto"


# ── _publish_gate_state（上传点发布条件关口）────────────────────────────


def _write_upload_report(
    root: Path,
    session: str,
    items: list[dict[str, Any]] | None,
    name: str = "upload-prepare-001.json",
) -> Path:
    reports = root / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"session": session}
    if items is not None:
        payload["items"] = items
    path = reports / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_publish_gate_all_auto_does_not_stop(tmp_path: Path) -> None:
    _write_upload_report(
        tmp_path,
        "s1",
        [
            {"key": "s1@0.000", "release": "auto"},
            {"key": "s1@5.000", "release": "auto"},
        ],
    )
    should_stop, auto_keys, manual_items = RB._publish_gate_state(tmp_path, "s1")
    assert should_stop is False
    assert auto_keys == ["s1@0.000", "s1@5.000"]
    assert manual_items == []


def test_publish_gate_with_manual_item_stops(tmp_path: Path) -> None:
    _write_upload_report(
        tmp_path,
        "s1",
        [
            {"key": "s1@0.000", "release": "auto"},
            {"key": "s1@5.000", "release": "manual", "release_reasons": ["缺封面"]},
        ],
    )
    should_stop, auto_keys, manual_items = RB._publish_gate_state(tmp_path, "s1")
    assert should_stop is True
    assert auto_keys == ["s1@0.000"]
    assert len(manual_items) == 1
    assert manual_items[0]["key"] == "s1@5.000"


def test_publish_gate_missing_report_stops_conservatively(tmp_path: Path) -> None:
    assert RB._publish_gate_state(tmp_path, "s1") == (True, [], [])


def test_publish_gate_no_items_or_empty_items_stops(tmp_path: Path) -> None:
    _write_upload_report(tmp_path, "s1", None)
    assert RB._publish_gate_state(tmp_path, "s1") == (True, [], [])
    _write_upload_report(tmp_path, "s1", [], name="upload-prepare-002.json")
    assert RB._publish_gate_state(tmp_path, "s1") == (True, [], [])


def test_publish_gate_item_without_release_field_stops(tmp_path: Path) -> None:
    _write_upload_report(tmp_path, "s1", [{"key": "s1@0.000"}])
    should_stop, auto_keys, manual_items = RB._publish_gate_state(tmp_path, "s1")
    assert should_stop is True
    assert auto_keys == []
    assert len(manual_items) == 1


def test_publish_gate_ignores_report_of_other_session(tmp_path: Path) -> None:
    _write_upload_report(tmp_path, "s2", [{"key": "s2@0.000", "release": "auto"}])
    assert RB._publish_gate_state(tmp_path, "s1") == (True, [], [])


# ── resume mode 校验：_check_resume_match_mode ──────────────────────────


def _write_match_result(
    root: Path,
    session: str,
    mode: str | None,
    *,
    include_params: bool = True,
) -> Path:
    path = root / "recut" / session / "match" / "match_result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"groups": []}
    if include_params:
        payload["params"] = {} if mode is None else {"mode": mode}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.mark.parametrize("resume_step", ["trim15concat", "package", "cover", "upload_prepare"])
def test_resume_match_mode_mismatch_returns_error(tmp_path: Path, resume_step: str) -> None:
    _write_match_result(tmp_path, "s1", "llm")
    cfg = _write_config(tmp_path / "config.toml", "manual")
    args = _args(tmp_path, cfg, ["--resume-from", resume_step])
    err = RB._check_resume_match_mode(args, "s1")
    assert err
    assert "不一致" in err


def test_resume_match_mode_equal_returns_empty(tmp_path: Path) -> None:
    _write_match_result(tmp_path, "s1", "manual")
    cfg = _write_config(tmp_path / "config.toml", "manual")
    args = _args(tmp_path, cfg, ["--resume-from", "trim15concat"])
    assert RB._check_resume_match_mode(args, "s1") == ""


def test_resume_match_mode_missing_params_mode_returns_error(tmp_path: Path) -> None:
    _write_match_result(tmp_path, "s1", None)
    cfg = _write_config(tmp_path / "config.toml", "manual")
    args = _args(tmp_path, cfg, ["--resume-from", "trim15concat"])
    err = RB._check_resume_match_mode(args, "s1")
    assert "params.mode" in err


def test_resume_from_match_without_apply_labels_is_allowed(tmp_path: Path) -> None:
    """--resume-from match 未给 --apply-labels ⇒ 可切档重跑（不校验 mode）。"""
    _write_match_result(tmp_path, "s1", "llm")
    cfg = _write_config(tmp_path / "config.toml", "manual")
    args = _args(tmp_path, cfg, ["--resume-from", "match"])
    assert RB._check_resume_match_mode(args, "s1") == ""


def test_resume_from_match_with_apply_labels_checks_mode(tmp_path: Path) -> None:
    _write_match_result(tmp_path, "s1", "llm")
    cfg = _write_config(tmp_path / "config.toml", "manual")
    args = _args(tmp_path, cfg, ["--resume-from", "match", "--apply-labels", '{"group01": "A"}'])
    err = RB._check_resume_match_mode(args, "s1")
    assert err and "不一致" in err


def test_resume_mode_check_skips_non_consuming_steps(tmp_path: Path) -> None:
    _write_match_result(tmp_path, "s1", "llm")
    cfg = _write_config(tmp_path / "config.toml", "manual")
    args = _args(tmp_path, cfg, ["--resume-from", "download"])
    assert RB._check_resume_match_mode(args, "s1") == ""
    no_resume = _args(tmp_path, cfg)
    assert RB._check_resume_match_mode(no_resume, "s1") == ""


def test_resume_mode_check_missing_file_returns_empty(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path / "config.toml", "manual")
    args = _args(tmp_path, cfg, ["--resume-from", "trim15concat"])
    assert RB._check_resume_match_mode(args, "s1") == ""


def test_resume_mode_check_corrupt_file_returns_error(tmp_path: Path) -> None:
    path = tmp_path / "recut" / "s1" / "match" / "match_result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    cfg = _write_config(tmp_path / "config.toml", "manual")
    args = _args(tmp_path, cfg, ["--resume-from", "trim15concat"])
    err = RB._check_resume_match_mode(args, "s1")
    assert "无法读取" in err


# ── dedup 消费（run_package / run_cover 同口径）─────────────────────────


def _write_match_with_dedup(recut_dir: Path, *, with_out_of_library: bool = False) -> None:
    (recut_dir / "match").mkdir(parents=True, exist_ok=True)
    groups: list[dict[str, object]] = [
        {
            "group_id": 1,
            "assignment": {"status": "confirmed", "sku": "A100"},
            "cover_sec": 3.0,
        },
        {
            "group_id": 2,
            "assignment": {"status": "confirmed", "sku": "A200"},
            "cover_sec": None,
        },
        {
            "group_id": 3,
            "assignment": {"status": "manual_pending", "sku": ""},
            "cover_sec": None,
        },
        {
            "group_id": 4,
            "assignment": {"status": "confirmed", "sku": "A300"},
            "cover_sec": 2.0,
        },
    ]
    kept: list[dict[str, int]] = [{"group_id": 1}, {"group_id": 2}]
    if with_out_of_library:
        # 与 match.py 落盘形状一致：库外组款号占位「待确认」（B-5）
        groups.append(
            {
                "group_id": 5,
                "assignment": {"status": "out_of_library", "sku": "待确认"},
                "cover_sec": None,
            }
        )
        kept.append({"group_id": 5})
    payload = {
        "params": {"mode": "llm"},
        "groups": groups,
        "dedup": {"kept": kept, "dropped": [{"group_id": 4}]},
    }
    (recut_dir / "match" / "match_result.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def test_matched_skus_excludes_unconfirmed_and_dropped(tmp_path: Path) -> None:
    recut = tmp_path / "recut" / "s1"
    _write_match_with_dedup(recut)
    assert RPK._matched_skus(recut) == {1: "A100", 2: "A200"}
    assert RCV._matched_skus(recut) == {1: "A100", 2: "A200"}


def test_matched_skus_releases_out_of_library_as_pending(tmp_path: Path) -> None:
    """B-5：库外组照常出片 —— 款号记「待确认」占位；manual_pending 仍跳过（不猜）。

    ⚠️ 只断言 ``run_package._matched_skus``（B-5 改的是 package 侧）；
    ``run_cover._matched_skus`` 仍只认 confirmed —— 同口径分歧已交 02 定夺。
    """
    recut = tmp_path / "recut" / "s1"
    _write_match_with_dedup(recut, with_out_of_library=True)
    skus = RPK._matched_skus(recut)
    assert skus == {1: "A100", 2: "A200", 5: "待确认"}
    assert 3 not in skus


def test_matched_cover_secs_only_non_null_and_not_dropped(tmp_path: Path) -> None:
    recut = tmp_path / "recut" / "s1"
    _write_match_with_dedup(recut)
    assert RCV._matched_cover_secs(recut) == {1: 3.0}


def test_load_items_from_recut_skips_dropped_and_requires_trimmed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recut = tmp_path / "recut" / "s1"
    _write_match_with_dedup(recut)
    (recut / "scoring").mkdir(parents=True, exist_ok=True)
    (recut / "scoring" / "quality_score.json").write_text(
        json.dumps(
            {
                "scores": [
                    {"group_id": 1, "group_range": [0.0, 10.0]},
                    {"group_id": 2, "group_range": [20.0, 30.0]},
                    {"group_id": 4, "group_range": [40.0, 50.0]},
                ]
            }
        ),
        encoding="utf-8",
    )
    trimmed = recut / "trimmed"
    trimmed.mkdir(parents=True, exist_ok=True)
    for gid in (1, 2, 4):
        (trimmed / f"group{gid:02d}_精剪.mp4").write_bytes(b"fake")
    copy_path = tmp_path / "copy.json"
    copy_path.write_text(
        json.dumps(
            [
                {"style_index": 1, "start": 0.0},
                {"style_index": 2, "start": 20.0},
                {"style_index": 4, "start": 40.0},
            ]
        ),
        encoding="utf-8",
    )
    items = RPK._load_items_from_recut(recut, "s1", copy_path)
    assert items is not None
    assert [item["style_index"] for item in items] == [1, 2]
    assert items[0]["ledger_key"] == "s1@0.000"
    assert items[0]["style_code"] == "A100"
    capsys.readouterr()


# ── run_cover targets = 有 _packaged 成片的条目（不接 --max-items）────────


def _cover_target_fixture(root: Path, *, session: str = "s1") -> Path:
    segs = root / "sessions" / session / "segments"
    segs.mkdir(parents=True, exist_ok=True)
    (segs / "copy.json").write_text(
        json.dumps(
            [
                {
                    "style_index": 1,
                    "start": 0.0,
                    "end": 10.0,
                    "title": "测试款",
                    "hashtags": ["香云纱"],
                    "fabric_term": "香云纱",
                },
                {
                    "style_index": 2,
                    "start": 20.0,
                    "end": 30.0,
                    "title": "测试款二",
                    "hashtags": ["香云纱"],
                    "fabric_term": "香云纱",
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    recut = root / "recut" / session
    trimmed = recut / "trimmed"
    trimmed.mkdir(parents=True, exist_ok=True)
    for gid in (1, 2):
        (trimmed / f"group{gid:02d}_精剪.mp4").write_bytes(b"fake")
    packaged = root / "sessions" / session / "clips" / "_packaged"
    packaged.mkdir(parents=True, exist_ok=True)
    return packaged


def test_cover_targets_only_packaged_entries(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    packaged = _cover_target_fixture(tmp_path)
    (packaged / "s1@0.000.mp4").write_bytes(b"fake")  # 只有 group1 已出片

    code = RCV.main(
        [
            "--root",
            str(tmp_path),
            "--session",
            "s1",
            "--recut-session",
            "s1",
            "--dry-run",
            "--cover-lines",
            "东方香云纱|手工提花",
        ]
    )
    out = capsys.readouterr().out
    assert code == RCV.EXIT_OK
    assert "═══ s1@0.000 ═══" in out
    assert "═══ s1@20.000 ═══" not in out
    assert "跳过 s1@20.000" in out


def test_cover_no_packaged_entry_returns_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _cover_target_fixture(tmp_path)  # 有 copy.json 但没有任何 _packaged 成片
    code = RCV.main(
        [
            "--root",
            str(tmp_path),
            "--session",
            "s1",
            "--recut-session",
            "s1",
            "--dry-run",
            "--cover-lines",
            "东方香云纱|手工提花",
        ]
    )
    captured = capsys.readouterr()
    assert code == RCV.EXIT_USAGE
    assert "没有可处理的款" in captured.out + captured.err
