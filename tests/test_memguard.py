"""内存分级（tier）+ 预检护栏单测（``core/memguard.py``，RES-046 §2.7）。

覆盖：
- ``classify_tier`` 边界：7.99→low / 8.0→mid / 16.0→mid / 16.01→high
- ``classify_tier(0)`` / 负数 ⇒ ``ValueError``
- ``resolve_tier`` 优先级：CLI > env > 自动探测；非法值 ⇒ ``ValueError``
- ``tier_settings``：low=(2, 90.0, ultrafast)；mid/high 的 chunk/preset=(180.0, veryfast)；非法 ⇒ ``ValueError``
- ``check_asr_memory``：3.0GB ⇒ ``MemoryGuardError``（消息含 "3.0 GB"）；4.0GB ⇒ 通过（边界含）
- ``detect_total_memory_gb()`` ⇒ > 0 浮点
- ``run_batch._apply_mem_tier`` 只给 ``run_step`` 命令追加 ``--mem-tier``
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from liveclip.core.memguard import (
    ASR_MIN_GB,
    ENV_TIER,
    MemoryGuardError,
    check_asr_memory,
    classify_tier,
    detect_total_memory_gb,
    resolve_tier,
    tier_settings,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_run_batch() -> Any:
    path = REPO_ROOT / "scripts" / "run_batch.py"
    spec = importlib.util.spec_from_file_location("liveclip_test_run_batch_mem", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ── classify_tier ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("total_gb", "expected"),
    [
        (7.99, "low"),
        (8.0, "mid"),
        (16.0, "mid"),
        (16.01, "high"),
    ],
)
def test_classify_tier_boundaries(total_gb: float, expected: str) -> None:
    assert classify_tier(total_gb) == expected


@pytest.mark.parametrize("bad", [0, 0.0, -1.0, -8.0])
def test_classify_tier_non_positive_raises(bad: float) -> None:
    with pytest.raises(ValueError):
        classify_tier(bad)


# ── resolve_tier（CLI > env > 自动探测）──────────────────────────────────


def test_resolve_tier_cli_beats_env_and_auto() -> None:
    assert resolve_tier(cli_tier="high", env={ENV_TIER: "low"}, total_gb=4.0) == "high"
    assert resolve_tier(cli_tier="low", env={ENV_TIER: "high"}, total_gb=64.0) == "low"


def test_resolve_tier_env_beats_auto() -> None:
    assert resolve_tier(env={ENV_TIER: "high"}, total_gb=4.0) == "high"
    assert resolve_tier(env={ENV_TIER: "low"}, total_gb=64.0) == "low"


def test_resolve_tier_falls_back_to_auto_detection() -> None:
    assert resolve_tier(env={}, total_gb=4.0) == "low"
    assert resolve_tier(env={}, total_gb=12.0) == "mid"
    assert resolve_tier(env={}, total_gb=32.0) == "high"


def test_resolve_tier_invalid_values_raise() -> None:
    with pytest.raises(ValueError):
        resolve_tier(cli_tier="xxx", env={}, total_gb=4.0)
    with pytest.raises(ValueError):
        resolve_tier(env={ENV_TIER: "xxx"}, total_gb=4.0)


# ── tier_settings ────────────────────────────────────────────────────────


def test_tier_settings_low() -> None:
    settings = tier_settings("low")
    assert (
        settings.download_concurrency,
        settings.asr_chunk_seconds,
        settings.ffmpeg_preset,
    ) == (2, 90.0, "ultrafast")


def test_tier_settings_mid_and_high_share_chunk_and_preset() -> None:
    mid = tier_settings("mid")
    high = tier_settings("high")
    assert (mid.asr_chunk_seconds, mid.ffmpeg_preset) == (180.0, "veryfast")
    assert (high.asr_chunk_seconds, high.ffmpeg_preset) == (180.0, "veryfast")


def test_tier_settings_invalid_raises() -> None:
    with pytest.raises(ValueError):
        tier_settings("xxx")


# ── check_asr_memory ────────────────────────────────────────────────────


def test_check_asr_memory_3gb_raises_with_message() -> None:
    with pytest.raises(MemoryGuardError) as exc_info:
        check_asr_memory(total_gb=3.0)
    assert "3.0 GB" in str(exc_info.value)


def test_check_asr_memory_4gb_boundary_passes() -> None:
    assert ASR_MIN_GB == 4.0
    tier, total_gb = check_asr_memory(total_gb=4.0)
    assert tier == "low"
    assert total_gb == 4.0


# ── detect_total_memory_gb ──────────────────────────────────────────────


def test_detect_total_memory_gb_returns_positive_float() -> None:
    value = detect_total_memory_gb()
    assert isinstance(value, float)
    assert value > 0


# ── _apply_mem_tier（run_batch）────────────────────────────────────────


def test_apply_mem_tier_only_appends_to_run_step_commands() -> None:
    run_batch = _load_run_batch()
    steps: list[tuple[str, list[str], str, list[Path]]] = [
        ("asr", ["scripts/run_step.py", "asr", "--session", "s1"], "", []),
        ("preselect", ["scripts/run_preselect.py", "--session", "s1"], "", []),
        ("package", ["scripts/run_package.py", "--session", "s1"], "", []),
        ("cover", ["scripts/run_cover.py", "--session", "s1"], "", []),
    ]
    out = run_batch._apply_mem_tier(steps, "low")
    assert out[0][1][-2:] == ["--mem-tier", "low"]
    for index in (1, 2, 3):
        assert out[index][1] == steps[index][1]
    # 不传 tier ⇒ 原样返回
    assert run_batch._apply_mem_tier(steps, None) == steps
