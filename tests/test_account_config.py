"""账号配置收敛测试（``src/liveclip/core/config.py``，ADR-048）。

全部用 ``tmp_path`` 写极小 config，不依赖仓库 ``config.toml``（仅 6.4 做仓库
真实配置只读 smoke）。覆盖：
- AccountConfig 默认 / 完整 / 缺段硬报错 / 平台分发点 / 未知字段与类型错
- load_default_account（缺省 / 空 / 非字符串）
- load_step_config 账号级注入（hashtag_base / glossary_path、显式覆盖、非账号步骤）
- 迁移清理（HashtagConfig 删除、UploadConfig 字段、仓库 config 残留检查）
"""

from __future__ import annotations

import tomllib
from dataclasses import fields
from pathlib import Path

import pytest

from liveclip.core import config as config_module
from liveclip.core.config import (
    AccountConfig,
    AsrConfig,
    ConfigError,
    CopyConfig,
    GateConfig,
    ScoreConfig,
    SubCopyConfig,
    Trim15ConcatConfig,
    UploadConfig,
    load_account_config,
    load_default_account,
    load_step_config,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_cfg(tmp_path: Path, text: str, name: str = "config.toml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# ── 6.1 AccountConfig 与 load_account_config ────────────────────────────


def test_account_config_minimal_section_uses_defaults(tmp_path: Path) -> None:
    cfg_path = _write_cfg(tmp_path, "[accounts.a]\n")
    cfg = load_account_config(cfg_path, "a")
    assert isinstance(cfg, AccountConfig)
    assert cfg.platform == "tiktok"
    assert cfg.hashtag_base == ()
    assert cfg.location == ""
    assert cfg.location_expect == ""
    assert cfg.schedule_slots == ("12:00", "20:00")
    assert cfg.max_per_day == 1
    assert not hasattr(cfg, "style")
    assert cfg.glossary == "docs/standards/005-fabric-glossary.md"
    assert cfg.language == "zh"


def test_account_config_full_section_reads_all_fields(tmp_path: Path) -> None:
    cfg_path = _write_cfg(
        tmp_path,
        "[accounts.a]\n"
        'platform = "tiktok"\n'
        'hashtag_base = ["a", "b"]\n'
        'location = "滨海湾"\n'
        'location_expect = "滨海湾金沙"\n'
        'schedule_slots = ["09:30", "18:30"]\n'
        "max_per_day = 2\n"
        'glossary = "x.md"\n'
        'language = "en"\n',
    )
    cfg = load_account_config(cfg_path, "a")
    assert cfg.platform == "tiktok"
    assert cfg.hashtag_base == ("a", "b")
    assert cfg.location == "滨海湾"
    assert cfg.location_expect == "滨海湾金沙"
    assert cfg.schedule_slots == ("09:30", "18:30")
    assert cfg.max_per_day == 2
    assert not hasattr(cfg, "style")
    assert cfg.glossary == "x.md"
    assert cfg.language == "en"


def test_style_is_step_level_on_trim15concat_not_account(tmp_path: Path) -> None:
    """ADR-048 修订（包 E）：style 是本次需求级 → 归 Trim15ConcatConfig，不在 AccountConfig。"""
    assert "style" not in {f.name for f in fields(AccountConfig)}

    cfg_path = _write_cfg(tmp_path, '[accounts.a]\nstyle = "original"\n')
    with pytest.raises(ConfigError, match="含未知字段"):
        load_account_config(cfg_path, "a")

    base = _write_cfg(
        tmp_path,
        'default_account = "a"\n[accounts.a]\n[steps.grouping]\n[steps.trim15concat]\n',
        name="base.toml",
    )
    assert load_step_config(base, "trim15concat", Trim15ConcatConfig).style == "original"

    dense = _write_cfg(
        tmp_path,
        'default_account = "a"\n[accounts.a]\n[steps.grouping]\n'
        '[steps.trim15concat]\nstyle = "dense"\n',
        name="dense.toml",
    )
    assert load_step_config(dense, "trim15concat", Trim15ConcatConfig).style == "dense"


def test_account_config_missing_section_raises(tmp_path: Path) -> None:
    """缺段硬报错：不静默回退。"""
    cfg_path = _write_cfg(tmp_path, '[accounts.other]\nplatform = "tiktok"\n')
    with pytest.raises(ConfigError, match="未配置账号 a"):
        load_account_config(cfg_path, "a")

    cfg_path_no_accounts = _write_cfg(tmp_path, 'default_account = "a"\n', name="c2.toml")
    with pytest.raises(ConfigError, match="未配置账号 a"):
        load_account_config(cfg_path_no_accounts, "a")


def test_account_section_not_a_table_raises(tmp_path: Path) -> None:
    cfg_path = _write_cfg(tmp_path, "[accounts]\na = 1\n")
    with pytest.raises(ConfigError):
        load_account_config(cfg_path, "a")


def test_account_platform_dispatch_unsupported_raises(tmp_path: Path) -> None:
    cfg_path = _write_cfg(tmp_path, '[accounts.a]\nplatform = "douyin"\n')
    with pytest.raises(ConfigError) as exc_info:
        load_account_config(cfg_path, "a")
    message = str(exc_info.value)
    assert "平台 douyin 未实现" in message
    assert "tiktok" in message


def test_account_unknown_field_and_type_error_raise(tmp_path: Path) -> None:
    cfg_path = _write_cfg(tmp_path, "[accounts.a]\nbogus = 1\n")
    with pytest.raises(ConfigError, match="含未知字段"):
        load_account_config(cfg_path, "a")

    cfg_bool = _write_cfg(tmp_path, "[accounts.a]\nmax_per_day = true\n", name="bool.toml")
    with pytest.raises(ConfigError):
        load_account_config(cfg_bool, "a")


# ── 6.2 load_default_account ─────────────────────────────────────────────


def test_load_default_account_ok(tmp_path: Path) -> None:
    cfg_path = _write_cfg(tmp_path, 'default_account = "a"\n[accounts.a]\n')
    assert load_default_account(cfg_path) == "a"


@pytest.mark.parametrize(
    "text",
    ["[accounts.a]\n", 'default_account = ""\n', 'default_account = "   "\n'],
    ids=["missing", "empty", "whitespace"],
)
def test_load_default_account_missing_or_blank_raises(tmp_path: Path, text: str) -> None:
    cfg_path = _write_cfg(tmp_path, text)
    with pytest.raises(ConfigError, match="未配置 default_account"):
        load_default_account(cfg_path)


def test_load_default_account_non_string_raises(tmp_path: Path) -> None:
    cfg_path = _write_cfg(tmp_path, "default_account = 1\n")
    with pytest.raises(ConfigError, match="必须是字符串"):
        load_default_account(cfg_path)


# ── 6.3 load_step_config 账号级注入 ──────────────────────────────────────


ACCOUNT_CFG = (
    'default_account = "a"\n'
    "[accounts.a]\n"
    'hashtag_base = ["x"]\n'
    'glossary = "ga.md"\n'
    "[accounts.b]\n"
    'hashtag_base = ["y"]\n'
    'glossary = "gb.md"\n'
    "[steps.copy]\n"
    "[steps.asr]\n"
    "[steps.subcopy]\n"
    "[steps.scoring]\n"
)


def test_load_step_config_copy_injects_default_account_hashtag_base(tmp_path: Path) -> None:
    cfg_path = _write_cfg(tmp_path, ACCOUNT_CFG)
    copy_cfg = load_step_config(cfg_path, "copy", CopyConfig)
    assert copy_cfg.hashtag_base == ("x",)


def test_load_step_config_subcopy_and_asr_inject_account_fields(tmp_path: Path) -> None:
    cfg_path = _write_cfg(tmp_path, ACCOUNT_CFG)
    subcopy_cfg = load_step_config(cfg_path, "subcopy", SubCopyConfig)
    assert subcopy_cfg.hashtag_base == ("x",)
    assert subcopy_cfg.glossary_path == "ga.md"
    asr_cfg = load_step_config(cfg_path, "asr", AsrConfig)
    assert asr_cfg.glossary_path == "ga.md"


def test_load_step_config_explicit_account_overrides_default(tmp_path: Path) -> None:
    cfg_path = _write_cfg(tmp_path, ACCOUNT_CFG)
    copy_cfg = load_step_config(cfg_path, "copy", CopyConfig, account="b")
    assert copy_cfg.hashtag_base == ("y",)
    asr_cfg = load_step_config(cfg_path, "asr", AsrConfig, account="b")
    assert asr_cfg.glossary_path == "gb.md"


def test_load_step_config_explicit_step_values_win(tmp_path: Path) -> None:
    cfg_path = _write_cfg(
        tmp_path,
        'default_account = "a"\n'
        "[accounts.a]\n"
        'hashtag_base = ["x"]\n'
        'glossary = "ga.md"\n'
        "[steps.subcopy]\n"
        'hashtag_base = ["z"]\n'
        'glossary_path = "override.md"\n'
        "[steps.asr]\n"
        'glossary_path = "step-asr.md"\n',
    )
    subcopy_cfg = load_step_config(cfg_path, "subcopy", SubCopyConfig)
    assert subcopy_cfg.hashtag_base == ("z",)
    assert subcopy_cfg.glossary_path == "override.md"
    asr_cfg = load_step_config(cfg_path, "asr", AsrConfig)
    assert asr_cfg.glossary_path == "step-asr.md"


@pytest.mark.parametrize(
    "cls,step", [(ScoreConfig, "scoring"), (GateConfig, "gate"), (UploadConfig, "upload")]
)
def test_load_step_config_non_account_steps_work_without_accounts(
    tmp_path: Path, cls: type[object], step: str
) -> None:
    cfg_path = _write_cfg(tmp_path, f"[steps.{step}]\n")
    cfg = load_step_config(cfg_path, step, cls)
    assert isinstance(cfg, cls)


def test_load_step_config_missing_account_only_errors_when_injection_needed(
    tmp_path: Path,
) -> None:
    cfg_path = _write_cfg(tmp_path, "[steps.copy]\n[steps.scoring]\n")
    with pytest.raises(ConfigError, match="未配置 default_account"):
        load_step_config(cfg_path, "copy", CopyConfig)
    # scoring 不需要账号 → 正常
    assert load_step_config(cfg_path, "scoring", ScoreConfig) is not None


def test_step_level_glossary_path_defaults_to_empty_string() -> None:
    assert SubCopyConfig().glossary_path == ""
    assert AsrConfig().glossary_path == ""


# ── 6.4 迁移清理（回归）─────────────────────────────────────────────────


def test_legacy_hashtag_symbols_removed() -> None:
    assert hasattr(config_module, "HashtagConfig") is False
    assert hasattr(config_module, "load_hashtag_config") is False


def test_upload_config_only_technical_fields() -> None:
    cfg = UploadConfig()
    for name in ("account", "location", "location_expect", "schedule_slots", "max_per_day"):
        assert not hasattr(cfg, name)
    for name in (
        "cover_seconds",
        "cover_image_suffix",
        "allow_reupload",
        "duration_tolerance",
        "mode",
    ):
        assert hasattr(cfg, name)
    assert {f.name for f in fields(UploadConfig)} == {
        "cover_seconds",
        "cover_image_suffix",
        "allow_reupload",
        "duration_tolerance",
        "mode",
    }


def test_repo_config_toml_migrated_cleanly() -> None:
    payload = tomllib.loads((REPO_ROOT / "config.toml").read_text(encoding="utf-8"))
    assert "default_account" in payload
    assert "accounts" in payload
    assert "hashtag" not in payload
    steps = payload["steps"]
    assert set(steps["upload"]) == {
        "allow_reupload",
        "cover_image_suffix",
        "cover_seconds",
        "duration_tolerance",
        "mode",
    } or not (
        {"account", "location", "location_expect", "schedule_slots", "max_per_day"}
        & set(steps["upload"])
    )
    assert "glossary_path" not in steps["asr"]
    assert "glossary_path" not in steps["subcopy"]


def test_repo_config_account_smoke() -> None:
    cfg_path = REPO_ROOT / "config.toml"
    default = load_default_account(cfg_path)
    acct = load_account_config(cfg_path, default)
    assert acct.platform == "tiktok"
