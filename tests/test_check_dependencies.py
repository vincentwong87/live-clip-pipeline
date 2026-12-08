"""依赖准入检查脚本的测试（ADR-001 机械化门禁）。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import pytest as _pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_dependencies.py"
_spec = importlib.util.spec_from_file_location("check_dependencies", _SCRIPT)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
sys.modules["check_dependencies"] = _mod
_spec.loader.exec_module(_mod)


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "pyproject.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_real_pyproject_passes() -> None:
    """项目自己的 pyproject.toml 必须通过 —— 这是门禁自身有效性的证明。"""
    root = Path(__file__).resolve().parents[1]
    problems = _mod.check(root / "pyproject.toml")
    assert problems == [], f"项目依赖说明不合规: {problems}"


def test_missing_rationale_is_reported(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
[project]
name = "x"
dependencies = [
    # httpx：用于下载回放。
    "httpx>=0.27.0",
]
""",
    )
    problems = _mod.check(path)
    assert any("去掉它会怎样" in p for p in problems)


def test_missing_usage_is_reported(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
[project]
name = "x"
dependencies = [
    # httpx 去掉后无法下载，会导致下载环节失败。
    "httpx>=0.27.0",
]
""",
    )
    problems = _mod.check(path)
    assert any("用于哪个环节" in p for p in problems)


def test_no_comment_at_all_is_reported(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
[project]
name = "x"
dependencies = ["httpx>=0.27.0"]
""",
    )
    problems = _mod.check(path)
    assert any("没有写明" in p for p in problems)


def test_inline_comment_is_accepted(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
[project]
name = "x"
dependencies = [
    "httpx>=0.27.0",  # httpx：用于下载回放；去掉后无法下载回放。
]
""",
    )
    assert _mod.check(path) == []


def test_single_line_array_is_parsed(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
[project]
name = "x"
dependencies = ["httpx>=0.27.0"]
""",
    )
    problems = _mod.check(path)
    assert any("httpx" in p for p in problems)


def test_empty_dependencies_is_flagged(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
[project]
name = "x"
dependencies = []
""",
    )
    problems = _mod.check(path)
    assert problems


def test_malformed_toml_raises(tmp_path: Path) -> None:
    path = _write(tmp_path, "[project\nname = broken")
    with pytest.raises(ValueError, match="解析失败"):
        _mod.check(path)


def test_cli_exit_codes(tmp_path: Path, capsys: _pytest.CaptureFixture[str]) -> None:
    good = _write(
        tmp_path,
        """
[project]
name = "x"
dependencies = [
    # httpx：用于下载回放；去掉后无法下载回放。
    "httpx>=0.27.0",
]
""",
    )
    assert _mod.main(["--pyproject", str(good)]) == 0

    bad = _write(
        tmp_path,
        """
[project]
name = "x"
dependencies = ["httpx>=0.27.0"]
""",
    )
    assert _mod.main(["--pyproject", str(bad)]) == 1

    assert _mod.main(["--pyproject", str(tmp_path / "nope.toml")]) == 2
