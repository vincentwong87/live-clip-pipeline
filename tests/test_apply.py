"""`scripts/apply.py`（资产闭环唯一写入口，ADR-046 / ADR-047 / STD-010）测试。

⚠️ **隔离**：每个用例把真实 STD-005 复制到 ``tmp_path/docs/standards/`` 并
``monkeypatch.chdir(tmp_path)``（``apply.GLOSSARY_REL`` 相对 cwd），台账/候选
全在 ``tmp_path/tmpdata`` —— 真实仓库文件零改动。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from liveclip.assets.ledger import content_fingerprint
from liveclip.core.errors import EXIT_FAILED, EXIT_OK
from liveclip.glossary import (
    load_cover_forbidden,
    load_glossary,
    load_selling_point_classes,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_GLOSSARY = REPO_ROOT / "docs" / "standards" / "005-fabric-glossary.md"
GLOSSARY_REL = "docs/standards/005-fabric-glossary.md"
SESSION = "s1"


def _load_apply() -> Any:
    path = REPO_ROOT / "scripts" / "apply.py"
    spec = importlib.util.spec_from_file_location("liveclip_test_script_apply", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


APPLY = _load_apply()


def _cand(
    seq: int,
    word: str,
    *,
    asset_type: str = "term",
    count: int = 3,
    **extra: Any,
) -> dict[str, Any]:
    fp = content_fingerprint(word)
    full = f"{asset_type}:{fp}"
    payload: dict[str, Any] = {
        "id": full,
        "candidate_id": full,
        "seq": seq,
        "asset_type": asset_type,
        "fingerprint": fp,
        "word": word,
        "count": count,
        "suggested_action": asset_type,
        "evidence": f"scoring 未命中词，本场出现 {count} 次",
        "source": "scoring/unmatched_words.json",
        "status": "pending",
    }
    payload.update(extra)
    return payload


class _Sandbox:
    def __init__(self, tmp_path: Path, root: Path, glossary: Path) -> None:
        self.tmp_path = tmp_path
        self.root = root
        self.glossary = glossary
        self.candidates_path = root / "assets" / "candidates" / SESSION / "candidates.json"

    def write_candidates(self, items: list[dict[str, Any]]) -> None:
        self.candidates_path.parent.mkdir(parents=True, exist_ok=True)
        self.candidates_path.write_text(
            json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def read_candidates(self) -> list[dict[str, Any]]:
        loaded: list[dict[str, Any]] = json.loads(self.candidates_path.read_text(encoding="utf-8"))
        return loaded

    def run(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = APPLY.main(["--root", str(self.root), *argv])
        return code, out.getvalue(), err.getvalue()

    def glossary_text(self) -> str:
        return self.glossary.read_text(encoding="utf-8")

    def ledger_records(self) -> list[dict[str, Any]]:
        path = self.root / "assets" / "ledger.jsonl"
        if not path.exists():
            return []
        records: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
        return records


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Sandbox:
    glossary = tmp_path / GLOSSARY_REL
    glossary.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REAL_GLOSSARY, glossary)
    root = tmp_path / "tmpdata"
    sb = _Sandbox(tmp_path, root, glossary)
    sb.write_candidates(
        [
            _cand(1, "测试新术语甲", count=3),
            _cand(2, "测试待拒绝乙", count=2),
            _cand(3, "压皱的处理", count=2),
        ]
    )
    monkeypatch.chdir(tmp_path)
    return sb


# ── list ─────────────────────────────────────────────────────────────────


def test_list_renders_table_with_word_and_headers(sandbox: _Sandbox) -> None:
    code, out, _err = sandbox.run("list")
    assert code == EXIT_OK
    assert "测试新术语甲" in out
    for header in ("seq", "asset_type", "word", "count", "suggested_action", "evidence", "status"):
        assert header in out


def test_list_unknown_session_returns_failed(sandbox: _Sandbox) -> None:
    code, _out, err = sandbox.run("list", "nosuchsession")
    assert code == EXIT_FAILED
    assert "错误" in err


def test_list_without_candidates_dir_returns_failed(sandbox: _Sandbox) -> None:
    shutil.rmtree(sandbox.root / "assets")
    code, _out, err = sandbox.run("list")
    assert code == EXIT_FAILED
    assert "错误" in err


# ── confirm (term) ───────────────────────────────────────────────────────


def test_confirm_term_inserts_single_row_and_records_ledger(sandbox: _Sandbox) -> None:
    before = sandbox.glossary_text()
    code, out, err = sandbox.run("confirm", "1")
    assert code == EXIT_OK, err

    after = sandbox.glossary_text()
    new_row = "| **测试新术语甲** | — | — |  | 待补：依据 |"
    assert new_row in after.splitlines()
    # 其余行逐字不变（只多这 1 行）
    assert [line for line in after.split("\n") if line != new_row] == before.split("\n")
    assert len(after.splitlines()) == len(before.splitlines()) + 1

    fp = content_fingerprint("测试新术语甲")
    records = sandbox.ledger_records()
    assert len(records) == 1
    assert records[0]["action"] == "confirm"
    assert records[0]["asset_type"] == "term"
    assert records[0]["fingerprint"] == f"term:{fp}"
    assert records[0]["word"] == "测试新术语甲"
    assert records[0]["changed_file"] == GLOSSARY_REL
    assert records[0]["confirmed_by"] == "cli"

    cands = sandbox.read_candidates()
    assert cands[0]["status"] == "confirmed"
    assert cands[1]["status"] == "pending"

    # 三个生产 loader 均可解析改后本体
    assert load_glossary(sandbox.glossary) is not None
    assert load_selling_point_classes(sandbox.glossary)
    assert load_cover_forbidden(sandbox.glossary)
    assert "新术语" in out or "新增术语" in out


def test_confirm_is_idempotent_by_seq_and_by_candidate_id(sandbox: _Sandbox) -> None:
    code, _out, _err = sandbox.run("confirm", "1")
    assert code == EXIT_OK
    glossary_after_first = sandbox.glossary_text()
    ledger_after_first = sandbox.ledger_records()
    assert len(ledger_after_first) == 1

    code, out, _err = sandbox.run("confirm", "1")
    assert code == EXIT_OK
    assert "已存在" in out
    assert sandbox.glossary_text() == glossary_after_first
    assert len(sandbox.ledger_records()) == 1

    fp = content_fingerprint("测试新术语甲")
    code, out, _err = sandbox.run("confirm", f"term:{fp}")
    assert code == EXIT_OK
    assert "已存在" in out
    assert sandbox.glossary_text() == glossary_after_first
    assert len(sandbox.ledger_records()) == 1


def test_confirm_after_reject_is_explicit_restore(sandbox: _Sandbox) -> None:
    code, _out, _err = sandbox.run("reject", "2")
    assert code == EXIT_OK
    before_confirm = sandbox.glossary_text()

    code, out, err = sandbox.run("confirm", "2")
    assert code == EXIT_OK, err
    assert "曾被拒绝" in out
    assert "| **测试待拒绝乙** | — | — |  | 待补：依据 |" in sandbox.glossary_text().splitlines()
    assert sandbox.glossary_text() != before_confirm

    actions = [r["action"] for r in sandbox.ledger_records()]
    assert actions == ["reject", "confirm"]
    assert sandbox.read_candidates()[1]["status"] == "confirmed"


def test_confirm_falls_back_to_ledger_when_candidate_rerun_absent(
    sandbox: _Sandbox,
) -> None:
    """候选清单重跑后该词已不在清单：按完整 candidate_id 查台账幂等兜底 → 0。"""
    code, _out, _err = sandbox.run("confirm", "1")
    assert code == EXIT_OK
    glossary_after = sandbox.glossary_text()

    # 模拟 collector 重跑：已处理词不再出现
    sandbox.write_candidates([_cand(1, "测试待拒绝乙", count=2)])
    fp = content_fingerprint("测试新术语甲")

    code, out, _err = sandbox.run("confirm", f"term:{fp}")
    assert code == EXIT_OK
    assert "已存在" in out or "无需改动" in out
    assert sandbox.glossary_text() == glossary_after
    assert len(sandbox.ledger_records()) == 1


# ── reject ───────────────────────────────────────────────────────────────


def test_reject_keeps_glossary_unchanged_and_records_ledger(sandbox: _Sandbox) -> None:
    before = sandbox.glossary_text()
    code, _out, err = sandbox.run("reject", "2")
    assert code == EXIT_OK, err
    assert sandbox.glossary_text() == before

    records = sandbox.ledger_records()
    assert len(records) == 1
    assert records[0]["action"] == "reject"
    assert records[0]["changed_file"] == ""
    assert records[0]["word"] == "测试待拒绝乙"
    assert sandbox.read_candidates()[1]["status"] == "rejected"

    code, out, _err = sandbox.run("reject", "2")
    assert code == EXIT_OK
    assert "已拒绝" in out
    assert len(sandbox.ledger_records()) == 1
    assert sandbox.glossary_text() == before


def test_reject_already_effective_candidate_fails(sandbox: _Sandbox) -> None:
    code, _out, err = sandbox.run("confirm", "1")
    assert code == EXIT_OK
    glossary_after = sandbox.glossary_text()

    code, _out, err = sandbox.run("reject", "1")
    assert code == EXIT_FAILED
    assert "已生效" in err
    assert sandbox.glossary_text() == glossary_after
    assert len(sandbox.ledger_records()) == 1
    assert sandbox.read_candidates()[0]["status"] == "confirmed"


# ── edit: asr_mapping ────────────────────────────────────────────────────


def test_edit_asr_mapping_appends_token_to_target_row_only(sandbox: _Sandbox) -> None:
    before_lines = sandbox.glossary_text().split("\n")
    code, _out, err = sandbox.run(
        "edit",
        "1",
        "--asset-type=asr_mapping",
        "--target-word=四经绞罗",
        "--word=测试错词甲",
    )
    assert code == EXIT_OK, err

    after_lines = sandbox.glossary_text().split("\n")
    assert len(after_lines) == len(before_lines)
    changed = [(old, new) for old, new in zip(before_lines, after_lines, strict=True) if old != new]
    assert len(changed) == 1
    old_line, new_line = changed[0]
    assert old_line.startswith("| **四经绞罗** |")
    # 只改「常见 ASR 错词」单元格：其余单元格逐字不变，错词追加在既有 token 之后
    # （不写死该行原有错词列内容 —— 词库增删错词不应让测试变红）
    old_cells = old_line.split("|")
    new_cells = new_line.split("|")
    assert new_cells[:4] == old_cells[:4]
    assert new_cells[5:] == old_cells[5:]
    trail = old_cells[4][len(old_cells[4].rstrip()) :]
    assert new_cells[4] == f"{old_cells[4].rstrip()} `测试错词甲`{trail}"
    assert "`测试错词甲`" in new_line

    fp = content_fingerprint("测试错词甲")
    records = sandbox.ledger_records()
    assert len(records) == 1
    assert records[0]["action"] == "edit"
    assert records[0]["asset_type"] == "asr_mapping"
    assert records[0]["fingerprint"] == f"asr_mapping:{fp}"
    assert records[0]["word"] == "测试错词甲"
    assert records[0]["changed_file"] == GLOSSARY_REL

    cand = sandbox.read_candidates()[0]
    assert cand["status"] == "edited"
    assert cand["asset_type"] == "asr_mapping"
    assert cand["word"] == "测试错词甲"
    assert cand["fingerprint"] == fp
    assert cand["id"] == f"asr_mapping:{fp}"
    assert cand["candidate_id"] == f"asr_mapping:{fp}"
    assert cand["target_word"] == "四经绞罗"

    glossary = load_glossary(sandbox.glossary)
    assert "测试错词甲" in glossary.terms["四经绞罗"]

    # 幂等：同一错词再 edit 一次 → 0、不加 token、不记账
    after_first = sandbox.glossary_text()
    code, out, _err = sandbox.run(
        "edit",
        "1",
        "--asset-type=asr_mapping",
        "--target-word=四经绞罗",
        "--word=测试错词甲",
    )
    assert code == EXIT_OK
    assert "已存在" in out
    assert sandbox.glossary_text() == after_first
    assert len(sandbox.ledger_records()) == 1


# ── edit: selling_class ──────────────────────────────────────────────────


def test_edit_selling_class_updates_only_class_cell(sandbox: _Sandbox) -> None:
    before_lines = sandbox.glossary_text().split("\n")
    code, _out, err = sandbox.run(
        "edit", "3", "--asset-type=selling_class", "--selling-class=强·工艺"
    )
    assert code == EXIT_OK, err

    after_lines = sandbox.glossary_text().split("\n")
    assert len(after_lines) == len(before_lines)
    changed = [(old, new) for old, new in zip(before_lines, after_lines, strict=True) if old != new]
    assert len(changed) == 1
    old_line, new_line = changed[0]
    old_cells = old_line.split("|")
    new_cells = new_line.split("|")
    # 结构断言（不写死备注列字面 —— 词库回填依据后备注列会变）：
    # 行格式 = | 词 | 卖点分类 | 其他列... |；只允许卖点分类列变化，其余列逐字节一致
    assert len(old_cells) == len(new_cells) == 7  # 首尾空段 + 5 列
    assert old_cells[1].strip() == "**压皱的处理**"
    assert old_cells[2].strip() == "—"
    assert new_cells[2].strip() == "强·工艺"
    assert old_cells[:2] == new_cells[:2]
    assert old_cells[3:] == new_cells[3:]

    fp = content_fingerprint("压皱的处理")
    records = sandbox.ledger_records()
    assert len(records) == 1
    assert records[0]["action"] == "edit"
    assert records[0]["asset_type"] == "selling_class"
    assert records[0]["fingerprint"] == f"selling_class:{fp}"
    assert sandbox.read_candidates()[2]["status"] == "edited"

    classes = {
        item.word: item.classification for item in load_selling_point_classes(sandbox.glossary)
    }
    assert classes["压皱的处理"] == "强·工艺"

    # 幂等：再 edit 一次同分类 → 0、不记账
    after_first = sandbox.glossary_text()
    code, out, _err = sandbox.run(
        "edit", "3", "--asset-type=selling_class", "--selling-class=强·工艺"
    )
    assert code == EXIT_OK
    assert "已存在" in out
    assert sandbox.glossary_text() == after_first
    assert len(sandbox.ledger_records()) == 1


# ── edit: term 改词 ──────────────────────────────────────────────────────


def test_edit_term_word_adds_new_word_and_skips_old(sandbox: _Sandbox) -> None:
    code, _out, err = sandbox.run("edit", "1", "--word=测试新术语丙")
    assert code == EXIT_OK, err

    text = sandbox.glossary_text()
    assert "| **测试新术语丙** | — | — |  | 待补：依据 |" in text.splitlines()
    assert "测试新术语甲" not in text

    new_fp = content_fingerprint("测试新术语丙")
    records = sandbox.ledger_records()
    assert len(records) == 1
    assert records[0]["action"] == "edit"
    assert records[0]["fingerprint"] == f"term:{new_fp}"
    assert records[0]["word"] == "测试新术语丙"

    cand = sandbox.read_candidates()[0]
    assert cand["status"] == "edited"
    assert cand["word"] == "测试新术语丙"
    assert cand["fingerprint"] == new_fp
    assert cand["id"] == f"term:{new_fp}"
    assert cand["candidate_id"] == f"term:{new_fp}"


# ── 越界 / 错误路径 ──────────────────────────────────────────────────────


@pytest.mark.parametrize("bad_class", ["弱·工艺", "超强·面料"], ids=["no-such-class", "unknown"])
def test_edit_selling_class_invalid_value_fails(sandbox: _Sandbox, bad_class: str) -> None:
    before = sandbox.glossary_text()
    code, _out, err = sandbox.run(
        "edit", "3", "--asset-type=selling_class", f"--selling-class={bad_class}"
    )
    assert code == EXIT_FAILED
    assert "错误" in err
    assert sandbox.glossary_text() == before
    assert sandbox.ledger_records() == []


def test_edit_asr_mapping_missing_target_word_fails(sandbox: _Sandbox) -> None:
    before = sandbox.glossary_text()
    code, _out, err = sandbox.run("edit", "1", "--asset-type=asr_mapping", "--word=测试错词甲")
    assert code == EXIT_FAILED
    assert "target-word" in err or "正词" in err
    assert sandbox.glossary_text() == before
    assert sandbox.ledger_records() == []


def test_edit_asr_mapping_missing_target_row_fails(sandbox: _Sandbox) -> None:
    before = sandbox.glossary_text()
    code, _out, err = sandbox.run(
        "edit",
        "1",
        "--asset-type=asr_mapping",
        "--target-word=不存在的正词",
        "--word=测试错词甲",
    )
    assert code == EXIT_FAILED
    assert "找不到正词行" in err
    assert sandbox.glossary_text() == before
    assert sandbox.ledger_records() == []


def test_edit_category_field_not_implemented_fails(sandbox: _Sandbox) -> None:
    before = sandbox.glossary_text()
    code, _out, err = sandbox.run("edit", "1", "--asset-type=category_field")
    assert code == EXIT_FAILED
    assert "首期 apply 尚未实现改本体" in err
    assert sandbox.glossary_text() == before
    assert sandbox.ledger_records() == []


@pytest.mark.parametrize(
    "argv",
    [
        ("confirm", "9999"),
        ("confirm", "term:deadbeef"),
        ("reject", "9999"),
        ("list", "nosuchsession"),
    ],
    ids=["confirm-seq-missing", "confirm-id-missing", "reject-seq-missing", "list-session-missing"],
)
def test_missing_candidate_or_session_fails(sandbox: _Sandbox, argv: tuple[str, ...]) -> None:
    before = sandbox.glossary_text()
    code, _out, err = sandbox.run(*argv)
    assert code == EXIT_FAILED
    assert "错误" in err
    assert sandbox.glossary_text() == before
    assert sandbox.ledger_records() == []


@pytest.mark.parametrize("bad_word", ["测试甲|乙", "测试甲`乙"], ids=["pipe", "backtick"])
def test_edit_term_word_with_illegal_chars_fails(sandbox: _Sandbox, bad_word: str) -> None:
    before = sandbox.glossary_text()
    code, _out, err = sandbox.run("edit", "1", f"--word={bad_word}")
    assert code == EXIT_FAILED
    assert "非法字符" in err
    assert sandbox.glossary_text() == before
    assert sandbox.ledger_records() == []


def test_write_glossary_checked_validation_failure_does_not_write_or_record(
    sandbox: _Sandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本体校验失败 → 不半改、不记账、候选状态不变。"""
    before = sandbox.glossary_text()

    def boom(_path: object) -> None:
        raise RuntimeError("虚构校验失败")

    monkeypatch.setattr("liveclip.glossary.load_selling_point_classes", boom)
    code, _out, err = sandbox.run("confirm", "1")
    assert code == EXIT_FAILED
    assert "校验失败" in err or "未落盘" in err
    assert sandbox.glossary_text() == before
    assert sandbox.ledger_records() == []
    assert sandbox.read_candidates()[0]["status"] == "pending"
