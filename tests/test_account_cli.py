"""CLI 账号语义测试（ADR-048）：`run_publish.py` / `run_upload_prepare.py`。

- 零夹具：配置先于业务 —— 账号 key 不存在 / 无 default_account / 平台未实现
  ⇒ 返回 ``EXIT_USAGE``(2) + stderr 中文错误（不回退到别的账号）。
- 最小夹具：`--dry-run` 不碰浏览器/不烧帧 ——
  - `run_publish` 首行回显 `账号 = <key>` / `位置 = <accounts.<key>.location>`，
    `--location ""` 覆盖为 `(不填)`，换账号位置跟着换；
  - `run_upload_prepare` 报告里 `scheduled_at` 按 `accounts.<key>.schedule_slots`
    与 `max_per_day` 排，换账号排期不同。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from liveclip.core.errors import EXIT_OK, EXIT_USAGE

REPO_ROOT = Path(__file__).resolve().parents[1]
SESSION = "s1"


def _load_script(name: str) -> Any:
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"liveclip_test_script_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


RUN_PUBLISH = _load_script("run_publish")
RUN_UPLOAD_PREPARE = _load_script("run_upload_prepare")

_BASE_CONFIG = (
    'default_account = "a"\n\n[accounts.a]\nplatform = "tiktok"\n\n[steps.upload]\n\n[steps.gate]\n'
)


def _write_cfg(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _run_prepare(root: Path, cfg: Path, *extra: str) -> int:
    return int(
        RUN_UPLOAD_PREPARE.main(
            ["--root", str(root), "--session", SESSION, "--config", str(cfg), *extra]
        )
    )


def _run_publish(root: Path, cfg: Path, *extra: str) -> int:
    return int(
        RUN_PUBLISH.main(["--root", str(root), "--session", SESSION, "--config", str(cfg), *extra])
    )


def _run_cli(script: str, root: Path, cfg: Path, *extra: str) -> int:
    runner = _run_prepare if script == "prepare" else _run_publish
    return runner(root, cfg, *extra)


# ── 零夹具：配置先于业务（EXIT_USAGE + stderr 中文）─────────────────────


@pytest.mark.parametrize("script", ["prepare", "publish"])
def test_unknown_account_key_is_usage_error_without_fallback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], script: str
) -> None:
    cfg = _write_cfg(tmp_path, _BASE_CONFIG)
    empty_root = tmp_path / "empty_root"
    empty_root.mkdir()
    code = _run_cli(script, empty_root, cfg, "--account", "nosuch")
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert "未配置账号 nosuch" in captured.err


@pytest.mark.parametrize("script", ["prepare", "publish"])
def test_missing_default_account_is_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], script: str
) -> None:
    cfg = _write_cfg(
        tmp_path,
        '[accounts.a]\nplatform = "tiktok"\n\n[steps.upload]\n\n[steps.gate]\n',
    )
    empty_root = tmp_path / "empty_root"
    empty_root.mkdir()
    code = _run_cli(script, empty_root, cfg)
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert "未配置 default_account" in captured.err


@pytest.mark.parametrize("script", ["prepare", "publish"])
def test_unsupported_platform_is_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], script: str
) -> None:
    cfg = _write_cfg(
        tmp_path,
        'default_account = "a"\n'
        "[accounts.a]\n"
        'platform = "tiktok"\n'
        "[accounts.bad]\n"
        'platform = "douyin"\n'
        "\n[steps.upload]\n\n[steps.gate]\n",
    )
    empty_root = tmp_path / "empty_root"
    empty_root.mkdir()
    code = _run_cli(script, empty_root, cfg, "--account", "bad")
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert "平台 douyin 未实现" in captured.err


# ── 最小夹具：dry-run（零浏览器 / 零烧帧）────────────────────────────────

_TWO_ACCOUNT_CONFIG = (
    'default_account = "a"\n'
    "\n"
    "[accounts.a]\n"
    'platform = "tiktok"\n'
    'location = "滨海湾"\n'
    'location_expect = "滨海湾金沙"\n'
    'schedule_slots = ["12:00", "20:00"]\n'
    "max_per_day = 1\n"
    "\n"
    "[accounts.b]\n"
    'platform = "tiktok"\n'
    'location = "乌节路"\n'
    'location_expect = "乌节路"\n'
    'schedule_slots = ["09:30", "18:30"]\n'
    "max_per_day = 2\n"
    "\n"
    "[steps.upload]\n"
    "\n"
    "[steps.gate]\n"
)


def _make_packaged_root(root: Path, keys: list[str]) -> Path:
    """最小 `_packaged`：meta json + 同名 mp4 + 封面图 + `_raw/` + edited.json 映射。"""
    packaged = root / "sessions" / SESSION / "clips" / "_packaged"
    packaged.mkdir(parents=True)
    raw_dir = packaged / "_raw"
    raw_dir.mkdir()
    edited: dict[str, dict[str, str]] = {}
    for index, key in enumerate(keys):
        meta = {
            "style_code": f"款{index + 1:02d}",
            "replay_id": SESSION,
            "title": f"标题{index + 1}",
            "description": "描述",
            "hashtags": ["香云纱"],
            "specific_tag": "",
            "duration_seconds": 15.0,
            "template_version": "",
            "product_id": "",
        }
        (packaged / f"{key}.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
        (packaged / f"{key}.mp4").write_bytes(f"video-bytes-{index}".encode())
        (packaged / f"{key}.cover.jpg").write_bytes(b"jpg-bytes")
        raw = raw_dir / f"{index + 1:02d}_raw.mp4"
        raw.write_bytes(f"raw-bytes-{index}".encode())
        edited[key] = {"raw_clip_path": str(raw)}
    ledger_dir = root / "ledger"
    ledger_dir.mkdir(parents=True, exist_ok=True)
    (ledger_dir / "edited.json").write_text(
        json.dumps(edited, ensure_ascii=False), encoding="utf-8"
    )
    return packaged


def _latest_prepare_report(root: Path) -> dict[str, Any]:
    reports = sorted((root / "reports").glob("upload-prepare-*.json"))
    assert reports, "upload_prepare 未产出报告"
    payload: dict[str, Any] = json.loads(reports[-1].read_text(encoding="utf-8"))
    return payload


def test_publish_dry_run_echoes_account_and_location(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _write_cfg(tmp_path, _TWO_ACCOUNT_CONFIG)
    root = tmp_path / "data"
    _make_packaged_root(root, [f"{SESSION}@0.000"])

    code = _run_publish(root, cfg, "--dry-run", "--account", "a")
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "账号 = a" in out
    assert "位置 = 滨海湾" in out

    code = _run_publish(root, cfg, "--dry-run", "--account", "b")
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "账号 = b" in out
    assert "位置 = 乌节路" in out


def test_publish_dry_run_empty_location_override(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _write_cfg(tmp_path, _TWO_ACCOUNT_CONFIG)
    root = tmp_path / "data"
    _make_packaged_root(root, [f"{SESSION}@0.000"])

    code = _run_publish(root, cfg, "--dry-run", "--account", "a", "--location", "")
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "位置 = (不填)" in out


def test_upload_prepare_dry_run_schedule_follows_account_slots(
    tmp_path: Path,
) -> None:
    cfg = _write_cfg(tmp_path, _TWO_ACCOUNT_CONFIG)
    keys = [f"{SESSION}@0.000", f"{SESSION}@10.000"]

    root_a = tmp_path / "data_a"
    _make_packaged_root(root_a, keys)
    code_a = _run_prepare(
        root_a, cfg, "--dry-run", "--account", "a", "--now", "2026-12-19T09:00:00+08:00"
    )
    assert code_a == EXIT_OK
    payload_a = _latest_prepare_report(root_a)
    assert payload_a["account"] == "a"
    scheduled_a = [item["scheduled_at"] for item in payload_a["items"]]
    assert scheduled_a == [
        "2026-12-19T12:00:00+08:00",
        "2026-12-20T20:00:00+08:00",
    ]

    root_b = tmp_path / "data_b"
    _make_packaged_root(root_b, keys)
    code_b = _run_prepare(
        root_b, cfg, "--dry-run", "--account", "b", "--now", "2026-12-19T09:00:00+08:00"
    )
    assert code_b == EXIT_OK
    payload_b = _latest_prepare_report(root_b)
    assert payload_b["account"] == "b"
    scheduled_b = [item["scheduled_at"] for item in payload_b["items"]]
    assert scheduled_b == [
        "2026-12-19T09:30:00+08:00",
        "2026-12-19T18:30:00+08:00",
    ]

    assert scheduled_a != scheduled_b
