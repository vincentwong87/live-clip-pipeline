"""dense 精剪地板判定单测（``src/liveclip/steps/trim15concat.py``）。

``cfg.dense_min_out_seconds``（默认 10.0，2026-12-21 由写死 15s 改为可配）——
卖点锚定子句拼接总时长低于它 ⇒ 跳过不产出（``skipped`` 计数 + warning + 无成片）；
≥ 它 ⇒ 产出（row ``status="ok"`` + ``succeeded`` 计数）。
本文件只补「地板判定」这一层；锚定/预估纯计算见 ``tests/test_dense_anchor.py``。
ffmpeg 切段用 monkeypatch 打桩（不碰真实媒体）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from liveclip.core.config import Trim15ConcatConfig
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.steps import trim15concat


def _make_workspace(root: Path, duration: float) -> Workspace:
    """最小 dense 步骤工作区：一条 dense 话题单元 + 一句覆盖全时段的口播。"""
    ws = Workspace(root=root, session_id="s1")
    ws.segments.mkdir(parents=True, exist_ok=True)
    ws.raw.mkdir(parents=True, exist_ok=True)
    (ws.raw / "s1.mp4").write_bytes(b"fake-source")
    (ws.segments / "plan.json").write_text(
        json.dumps({"ledger": {"segments": [{"start": 0.0}]}}), encoding="utf-8"
    )
    analysis = {
        "segments": [
            {
                "segment_id": 1,
                "dense_ranges": [
                    {
                        "start": 0.0,
                        "end": duration,
                        "selling_points": ["真丝", "面料", "做工"],
                    }
                ],
            }
        ]
    }
    (ws.segments / "analysis_llm.json").write_text(
        json.dumps(analysis, ensure_ascii=False), encoding="utf-8"
    )
    transcript = {"sentences": [{"start": 0.0, "end": duration, "text": "真丝面料做工都很好。"}]}
    (ws.segments / "transcript.json").write_text(
        json.dumps(transcript, ensure_ascii=False), encoding="utf-8"
    )
    return ws


def _patch_cut(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[int, tuple[tuple[float, float], ...]]]
) -> None:
    def fake_cut_and_concat(
        *,
        material: Path,
        dest: Path,
        parts: tuple[tuple[float, float], ...],
        cfg: Trim15ConcatConfig,
        out_dir: Path,
        style_index: int,
    ) -> dict[str, Any]:
        calls.append((style_index, parts))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"fake-trimmed")
        return {
            "group": style_index,
            "status": "ok",
            "material": str(material),
            "output": str(dest),
            "parts": [list(p) for p in parts],
            "part_count": len(parts),
            "duration": round(sum(e - s for s, e in parts), 3),
            "bytes": dest.stat().st_size,
        }

    monkeypatch.setattr(trim15concat, "_cut_and_concat", fake_cut_and_concat)


def _report_payload(ws: Workspace) -> dict[str, Any]:
    path = ws.recut / "trimmed" / "trim_report.json"
    payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return payload


def test_trim15concat_dense_floor_skips_below_10s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_workspace(tmp_path, 9.9)
    calls: list[tuple[int, tuple[tuple[float, float], ...]]] = []
    _patch_cut(monkeypatch, calls)
    report = ReportWriter(run_id="t", stage="trim15concat")

    outcome = trim15concat.run(ws, Trim15ConcatConfig(style="dense"), report)

    assert outcome.status == "ok"
    assert outcome.exit_code == 0
    assert outcome.message == "精剪完成：成功 0 / 失败 0 / 跳过 1（共 1 组，孤组 0）"
    payload = _report_payload(ws)
    assert payload["succeeded"] == 0
    assert payload["failed"] == 0
    assert payload["skipped"] == 1
    assert payload["rows"] == []
    assert calls == []
    assert not (ws.recut / "trimmed" / "group01_精剪.mp4").exists()
    group01_messages = [e.message for e in report.build().entries if e.target == "group01"]
    assert any("拼接总时长 < 10s" in msg for msg in group01_messages)


def test_trim15concat_dense_floor_allows_exact_10s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_workspace(tmp_path, 10.0)
    calls: list[tuple[int, tuple[tuple[float, float], ...]]] = []
    _patch_cut(monkeypatch, calls)
    report = ReportWriter(run_id="t", stage="trim15concat")

    outcome = trim15concat.run(ws, Trim15ConcatConfig(style="dense"), report)

    assert outcome.status == "ok"
    assert outcome.exit_code == 0
    assert outcome.message == "精剪完成：成功 1 / 失败 0 / 跳过 0（共 1 组，孤组 0）"
    payload = _report_payload(ws)
    assert payload["succeeded"] == 1
    assert payload["failed"] == 0
    assert payload["skipped"] == 0
    rows = payload["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert row["group"] == 1
    assert row["status"] == "ok"
    assert row["style"] == "dense"
    assert row["picked_seconds"] == 10.0
    assert row["parts"] == [[0.0, 10.0]]
    assert calls == [(1, ((0.0, 10.0),))]
    assert (ws.recut / "trimmed" / "group01_精剪.mp4").exists()


def test_trim15concat_dense_floor_reads_configured_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """地板读 ``cfg.dense_min_out_seconds``（不是写死 10s）：调高会拦、调低会放。"""
    calls_skip: list[tuple[int, tuple[tuple[float, float], ...]]] = []
    ws_skip = _make_workspace(tmp_path / "skip", 12.0)
    _patch_cut(monkeypatch, calls_skip)
    skipped = trim15concat.run(
        ws_skip,
        Trim15ConcatConfig(style="dense", dense_min_out_seconds=15.0),
        ReportWriter(run_id="t", stage="trim15concat"),
    )
    assert skipped.message == "精剪完成：成功 0 / 失败 0 / 跳过 1（共 1 组，孤组 0）"
    assert calls_skip == []

    calls_ok: list[tuple[int, tuple[tuple[float, float], ...]]] = []
    ws_ok = _make_workspace(tmp_path / "ok", 6.0)
    _patch_cut(monkeypatch, calls_ok)
    succeeded = trim15concat.run(
        ws_ok,
        Trim15ConcatConfig(style="dense", dense_min_out_seconds=5.0),
        ReportWriter(run_id="t", stage="trim15concat"),
    )
    assert succeeded.message == "精剪完成：成功 1 / 失败 0 / 跳过 0（共 1 组，孤组 0）"
    assert len(calls_ok) == 1


def test_trim15concat_config_default_dense_min_out_seconds_is_10() -> None:
    assert Trim15ConcatConfig().dense_min_out_seconds == 10.0
