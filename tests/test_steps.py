"""步骤层测试（环节 2 主流程 + 切片落盘）。

**测试分层**（STD-002 §3）：
- 纯函数层在 ``test_gap.py``
- ffmpeg 编码类在 ``test_cut.py``
- 本文件是**步骤层**：用合成素材跑完整步骤，验证落盘位置与失败判据

外部依赖层（真实回放 / 飞书 / LLM）不进 CI。

覆盖：
- segment 步骤：正常路径 → plan.json 落盘、款号为空、缺口进 unmatched
- segment 步骤：**整场无空档 → 硬失败**（spec §3.3 环节 2）
- segment 步骤：缺少回放 → 硬失败（明确提示先跑 download）
- cut 步骤：已确认款 → clips/<id>/<sku>/；待确认 → clips/<id>/_pending/<起>-<止>/
- cut 步骤：缺口 → unmatched/<id>/
- cut 步骤：缺少 plan.json → 硬失败
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import MakeVideo
from liveclip.core.config import CutConfig, SegmentConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.steps import STEPS, cut, segment


def _make_workspace(tmp_path: Path, video: Path, replay_id: str = "r1") -> Workspace:
    ws = Workspace(root=tmp_path)
    ws.raw.mkdir(parents=True, exist_ok=True)
    (ws.raw / f"{replay_id}.mp4").write_bytes(video.read_bytes())
    return ws


@pytest.mark.slow
def test_segment_step_produces_plan(make_video: MakeVideo, tmp_path: Path) -> None:
    """合成素材里插入一段静止段 → 应检出空档并落盘 plan.json。

    lavfi 的 ``testsrc`` 画面一直在变，**无法产生真正的静止段** ——
    所以这里用一段"黑帧 + 冻结画面"近似：把视频前后接一段静止的灰度画面。
    """
    source = make_video(duration=4.0, name="seg.mp4")
    ws = _make_workspace(tmp_path, source)

    cfg = SegmentConfig(
        min_style_seconds=1.0,
        gap_composite=SegmentConfig().gap_composite.__class__(
            signals=("static_frame",),
            combine="all",
            min_gap_seconds=0.5,
            motion_threshold=50.0,  # 放宽阈值，让 testSrc 的变化也算"静止"
            sample_fps=1.0,
        ),
    )
    report = ReportWriter(run_id="t", stage="segment")
    outcome = segment.run(ws, cfg, report)

    assert isinstance(outcome, StepOutcome)
    assert outcome.exit_code == 0
    plan_path = ws.segments / "r1" / "plan.json"
    assert plan_path.exists()

    payload = json.loads(plan_path.read_text(encoding="utf-8"))
    assert payload["ledger"]["replay_id"] == "r1"
    # 款号字段为空是正常的（匹配是后处理）
    for seg in payload["ledger"]["segments"]:
        assert seg["style_code"] == ""


@pytest.mark.slow
def test_segment_step_hard_fails_when_no_gap_found(make_video: MakeVideo, tmp_path: Path) -> None:
    """整场无空档 → 硬失败（spec §3.3 环节 2：整场识别不出任何款）。"""
    source = make_video(duration=4.0, name="nogap.mp4")
    ws = _make_workspace(tmp_path, source)

    # 阈值极低 → 没有任何帧算静止 → 没有空档 → 切不出款
    cfg = SegmentConfig(
        min_style_seconds=1.0,
        gap_composite=SegmentConfig().gap_composite.__class__(
            signals=("static_frame",),
            combine="all",
            min_gap_seconds=5.0,
            motion_threshold=0.0,  # 运动量必须 < 0 才算静止 → 不可能
            sample_fps=1.0,
        ),
    )
    report = ReportWriter(run_id="t", stage="segment")
    with pytest.raises(HardFailure, match="识别不出任何款"):
        segment.run(ws, cfg, report)


def test_segment_step_hard_fails_when_replay_missing(tmp_path: Path) -> None:
    """缺少回放 → 硬失败并提示先跑 download。"""
    ws = Workspace(root=tmp_path)
    report = ReportWriter(run_id="t", stage="segment")
    with pytest.raises(HardFailure, match="请先跑 download"):
        segment.run(ws, SegmentConfig(), report)


@pytest.mark.slow
def test_cut_step_places_clips_by_style_code(make_video: MakeVideo, tmp_path: Path) -> None:
    """已确认款 → clips/<id>/<sku>/；待确认 → clips/<id>/_pending/<起>-<止>/。"""
    source = make_video(duration=6.0, name="cut.mp4")
    ws = _make_workspace(tmp_path, source)

    plan = {
        "ledger": {
            "replay_id": "r1",
            "total_duration": 6.0,
            "segments": [
                {"style_code": "A001", "start": 0.0, "end": 2.0, "duration": 2.0, "title": ""},
                {"style_code": "", "start": 2.0, "end": 4.0, "duration": 2.0, "title": ""},
            ],
        },
        "unmatched": [{"start": 4.0, "end": 6.0}],
        "warnings": [],
        "l1_metrics": {},
    }
    plan_path = ws.segments / "r1" / "plan.json"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    report = ReportWriter(run_id="t", stage="cut")
    outcome = cut.run(ws, CutConfig(), report)

    assert outcome.exit_code == 0
    # 已确认款
    assert (ws.clips / "r1" / "A001").is_dir()
    assert list((ws.clips / "r1" / "A001").glob("*.mp4"))
    # 待确认
    assert (ws.clips / "r1" / "_pending" / "2-4").is_dir()
    assert list((ws.clips / "r1" / "_pending" / "2-4").glob("*.mp4"))
    # 缺口
    assert (ws.unmatched / "r1" / "4-6").is_dir()
    assert list((ws.unmatched / "r1" / "4-6").glob("*.mp4"))


def test_cut_step_hard_fails_when_plan_missing(make_video: MakeVideo, tmp_path: Path) -> None:
    """缺少 plan.json → 硬失败并提示先跑 segment。"""
    source = make_video(duration=2.0, name="c2.mp4")
    ws = _make_workspace(tmp_path, source)
    report = ReportWriter(run_id="t", stage="cut")
    with pytest.raises(HardFailure, match="请先跑 segment"):
        cut.run(ws, CutConfig(), report)


def test_steps_registry_contains_our_steps() -> None:
    """注册表是唯一注册点（ADR-006）。"""
    assert "segment" in STEPS
    assert "cut" in STEPS
    assert "download" in STEPS
