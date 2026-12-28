#!/usr/bin/env python
"""资产迭代闭环唯一写入口 —— ``apply`` CLI（ADR-046 / ADR-047 / STD-010）。

**执行载体无关**：人在终端直接敲就能完成「看清单 → 确认/拒绝/修改 → 改本体 + 记台账」
全流程，不依赖任何 AI 对话界面（STD-010）。AI 代敲只是可选的驱动方式。

用法::

    # 看候选清单（默认最近一个 session）
    python scripts/apply.py list
    python scripts/apply.py list 7719888801599179541

    # 确认生效：改 STD-005 本体 + 台账 append confirm（原子：改本体失败不记账）
    python scripts/apply.py confirm 1
    python scripts/apply.py confirm term:9f2a1b2c

    # 拒绝：不改本体，台账 append reject（已处理、不再推荐；可显式 confirm 恢复）
    python scripts/apply.py reject 2

    # 改后生效：按指定字段覆盖候选，再走 confirm 的「改本体 + 记账」
    python scripts/apply.py edit 3 --asset-type=asr_mapping --target-word=四经绞罗 --word=四经角踝
    python scripts/apply.py edit 4 --asset-type=selling_class --selling-class=弱·工艺

    # 回退已生效变更：只记台账 revert（不改本体，本体回退由 git revert 负责）
    python scripts/apply.py revert 1
    python scripts/apply.py revert term:9f2a1b2c

五态（ADR-047 决策 3 + 2.3 S-4 回退演练）：

| 命令 | 语义 | 台账 | 本体 STD-005 |
|---|---|---|---|
| ``list`` | 渲染候选清单为人类可读表格 | 不写 | 不动 |
| ``confirm <id>`` | 确认生效 | append ``confirm`` | 原子改（加行 / 加错词 / 改分类） |
| ``reject <id>`` | 拒绝（不是删除） | append ``reject`` | 不动 |
| ``edit <id> --...`` | 改后生效 | append ``edit`` | 原子改（用修改后的值） |
| ``revert <id>`` | 撤销已生效变更（纯审计） | append ``revert`` | 不动（本体回退用 ``git revert``） |

**改本体的原则**：只做行级/单元格级精确修改（锚定正词文本），其余部分逐字不变；
改后先用生产解析器（``liveclip.glossary``）在临时文件上校验通过，再原子替换本体。
定位不到目标行 / 校验失败 ⇒ 报错退出，**不半改半留**、不记账。

退出码（STD-002 §2）：0 成功（含幂等命中「已存在」）；1 业务失败；2 参数错误。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from liveclip.assets.collector import candidates_path
from liveclip.assets.ledger import (
    ASSET_TYPES,
    LedgerError,
    append_record,
    content_fingerprint,
    ledger_path,
    make_record,
    normalize_word,
    now_iso,
    read_records,
)
from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.glossary import SELLING_POINT_CLASSES

#: 词库本体（STD-005）相对仓库根路径（与 liveclip.glossary.GLOSSARY_DOC 同口径）
GLOSSARY_REL = "docs/standards/005-fabric-glossary.md"

#: 谁确认：CLI 直敲 / AI 代敲都记 cli（ADR-046 schema）
CONFIRMED_BY = "cli"

#: 首期可实现「改本体」的 asset_type（包 B/C 的 category_field/expression 后续任务）
_IMPLEMENTED_TYPES = ("term", "asr_mapping", "selling_class")


class ApplyError(RuntimeError):
    """apply 业务失败（参数 / 目标不存在 / 本体结构不匹配 / 校验失败）。"""


class _CandidateNotFound(ApplyError):
    def __init__(self, ref: str) -> None:
        super().__init__(f"候选 id 不存在：{ref}")
        self.ref = ref


@dataclass(frozen=True, slots=True)
class _Row:
    line_index: int
    canonical: str
    names: tuple[str, ...]
    cells: tuple[str, ...]
    class_col: int
    asr_col: int


@dataclass(frozen=True, slots=True)
class _BodyEdit:
    text: str
    changed: bool
    description: str
    already_message: str


@dataclass(frozen=True, slots=True)
class _Effective:
    asset_type: str
    word: str
    target_word: str
    selling_class: str


@dataclass(frozen=True, slots=True)
class _Resolved:
    session_id: str
    path: Path
    candidates: list[dict[str, Any]]
    index: int

    @property
    def candidate(self) -> dict[str, Any]:
        return self.candidates[self.index]


# ══════════════════════════════════════════════════════════════════════════
# STD-005 行级/单元格级编辑（稳定锚点 = 正词文本；其余逐字不变）
# ══════════════════════════════════════════════════════════════════════════


def _strip_markup(cell: str) -> str:
    return cell.replace("`", "").replace("*", "").strip()


def _row_cells(line: str) -> list[str] | None:
    """表格行的单元格（去空白）；非表格行返回 None。"""
    stripped = line.strip()
    if not stripped.startswith("|"):
        return None
    return [c.strip() for c in stripped.strip("|").split("|")]


def _is_separator(cells: list[str]) -> bool:
    return bool(cells) and all(c and set(c) <= {"-", ":", " "} for c in cells)


def _canonical_from_cell(cell: str) -> str:
    """正词单元格清洗（与 glossary._clean_canonical 同口径）：去括注、去 markup、取首个。"""
    raw = re.sub(r"（[^）]*）", "", cell)
    raw = _strip_markup(raw)
    if not raw:
        return ""
    return raw.split("/")[0].strip()


def _row_names(cell: str) -> tuple[str, ...]:
    """正词单元格能匹配到的名字集合（首正词 + `/` 分隔的别名）。"""
    raw = re.sub(r"（[^）]*）", "", cell)
    raw = _strip_markup(raw)
    return tuple(p.strip() for p in raw.split("/") if p.strip())


def _scan_glossary_rows(lines: list[str]) -> list[_Row]:
    """扫描 STD-005 的 5 列术语表（正词 / 卖点分类 / 英文写法 / 常见 ASR 错词 / 备注）。

    非表格行不重置表头上下文（同 glossary._parse_doc：§2.5 子表标记行夹在表头与
    数据行之间）；换表时表头会再次出现 ⇒ 天然重定位。
    """
    rows: list[_Row] = []
    word_col = -1
    class_col = -1
    asr_col = -1
    for index, line in enumerate(lines):
        cells = _row_cells(line)
        if cells is None or _is_separator(cells):
            continue
        headers = [_strip_markup(c) for c in cells]
        if len(cells) >= 5 and headers[0] == "正词" and any("错词" in h for h in headers):
            word_col = 0
            class_col = headers.index("卖点分类") if "卖点分类" in headers else -1
            asr_col = next((i for i, h in enumerate(headers) if "错词" in h), -1)
            continue
        if word_col < 0 or class_col < 0 or asr_col < 0 or len(cells) < 5:
            continue
        canonical = _canonical_from_cell(cells[0])
        if not canonical:
            continue
        rows.append(
            _Row(
                line_index=index,
                canonical=canonical,
                names=_row_names(cells[0]),
                cells=tuple(cells),
                class_col=class_col,
                asr_col=asr_col,
            )
        )
    return rows


def _find_row(rows: list[_Row], word: str) -> _Row | None:
    target = normalize_word(word)
    for row in rows:
        if any(normalize_word(name) == target for name in row.names):
            return row
    return None


def _cell_spans(line: str) -> list[tuple[int, int]]:
    """一行表格里每个单元格的内部字符区间 ``(start, end)``（不含两侧 ``|``）。"""
    pipes = [i for i, ch in enumerate(line) if ch == "|"]
    if len(pipes) < 2:
        return []
    return [(pipes[i] + 1, pipes[i + 1]) for i in range(len(pipes) - 1)]


def _find_term_append_line(lines: list[str]) -> int:
    """新增术语的插入锚点：§2.5 最后一张 5 列术语表的最后一行数据行下标。"""
    start: int | None = None
    for index, line in enumerate(lines):
        if line.strip().startswith("### 2.5"):
            start = index
            break
    if start is None:
        raise ApplyError("STD-005 里找不到 §2.5 小节，无法定位新增术语的表格")
    end = len(lines)
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith("### ") or stripped.startswith("## "):
            end = index
            break
    in_table = False
    last_data: int | None = None
    for index in range(start + 1, end):
        cells = _row_cells(lines[index])
        if cells is None or _is_separator(cells):
            continue
        headers = [_strip_markup(c) for c in cells]
        if len(cells) >= 5 and headers[0] == "正词" and any("错词" in h for h in headers):
            in_table = True
            continue
        if in_table and len(cells) >= 5:
            last_data = index
    if last_data is None:
        raise ApplyError("STD-005 §2.5 里没有可追加的 5 列术语表（结构对不上，按止损不动手）")
    return last_data


def _asr_tokens(cell: str) -> set[str]:
    """提取「常见 ASR 错词」格里被反引号/加粗包裹的错词 token（同 glossary._extract_variants）。"""
    tokens: set[str] = set()
    for match in re.findall(r"\*\*([^*]+)\*\*", cell):
        token = _strip_markup(match)
        if token and not token.startswith("—"):
            tokens.add(token)
    for match in re.findall(r"`([^`]+)`", cell):
        token = match.strip()
        if token and not token.startswith("—"):
            tokens.add(token)
    return tokens


def _replace_cell(line: str, col: int, new_inner: str) -> str:
    spans = _cell_spans(line)
    if col >= len(spans):
        raise ApplyError(f"单元格列号越界（col={col}，共 {len(spans)} 列）—— STD-005 结构对不上")
    start, end = spans[col]
    return line[:start] + new_inner + line[end:]


def _op_term(text: str, word: str) -> _BodyEdit:
    """term：STD-005 §2.5 表格新增一行正词（分类 —、英文 —、备注 待补：依据）。"""
    if any(ch in word for ch in "|`\n\r"):
        raise ApplyError(f"术语词面含非法字符（| ` 换行）：{word!r}")
    lines = text.split("\n")
    rows = _scan_glossary_rows(lines)
    existing = _find_row(rows, word)
    if existing is not None:
        return _BodyEdit(
            text=text,
            changed=False,
            description=f"新增术语「{word}」",
            already_message=f"术语「{word}」已存在（第 {existing.line_index + 1} 行：{existing.canonical}）",
        )
    anchor = _find_term_append_line(lines)
    new_row = f"| **{word}** | — | — |  | 待补：依据 |"
    lines.insert(anchor + 1, new_row)
    return _BodyEdit(
        text="\n".join(lines),
        changed=True,
        description=f"新增术语「{word}」入 STD-005 §2.5（卖点分类 —，英文 —，备注 待补：依据）",
        already_message="",
    )


def _op_asr_mapping(text: str, target_word: str, wrong_word: str) -> _BodyEdit:
    """asr_mapping：正词行「常见 ASR 错词」列追加一个错词（反引号包裹）。"""
    for label, value in (("正词", target_word), ("错词", wrong_word)):
        if not value or any(ch in value for ch in "|`\n\r"):
            raise ApplyError(f"{label}含非法字符或为空：{value!r}")
    lines = text.split("\n")
    rows = _scan_glossary_rows(lines)
    row = _find_row(rows, target_word)
    if row is None:
        raise ApplyError(f"STD-005 里找不到正词行「{target_word}」—— 不改本体、不猜行")
    tokens = _asr_tokens(row.cells[row.asr_col])
    if any(normalize_word(tok) == normalize_word(wrong_word) for tok in tokens):
        return _BodyEdit(
            text=text,
            changed=False,
            description=f"「{row.canonical}」行常见 ASR 错词追加 `{wrong_word}`",
            already_message=f"错词「{wrong_word}」已存在于「{row.canonical}」行",
        )
    line = lines[row.line_index]
    spans = _cell_spans(line)
    if row.asr_col >= len(spans):
        raise ApplyError(f"「{row.canonical}」行单元格数对不上 —— STD-005 结构异常")
    start, end = spans[row.asr_col]
    old = line[start:end]
    lead = old[: len(old) - len(old.lstrip())]
    trail = old[len(old.rstrip()) :]
    core = old.strip()
    token = f"`{wrong_word}`"
    new_core = token if core in ("", "—") else f"{core} {token}"
    lines[row.line_index] = line[:start] + lead + new_core + trail + line[end:]
    return _BodyEdit(
        text="\n".join(lines),
        changed=True,
        description=f"「{row.canonical}」行常见 ASR 错词追加 `{wrong_word}`",
        already_message="",
    )


def _op_selling_class(text: str, word: str, new_class: str) -> _BodyEdit:
    """selling_class：正词行「卖点分类」列改分类（值域按 STD-005 枚举校验）。"""
    if new_class not in SELLING_POINT_CLASSES:
        raise ApplyError(
            f"卖点分类 {new_class!r} 不在 STD-005 值域内（允许：{' / '.join(SELLING_POINT_CLASSES)}）"
        )
    lines = text.split("\n")
    rows = _scan_glossary_rows(lines)
    row = _find_row(rows, word)
    if row is None:
        raise ApplyError(f"STD-005 里找不到正词行「{word}」—— 不改本体、不猜行")
    if row.class_col >= len(row.cells):
        raise ApplyError(f"「{row.canonical}」行缺卖点分类列 —— STD-005 结构异常")
    current = _strip_markup(row.cells[row.class_col])
    if current == new_class:
        return _BodyEdit(
            text=text,
            changed=False,
            description=f"「{row.canonical}」卖点分类 {current} → {new_class}",
            already_message=f"「{row.canonical}」卖点分类已是 {new_class}",
        )
    line = lines[row.line_index]
    start, end = _cell_spans(line)[row.class_col]
    old = line[start:end]
    lead = old[: len(old) - len(old.lstrip())]
    trail = old[len(old.rstrip()) :]
    lines[row.line_index] = line[:start] + lead + new_class + trail + line[end:]
    return _BodyEdit(
        text="\n".join(lines),
        changed=True,
        description=f"「{row.canonical}」卖点分类 {current or '（空）'} → {new_class}",
        already_message="",
    )


def _write_glossary_checked(new_text: str, glossary_path: Path) -> None:
    """写临时文件 → 用生产解析器校验 → 原子替换 STD-005（失败不落盘）。"""
    tmp = glossary_path.with_name("." + glossary_path.name + ".apply.tmp")
    tmp.write_text(new_text, encoding="utf-8")
    try:
        from liveclip.glossary import (
            load_cover_forbidden,
            load_glossary,
            load_selling_point_classes,
        )

        try:
            load_glossary(tmp)
            load_selling_point_classes(tmp)
            load_cover_forbidden(tmp)
        except Exception as exc:
            raise ApplyError(f"改后 STD-005 解析校验失败，未落盘：{exc}") from exc
        tmp.replace(glossary_path)
    finally:
        tmp.unlink(missing_ok=True)


# ══════════════════════════════════════════════════════════════════════════
# 候选清单定位（session / seq / candidate_id / 词面）
# ══════════════════════════════════════════════════════════════════════════


def _candidate_sessions(root: Path) -> list[str]:
    """已有候选清单的 session（按 candidates.json mtime 降序，最新在前）。"""
    base = root / "assets" / "candidates"
    if not base.is_dir():
        raise ApplyError(f"没有候选清单目录 {base} —— 请先运行 collector")
    found = [p for p in base.iterdir() if p.is_dir() and (p / "candidates.json").exists()]
    if not found:
        raise ApplyError(f"{base} 下没有任何候选清单 —— 请先运行 collector")
    found.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return [p.name for p in found]


def _latest_session(root: Path) -> str:
    return _candidate_sessions(root)[0]


def _read_candidates(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise ApplyError(f"候选清单不存在：{path}（请先运行 collector）")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ApplyError(f"候选清单读取失败 {path}：{exc}") from exc
    if not isinstance(raw, list):
        raise ApplyError(f"候选清单根节点必须是数组：{path}")
    return [item for item in raw if isinstance(item, dict)]


def _write_candidates(path: Path, data: list[dict[str, Any]]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _resolve_candidate(root: Path, session_arg: str | None, ref: str) -> _Resolved:
    ref = ref.strip()
    if not ref:
        raise ApplyError("缺少候选引用 id")
    if ref.isdigit():
        session = session_arg or _latest_session(root)
        path = candidates_path(root, session)
        data = _read_candidates(path)
        seq = int(ref)
        for index, cand in enumerate(data):
            try:
                if int(cand.get("seq", -1)) == seq:
                    return _Resolved(session_id=session, path=path, candidates=data, index=index)
            except (TypeError, ValueError):
                continue
        raise ApplyError(f"候选序号 {ref} 不存在（session={session}，{path} 共 {len(data)} 条）")
    if ":" in ref:
        sessions = [session_arg] if session_arg else _candidate_sessions(root)
        for session in sessions:
            path = candidates_path(root, session)
            if not path.exists():
                continue
            data = _read_candidates(path)
            for index, cand in enumerate(data):
                if cand.get("id") == ref or cand.get("candidate_id") == ref:
                    return _Resolved(session_id=session, path=path, candidates=data, index=index)
        raise _CandidateNotFound(ref)
    # 按词面（ADR-047 决策 2：按序号 / 按内容两种引用）
    session = session_arg or _latest_session(root)
    path = candidates_path(root, session)
    data = _read_candidates(path)
    target = normalize_word(ref)
    matches = [
        i
        for i, cand in enumerate(data)
        if normalize_word(str(cand.get("word", "") or "")) == target
    ]
    if len(matches) == 1:
        return _Resolved(session_id=session, path=path, candidates=data, index=matches[0])
    if len(matches) > 1:
        raise ApplyError(f"词面「{ref}」匹配到 {len(matches)} 条候选，请改用 seq 或 candidate_id")
    raise _CandidateNotFound(ref)


def _ledger_full_id_action(root: Path, ref: str) -> str | None:
    """已知完整 candidate_id 在台账里已处理的最后动作（幂等提示用；无则 None）。"""
    if ":" not in ref:
        return None
    asset_type = ref.split(":", 1)[0]
    if asset_type not in ASSET_TYPES:
        return None
    records = read_records(ledger_path(root))
    matched = [
        record
        for record in records
        if record.asset_type == asset_type
        and record.fingerprint == ref
        and record.action in ("confirm", "reject", "edit")
    ]
    return matched[-1].action if matched else None


def _effective_change(candidate: dict[str, Any], args: argparse.Namespace, mode: str) -> _Effective:
    asset_type = str(candidate.get("asset_type", "") or "term")
    word = str(candidate.get("word", "") or "")
    target_word = str(candidate.get("target_word", "") or "")
    selling_class = str(candidate.get("selling_class", "") or "")
    if mode == "edit":
        if getattr(args, "asset_type", None):
            asset_type = str(args.asset_type)
        if getattr(args, "word", None) is not None:
            word = str(args.word)
        if getattr(args, "target_word", None) is not None:
            target_word = str(args.target_word)
        if getattr(args, "selling_class", None) is not None:
            selling_class = str(args.selling_class)
    if asset_type not in ASSET_TYPES:
        raise ApplyError(f"非法 asset_type：{asset_type!r}（允许：{' / '.join(ASSET_TYPES)}）")
    if asset_type not in _IMPLEMENTED_TYPES:
        raise ApplyError(
            f"asset_type={asset_type!r} 首期 apply 尚未实现改本体"
            f"（首期只支持 {' / '.join(_IMPLEMENTED_TYPES)}）"
        )
    word = normalize_word(word)
    if not word:
        raise ApplyError("词面为空，无法生效")
    target_word = normalize_word(target_word) if target_word else ""
    if asset_type == "asr_mapping" and not target_word:
        raise ApplyError(
            "asr_mapping 需要正词行锚点：请用 "
            "`apply edit <id> --asset-type=asr_mapping --target-word=<正词> --word=<错词>`"
        )
    if asset_type == "selling_class":
        if not selling_class:
            raise ApplyError(
                "selling_class 需要新卖点分类：请用 "
                "`apply edit <id> --asset-type=selling_class --selling-class=<分类>`"
            )
        if selling_class not in SELLING_POINT_CLASSES:
            raise ApplyError(
                f"卖点分类 {selling_class!r} 不在值域内（允许：{' / '.join(SELLING_POINT_CLASSES)}）"
            )
    return _Effective(
        asset_type=asset_type,
        word=word,
        target_word=target_word,
        selling_class=selling_class,
    )


# ══════════════════════════════════════════════════════════════════════════
# 子命令
# ══════════════════════════════════════════════════════════════════════════


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _ljust(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def _cmd_list(args: argparse.Namespace) -> int:
    root: Path = args.root
    session = args.session or _latest_session(root)
    path = candidates_path(root, session)
    data = _read_candidates(path)
    print(f"候选清单：{path}（session={session}，共 {len(data)} 条）")
    if not data:
        print("（空：本场输入词均已被台账处理或没有可推荐候选）")
        return EXIT_OK
    headers = ("seq", "asset_type", "word", "count", "suggested_action", "evidence", "status")
    rows = [[str(cand.get(h, "")) for h in headers] for cand in data]
    widths = [
        max(_display_width(h), max((_display_width(row[i]) for row in rows), default=0))
        for i, h in enumerate(headers)
    ]
    header_line = "  ".join(_ljust(h, widths[i]) for i, h in enumerate(headers))
    print(header_line)
    print("-" * _display_width(header_line))
    for row in rows:
        print("  ".join(_ljust(row[i], widths[i]) for i in range(len(headers))))
    return EXIT_OK


def _apply_effective_and_record(
    res: _Resolved,
    eff: _Effective,
    edit: _BodyEdit,
    *,
    mode: str,
    root: Path,
) -> None:
    """原子生效：先改本体（已校验）→ 再 append 台账 → 回写候选状态。"""
    evidence = str(res.candidate.get("evidence", "") or "")
    full_fp = f"{eff.asset_type}:{content_fingerprint(eff.word)}"
    prior_actions = [
        record.action
        for record in read_records(ledger_path(root))
        if record.asset_type == eff.asset_type and record.fingerprint == full_fp
    ]
    if mode == "confirm" and prior_actions and prior_actions[-1] == "reject":
        print("提示：该候选曾被拒绝（台账有 reject 记录），本次 confirm 为显式恢复")

    action = "confirm" if mode == "confirm" else "edit"
    print(f"将修改 {GLOSSARY_REL}：{edit.description}")
    print(f"将追加台账（{action}）：fingerprint={full_fp} word={eff.word}")

    # ① 改本体（内部先校验再原子替换；失败抛 ApplyError ⇒ 不记账）
    _write_glossary_checked(edit.text, Path(GLOSSARY_REL))
    # ② 记账（只有本体改成功后才 append）
    semantic = edit.description if mode == "confirm" else f"{edit.description}（经 edit 改后生效）"
    record = make_record(
        asset_type=eff.asset_type,
        word=eff.word,
        action=action,
        semantic=semantic,
        evidence=evidence,
        confirmed_by=CONFIRMED_BY,
        changed_file=GLOSSARY_REL,
        fingerprint=full_fp,
    )
    append_record(ledger_path(root), record)
    # ③ 回写候选状态（展示用；失败只告警，不影响本体+台账已生效）
    try:
        cand = res.candidate
        if mode == "confirm":
            cand["status"] = "confirmed"
        else:
            new_fp = content_fingerprint(eff.word)
            new_id = f"{eff.asset_type}:{new_fp}"
            cand["asset_type"] = eff.asset_type
            cand["word"] = eff.word
            cand["fingerprint"] = new_fp
            cand["id"] = new_id
            cand["candidate_id"] = new_id
            if eff.target_word:
                cand["target_word"] = eff.target_word
            if eff.selling_class:
                cand["selling_class"] = eff.selling_class
            cand["status"] = "edited"
        _write_candidates(res.path, res.candidates)
    except OSError as exc:
        print(f"⚠️ 候选清单状态回写失败（本体与台账已生效）：{exc}", file=sys.stderr)

    verb = "已生效" if mode == "confirm" else "已修改并生效"
    print(f"✅ {verb}：{edit.description}")
    print(f"   台账 → {ledger_path(root)}")


def _cmd_apply(args: argparse.Namespace, mode: str) -> int:
    root: Path = args.root
    try:
        res = _resolve_candidate(root, getattr(args, "session", None), str(args.id))
    except _CandidateNotFound as exc:
        if mode == "confirm":
            prior = _ledger_full_id_action(root, exc.ref)
            if prior is not None:
                print(
                    f"已存在，无需改动：{exc.ref} 的台账已有 {prior} 记录（未改本体、未重复记账）"
                )
                return EXIT_OK
        raise
    cand = res.candidate
    eff = _effective_change(cand, args, mode)
    glossary_path = Path(GLOSSARY_REL)
    if not glossary_path.exists():
        raise ApplyError(f"STD-005 本体不存在：{glossary_path}")
    try:
        text = glossary_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ApplyError(f"读 STD-005 失败 {glossary_path}：{exc}") from exc

    if eff.asset_type == "term":
        edit = _op_term(text, eff.word)
    elif eff.asset_type == "asr_mapping":
        edit = _op_asr_mapping(text, eff.target_word, eff.word)
    else:  # selling_class（_IMPLEMENTED_TYPES 已拦截其他）
        edit = _op_selling_class(text, eff.word, eff.selling_class)

    if not edit.changed:
        print(f"已存在，无需改动：{edit.already_message}（未改本体、未记账）")
        return EXIT_OK

    _apply_effective_and_record(res, eff, edit, mode=mode, root=root)
    return EXIT_OK


def _cmd_reject(args: argparse.Namespace) -> int:
    root: Path = args.root
    try:
        res = _resolve_candidate(root, getattr(args, "session", None), str(args.id))
    except _CandidateNotFound as exc:
        if _ledger_full_id_action(root, exc.ref) == "reject":
            print(f"已拒绝，无需重复：{exc.ref}（未改本体、未记账）")
            return EXIT_OK
        raise
    cand = res.candidate
    asset_type = str(cand.get("asset_type", "") or "")
    if asset_type not in ASSET_TYPES:
        raise ApplyError(f"候选 asset_type 非法：{asset_type!r}")
    word = normalize_word(str(cand.get("word", "") or ""))
    if not word:
        raise ApplyError("候选词面为空，无法拒绝")
    raw_fp = str(cand.get("fingerprint", "") or "")
    full_fp = raw_fp if ":" in raw_fp else f"{asset_type}:{raw_fp or content_fingerprint(word)}"

    records = read_records(ledger_path(root))
    same = [
        record
        for record in records
        if record.asset_type == asset_type and record.fingerprint == full_fp
    ]
    if any(record.action in ("confirm", "edit") for record in same):
        raise ApplyError(
            f"候选 {full_fp} 已生效（台账有 confirm/edit 记录），reject 不改本体；"
            "如需撤销请用 `apply.py revert <id>` 记台账 + git revert 回退本体"
        )
    if any(record.action == "reject" for record in same):
        print(f"已拒绝，无需重复：{word}（未改本体、未记账）")
        return EXIT_OK

    record = make_record(
        asset_type=asset_type,
        word=word,
        action="reject",
        semantic=f"拒绝候选「{word}」，不改本体",
        evidence=str(cand.get("evidence", "") or ""),
        confirmed_by=CONFIRMED_BY,
        changed_file="",
        fingerprint=full_fp,
    )
    print(f"将拒绝候选：{word}（{full_fp}）—— 不改本体，台账追加 reject")
    append_record(ledger_path(root), record)
    try:
        cand["status"] = "rejected"
        _write_candidates(res.path, res.candidates)
    except OSError as exc:
        print(f"⚠️ 候选清单状态回写失败（台账已记录）：{exc}", file=sys.stderr)
    print(f"✅ 已拒绝：{word}（台账 → {ledger_path(root)}）")
    return EXIT_OK


def _cmd_revert(args: argparse.Namespace) -> int:
    """回退已生效变更的审计记录：只 append 台账 revert，**不改本体**（本体回退用 git revert）。"""
    root: Path = args.root
    word = ""
    try:
        res = _resolve_candidate(root, getattr(args, "session", None), str(args.id))
    except _CandidateNotFound as exc:
        # 候选清单重跑后可能已不含该词：完整 candidate_id 仍可按台账回退（同 confirm 兜底）
        if ":" not in exc.ref:
            raise
        asset_type, fp_part = exc.ref.split(":", 1)
        if asset_type not in ASSET_TYPES or not fp_part:
            raise
        full_fp = f"{asset_type}:{fp_part}"
    else:
        cand = res.candidate
        asset_type = str(cand.get("asset_type", "") or "")
        if asset_type not in ASSET_TYPES:
            raise ApplyError(f"候选 asset_type 非法：{asset_type!r}")
        word = normalize_word(str(cand.get("word", "") or ""))
        raw_fp = str(cand.get("fingerprint", "") or "")
        if ":" in raw_fp:
            full_fp = raw_fp
        elif raw_fp:
            full_fp = f"{asset_type}:{raw_fp}"
        elif word:
            full_fp = f"{asset_type}:{content_fingerprint(word)}"
        else:
            raise ApplyError("候选词面为空且无指纹，无法回退")

    records = read_records(ledger_path(root))
    same = [
        record
        for record in records
        if record.asset_type == asset_type and record.fingerprint == full_fp
    ]
    effective = [record for record in same if record.action in ("confirm", "edit")]
    if not effective:
        who = f"{word}（{full_fp}）" if word else full_fp
        raise ApplyError(f"无已生效变更可回退：{who} 在台账无 confirm/edit 记录")
    if same[-1].action == "revert":
        print(f"已回退，无需重复：{word or effective[-1].word}（{full_fp}）（未改本体、未记账）")
        return EXIT_OK

    prev = effective[-1]
    word = prev.word or word
    summary = prev.semantic.strip() or word
    ts = now_iso()
    record = make_record(
        asset_type=asset_type,
        word=word,
        action="revert",
        semantic=f"撤销变更：{summary}",
        evidence=f"revert 于 {ts}",
        confirmed_by=CONFIRMED_BY,
        changed_file=prev.changed_file or GLOSSARY_REL,
        fingerprint=full_fp,
        ts=ts,
    )
    print(f"将记台账（revert）：{word}（{full_fp}）—— 不改本体")
    append_record(ledger_path(root), record)
    print("✅ 台账已记 revert。本体回退请用 git revert（改动的 commit）")
    print(f"   台账 → {ledger_path(root)}")
    return EXIT_OK


# ══════════════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════════════


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="apply",
        description="资产迭代闭环唯一写入口（ADR-046 / ADR-047 / STD-010）",
    )
    parser.add_argument(
        "--root",
        default="data",
        type=Path,
        help="落盘根目录（默认 data；台账在 <root>/assets/ledger.jsonl）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="渲染候选清单为人类可读表格（默认最近一个 session）")
    p_list.add_argument("session", nargs="?", default=None, help="场次 ID（默认最近一个）")

    p_confirm = sub.add_parser("confirm", help="确认生效：改 STD-005 本体 + 台账 append confirm")
    p_confirm.add_argument("id", help="短序号（1）/ candidate_id（term:9f2a...）/ 词面（唯一匹配）")
    p_confirm.add_argument("--session", default=None, help="场次 ID（默认最近一个）")

    p_reject = sub.add_parser("reject", help="拒绝：不改本体 + 台账 append reject")
    p_reject.add_argument("id", help="短序号 / candidate_id / 词面")
    p_reject.add_argument("--session", default=None, help="场次 ID（默认最近一个）")

    p_edit = sub.add_parser("edit", help="改后生效：按指定字段覆盖候选再走 confirm")
    p_edit.add_argument("id", help="短序号 / candidate_id / 词面")
    p_edit.add_argument("--session", default=None, help="场次 ID（默认最近一个）")
    p_edit.add_argument("--asset-type", dest="asset_type", default=None, choices=ASSET_TYPES)
    p_edit.add_argument(
        "--word",
        default=None,
        help="覆盖词面（term=新正词；asr_mapping=错词；selling_class=目标正词）",
    )
    p_edit.add_argument(
        "--target-word",
        dest="target_word",
        default=None,
        help="asr_mapping 的正词行锚点（追加到该行 ASR 错词列）",
    )
    p_edit.add_argument(
        "--selling-class",
        dest="selling_class",
        default=None,
        help="selling_class 的新卖点分类（值域见 STD-005 SELLING_POINT_CLASSES）",
    )

    p_revert = sub.add_parser(
        "revert",
        help="回退已生效变更：只记台账 revert（不改本体，本体回退用 git revert）",
    )
    p_revert.add_argument("id", help="短序号 / candidate_id / 词面")
    p_revert.add_argument("--session", default=None, help="场次 ID（默认最近一个）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            return _cmd_list(args)
        if args.command == "confirm":
            return _cmd_apply(args, "confirm")
        if args.command == "reject":
            return _cmd_reject(args)
        if args.command == "edit":
            return _cmd_apply(args, "edit")
        if args.command == "revert":
            return _cmd_revert(args)
    except (ApplyError, LedgerError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAILED
    print(f"错误：未知子命令 {args.command!r}", file=sys.stderr)
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
