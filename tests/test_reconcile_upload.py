"""对账的定时预约判定（ADR-042 决策 9）。

`_is_scheduled_in_future` 位于 `scripts/reconcile_upload.py`：`scripts/` 无
`__init__.py`，按本项目既有测试约定用 importlib 按文件路径加载
（见 `test_memguard.py` / `test_orchestration.py`），避免与 mypy
`files = ["src", "scripts", "tests"]` 产生同名模块冲突。

`now` 由调用方传入 —— 测试固定时刻，不依赖真实时钟。
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)  # = 20:00 +08:00


def _load_reconcile_upload() -> Any:
    path = REPO_ROOT / "scripts" / "reconcile_upload.py"
    spec = importlib.util.spec_from_file_location("liveclip_test_script_reconcile_upload", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_MOD = _load_reconcile_upload()
_is_scheduled_in_future = _MOD._is_scheduled_in_future


def test_empty_scheduled_at_is_false() -> None:
    """空串 = 未定时 ⇒ 照旧对账。"""
    assert _is_scheduled_in_future("", NOW) is False


def test_future_scheduled_at_is_true() -> None:
    """带时区的未来时间 ⇒ 预约中，跳过对账。"""
    assert _is_scheduled_in_future("2026-12-17T19:30:00+08:00", NOW) is True


def test_past_scheduled_at_is_false() -> None:
    """带时区的过去时间 ⇒ 已到点，照旧对账。"""
    assert _is_scheduled_in_future("2026-12-15T19:30:00+08:00", NOW) is False


def test_garbage_scheduled_at_is_false() -> None:
    """脏格式 ⇒ 按空处理，不让一个脏字段卡住整批。"""
    assert _is_scheduled_in_future("garbage-not-a-date", NOW) is False


def test_naive_scheduled_at_interpreted_as_business_tz() -> None:
    """无时区 ⇒ 按业务时区 +08:00 解释（2026-12-17 19:30 +08 = 11:30 UTC > 12:00 UTC）。"""
    assert _is_scheduled_in_future("2026-12-17T19:30:00", NOW) is True
