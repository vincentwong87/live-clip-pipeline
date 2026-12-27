"""gold 三层标注读写 + 交互式标注（ADR-051 决策 3）。

**真值唯一来源 = 人**：AI 可预标，但未人确认的预标不得当真值入库。本模块的交互
shell 是给人用的 CLI（STD-010 载体无关）—— 读 stdin、逐条问判、写 gold 文件；
**已标注的跳过、未标注的续标**（每标一条立即落盘 ⇒ 随时 Ctrl-C 可恢复）。

三层各自独立文件（``data/benchmark/<version>/gold/<session>/<layer>.json``）：

- ``L1`` 选片：``{group_id, keep, tier, top_k_pref?, annotator, annotated_at}``
  —— 输入 ``<recut>/scoring/quality_score.json`` 的 ``scores[]``
- ``L3`` 词库：``{word, decision, correct_word?, asr_wrong?, annotator, annotated_at}``
  —— 输入 ``<recut>/scoring/unmatched_words.json``
- ``L2`` 表达：``{group_id, title_usable, desc_usable, selling_usable, issues[],
  annotator, annotated_at}`` —— 输入文案产物（见 :func:`l2_copy_source`）

**容错口径**：读 gold 时坏行（非 dict / 缺关键字段 / 枚举非法）跳过，不阻断；
同一 key 重复出现时后写覆盖先写（续标语义）；文件缺失 → 空列表。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

__all__ = [
    "L1_DECISIONS",
    "L1_TIERS",
    "L2_FIELDS",
    "L2_ISSUE_TAGS",
    "L2_USABLE",
    "L3_DECISIONS",
    "LAYERS",
    "GoldError",
    "LabelItem",
    "LabelStats",
    "build_label_items",
    "gold_layer_dir",
    "l2_copy_source",
    "label_session",
    "load_gold",
    "parse_bool",
    "parse_correct_word",
    "parse_issues",
    "parse_l1_input",
    "parse_l3_decision",
    "parse_usable",
    "write_gold",
]

#: 三层（顺序即文档顺序；L3 在 L2 前，与口径表一致）
LAYERS: tuple[str, ...] = ("L1", "L3", "L2")

L1_DECISIONS: tuple[str, ...] = ("keep", "drop")
L1_TIERS: tuple[str, ...] = ("推荐", "可用", "不要")
L3_DECISIONS: tuple[str, ...] = ("收", "不收")
L2_USABLE: tuple[str, ...] = ("可用", "需改", "不可用")
L2_FIELDS: tuple[str, ...] = ("title_usable", "desc_usable", "selling_usable")
L2_ISSUE_TAGS: tuple[str, ...] = ("错字", "夸大", "与画面不符", "卖点不成立")

_BUSINESS_TZ = timezone(timedelta(hours=8))


class GoldError(ValueError):
    """gold 读写 / 标注参数错误。"""


@dataclass(frozen=True, slots=True)
class LabelItem:
    """一条待标项。

    :param key: gold 行的唯一键（L1/L2 = ``str(group_id)``；L3 = ``word``）
    :param display: 人读展示字段（有序 ``(标签, 值)``）
    :param payload: 写 gold 行时回填的固定字段（如 ``group_id`` / ``word``）
    """

    key: str
    display: tuple[tuple[str, str], ...]
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class LabelStats:
    """一次 ``label_session`` 的结果摘要。"""

    layer: str
    session_id: str
    total_items: int
    already_labeled: int
    newly_labeled: int
    skipped: int
    source: str | None
    labels_path: str


def _validate_layer(layer: str) -> str:
    if layer not in LAYERS:
        raise GoldError(f"未知标注层 {layer!r}（仅支持 {'/'.join(LAYERS)}）")
    return layer


def gold_layer_dir(version_dir: Path, session_id: str) -> Path:
    """某场次在某版本下的 gold 目录：``<version_dir>/gold/<session_id>/``。"""
    return version_dir / "gold" / session_id


# ── gold 读写 ────────────────────────────────────────────────────────────────


def _normalize_row(layer: str, row: Any) -> dict[str, Any] | None:
    """校验一条 gold 行；不合规返回 ``None``（坏行容错，跳过）。"""
    if not isinstance(row, dict):
        return None
    if layer == "L1":
        gid = row.get("group_id")
        if isinstance(gid, bool) or not isinstance(gid, int):
            return None
        if row.get("keep") not in L1_DECISIONS:
            return None
        return dict(row)
    if layer == "L3":
        word = row.get("word")
        if not isinstance(word, str) or not word.strip():
            return None
        if row.get("decision") in ("收", "收进", "accept"):
            row = {**row, "decision": "收"}
        elif row.get("decision") in ("不收", "拒绝", "reject"):
            row = {**row, "decision": "不收"}
        else:
            return None
        return dict(row)
    # L2
    gid = row.get("group_id")
    if isinstance(gid, bool) or not isinstance(gid, int):
        return None
    return dict(row)


def _row_key(layer: str, row: dict[str, Any]) -> str:
    if layer == "L3":
        return str(row["word"]).strip()
    return str(row["group_id"])


def _resolve_read_paths(version_dir: Path, layer: str, session_id: str | None) -> list[Path]:
    if session_id is not None:
        return [gold_layer_dir(version_dir, session_id) / f"{layer}.json"]
    gold_root = version_dir / "gold"
    if gold_root.is_dir():
        return sorted(p for p in gold_root.glob(f"*/{layer}.json") if p.is_file())
    direct = version_dir / f"{layer}.json"
    if direct.is_file():
        return [direct]
    return []


def load_gold(
    version_dir: Path,
    layer: str,
    session_id: str | None = None,
) -> list[dict[str, Any]]:
    """读某层 gold 行（JSON 数组）。

    :param version_dir: benchmark 版本目录（如 ``data/benchmark/v1``）；也兼容直接传
        某场的 gold 目录（如 ``data/benchmark/v1/gold/<session>``）
    :param layer: ``L1`` / ``L3`` / ``L2``
    :param session_id: 场次 ID；``None`` ⇒ 聚合该版本下全部场次（或直接目录）
    :raises GoldError: layer 非法
    """
    _validate_layer(layer)
    merged: dict[str, dict[str, Any]] = {}
    for path in _resolve_read_paths(version_dir, layer, session_id):
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, list):
            continue
        for raw in payload:
            row = _normalize_row(layer, raw)
            if row is None:
                continue
            merged[_row_key(layer, row)] = row  # 后写覆盖先写
    return list(merged.values())


def write_gold(
    version_dir: Path,
    layer: str,
    rows: list[dict[str, Any]],
    session_id: str | None = None,
) -> Path:
    """写某层 gold 行（原子替换：先写 ``.tmp`` 再 replace）。

    :param version_dir: benchmark 版本目录；也兼容直接传某场的 gold 目录
    :param session_id: 场次 ID；版本目录下有多个场次时必须显式给出
    :raises GoldError: layer 非法 / 版本目录下多场次未给 session_id / 写入失败
    """
    _validate_layer(layer)
    if session_id is not None:
        path = gold_layer_dir(version_dir, session_id) / f"{layer}.json"
    else:
        gold_root = version_dir / "gold"
        if gold_root.is_dir():
            dirs = sorted(p for p in gold_root.iterdir() if p.is_dir())
            if not dirs:
                raise GoldError(f"{gold_root} 下没有场次目录，无法定位 {layer}.json")
            if len(dirs) > 1:
                raise GoldError(
                    f"{gold_root} 下有 {len(dirs)} 个场次目录，写 gold 必须显式传 session_id"
                )
            path = dirs[0] / f"{layer}.json"
        else:
            path = version_dir / f"{layer}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps(rows, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError as exc:
        raise GoldError(f"写 gold 失败（{path}）：{exc}") from exc
    return path


# ── 输入产物读取（只读生产目录）────────────────────────────────────────────


def _read_json_lenient(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def l2_copy_source(session_dir: Path, recut_dir: Path) -> Path | None:
    """L2 文案产物来源（依次探测）：

    1. ``<recut>/match/copy.json``
    2. ``<recut>/copy.json``
    3. ``<session>/segments/copy.json``（生产真实落点，subcopy 写这里）
    """
    candidates = (
        recut_dir / "match" / "copy.json",
        recut_dir / "copy.json",
        session_dir / "segments" / "copy.json",
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


def _l1_items(recut_dir: Path) -> tuple[list[LabelItem], str]:
    path = recut_dir / "scoring" / "quality_score.json"
    payload = _read_json_lenient(path)
    rows = payload.get("scores") if isinstance(payload, dict) else None
    items: list[LabelItem] = []
    if isinstance(rows, list):
        scored: list[tuple[float, int, dict[str, Any]]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            gid = row.get("group_id")
            if isinstance(gid, bool) or not isinstance(gid, int):
                continue
            try:
                final = float(row.get("final_score", row.get("quality_score", 0.0)) or 0.0)
            except (TypeError, ValueError):
                final = 0.0
            scored.append((final, gid, row))
        scored.sort(key=lambda t: (-t[0], t[1]))
        for final, gid, row in scored:
            duration = row.get("duration", row.get("dense_estimate_seconds", ""))
            items.append(
                LabelItem(
                    key=str(gid),
                    display=(
                        ("group_id", str(gid)),
                        ("final_score", f"{final:.2f}"),
                        ("verdict", str(row.get("verdict", ""))),
                        ("duration", f"{duration}s"),
                        ("group_range", str(row.get("group_range", ""))),
                    ),
                    payload={"group_id": gid},
                )
            )
    return items, path.as_posix()


def _l3_items(recut_dir: Path) -> tuple[list[LabelItem], str]:
    path = recut_dir / "scoring" / "unmatched_words.json"
    payload = _read_json_lenient(path)
    items: list[LabelItem] = []
    seen: set[str] = set()
    if isinstance(payload, list):
        for row in payload:
            word = row.get("word") if isinstance(row, dict) else row
            if not isinstance(word, str):
                continue
            word = word.strip()
            if not word or word in seen:
                continue
            seen.add(word)
            count = row.get("count", "") if isinstance(row, dict) else ""
            items.append(
                LabelItem(
                    key=word,
                    display=(("word", word), ("count", str(count))),
                    payload={"word": word},
                )
            )
    return items, path.as_posix()


def _l2_items(session_dir: Path, recut_dir: Path) -> tuple[list[LabelItem], str | None]:
    path = l2_copy_source(session_dir, recut_dir)
    if path is None:
        return [], None
    payload = _read_json_lenient(path)
    rows: list[Any] = []
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        for key in ("groups", "copies", "items"):
            val = payload.get(key)
            if isinstance(val, list):
                rows = val
                break
    items: list[LabelItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_gid = row.get("style_index", row.get("group_id"))
        if isinstance(raw_gid, bool) or raw_gid is None:
            continue
        try:
            gid = int(raw_gid)
        except (TypeError, ValueError):
            continue
        title = str(row.get("title", "") or "")
        description = str(row.get("description", "") or "")
        selling: list[str] = []
        raw_sp = row.get("selling_points")
        if isinstance(raw_sp, list):
            selling = [str(x) for x in raw_sp if str(x).strip()]
        else:
            basis = row.get("basis")
            if isinstance(basis, list):
                for b in basis:
                    if isinstance(b, dict) and b.get("claim"):
                        selling.append(str(b["claim"]))
        items.append(
            LabelItem(
                key=str(gid),
                display=(
                    ("group_id", str(gid)),
                    ("title", title),
                    ("description", description),
                    ("selling", " / ".join(selling[:3])),
                    ("hashtags", ",".join(str(h) for h in (row.get("hashtags") or []))),
                ),
                payload={"group_id": gid},
            )
        )
    return items, path.as_posix()


def build_label_items(
    version_dir: Path,
    layer: str,
    session_id: str,
) -> tuple[list[LabelItem], str | None]:
    """按层从生产产物构建待标清单（**只读**）。

    返回 ``(items, source)``：``source`` 为实际（或期望的）输入产物路径字符串。
    """
    _validate_layer(layer)
    root = version_dir.parent.parent
    session_dir = root / "sessions" / session_id
    recut_dir = root / "recut" / session_id
    if layer == "L1":
        return _l1_items(recut_dir)
    if layer == "L3":
        return _l3_items(recut_dir)
    return _l2_items(session_dir, recut_dir)


# ── 答案解析（纯函数，可单测）──────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class L1Answer:
    """L1 一次输入的解析结果。``kind`` ∈ record/skip/quit。"""

    kind: str
    keep: str = ""
    tier: str = ""


_L1_KEEP_TIER = {"1": "推荐", "2": "可用", "3": "不要"}


def parse_l1_input(line: str) -> L1Answer | None:
    """解析 L1 单行输入。

    - ``k1`` / ``k2`` / ``k3``（或 ``keep 1``…）→ 保留 + tier 推荐/可用/不要
    - ``k`` / ``keep`` → 保留 + tier 默认可用
    - ``d`` / ``drop`` → 丢弃（tier=不要）
    - ``s`` / ``skip`` / 空行 → 跳过（不写 gold）
    - ``q`` / ``quit`` → 退出（已标已落盘）
    - 其它 → ``None``（未识别）
    """
    text = line.strip().lower()
    if text in ("", "s", "skip"):
        return L1Answer(kind="skip")
    if text in ("q", "quit", "exit"):
        return L1Answer(kind="quit")
    if text in ("d", "drop"):
        return L1Answer(kind="record", keep="drop", tier="不要")
    if text in ("k", "keep"):
        return L1Answer(kind="record", keep="keep", tier="可用")
    if text.startswith("keep"):
        rest = text[4:].strip()
        if rest in _L1_KEEP_TIER:
            return L1Answer(kind="record", keep="keep", tier=_L1_KEEP_TIER[rest])
        return None
    if text.startswith("k") and len(text) == 2 and text[1] in _L1_KEEP_TIER:
        return L1Answer(kind="record", keep="keep", tier=_L1_KEEP_TIER[text[1]])
    return None


def parse_l3_decision(line: str) -> str | None:
    """解析 L3 取舍：``收`` / ``不收`` / ``skip`` / ``quit``；未识别 → ``None``。"""
    text = line.strip().lower()
    if text in ("", "s", "skip"):
        return "skip"
    if text in ("q", "quit", "exit"):
        return "quit"
    if text in ("y", "yes", "收", "1"):
        return "收"
    if text in ("n", "no", "不收", "0"):
        return "不收"
    return None


def parse_correct_word(line: str, word: str) -> str:
    """解析正词：空行 ⇒ 沿用原词。"""
    text = line.strip()
    return text if text else word


def parse_bool(line: str) -> bool:
    """解析是否（y/yes/是/1 → True；其它 → False）。"""
    return line.strip().lower() in ("y", "yes", "是", "1")


_USABLE_MAP = {
    "1": "可用",
    "可用": "可用",
    "2": "需改",
    "需改": "需改",
    "3": "不可用",
    "不可用": "不可用",
    "": "skip",
    "s": "skip",
    "skip": "skip",
    "q": "quit",
    "quit": "quit",
}


def parse_usable(line: str) -> str | None:
    """解析 L2 可用档：``可用`` / ``需改`` / ``不可用`` / ``skip`` / ``quit``；未识别 → None。"""
    return _USABLE_MAP.get(line.strip().lower())


def parse_issues(line: str) -> list[str]:
    """解析 L2 issues：按逗号/顿号/分号/空格拆开；空 → 空列表。"""
    text = line.strip()
    if not text:
        return []
    for sep in ("，", ",", "、", ";", "；"):
        text = text.replace(sep, " ")
    return [tok for tok in text.split() if tok]


# ── 交互式标注 shell ────────────────────────────────────────────────────────


class _QuitRequested(Exception):
    """读入遇到 EOF（Ctrl-D）—— 当作 quit 处理（已标已落盘）。"""


def _now_iso() -> str:
    return datetime.now(_BUSINESS_TZ).isoformat(timespec="seconds")


def _fmt_fields(fields: tuple[tuple[str, str], ...]) -> str:
    return " | ".join(f"{k}={v}" for k, v in fields)


def _label_l1(
    reader: Callable[[str], str],
    print_fn: Callable[[str], None],
    _item: LabelItem,
) -> tuple[str, dict[str, Any] | None]:
    """问一条 L1；返回 (kind, row 片段)。"""
    while True:
        line = reader("  [k1=保留·推荐 k2=保留·可用 k3=保留·不要 d=丢弃 s=跳过 q=退出] > ")
        ans = parse_l1_input(line)
        if ans is None:
            print_fn("  未识别，请重试")
            continue
        if ans.kind == "record":
            return "record", {"keep": ans.keep, "tier": ans.tier}
        if ans.kind == "quit":
            return "quit", None
        return "skip", None


def _label_l3(
    reader: Callable[[str], str],
    print_fn: Callable[[str], None],
    item: LabelItem,
) -> tuple[str, dict[str, Any] | None]:
    word = str(item.payload["word"])
    while True:
        line = reader("  [y=收 n=不收 s=跳过 q=退出] > ")
        decision = parse_l3_decision(line)
        if decision is None:
            print_fn("  未识别，请重试")
            continue
        if decision == "skip":
            return "skip", None
        if decision == "quit":
            return "quit", None
        if decision == "收":
            correct = parse_correct_word(reader(f"  正词（回车=同 word「{word}」）> "), word)
            asr_wrong = parse_bool(reader("  是 ASR 错字吗？（y/N）> "))
            return "record", {
                "decision": "收",
                "correct_word": correct,
                "asr_wrong": asr_wrong,
            }
        asr_wrong = parse_bool(reader("  是 ASR 错字吗？（y/N）> "))
        return "record", {"decision": "不收", "asr_wrong": asr_wrong}


def _label_l2(
    reader: Callable[[str], str],
    print_fn: Callable[[str], None],
    _item: LabelItem,
) -> tuple[str, dict[str, Any] | None]:
    record: dict[str, Any] = {}
    prompts = (
        ("title_usable", "标题可用性 [1=可用 2=需改 3=不可用 s=跳过 q=退出] > "),
        ("desc_usable", "描述可用性 [1/2/3/s/q] > "),
        ("selling_usable", "卖点可用性 [1/2/3/s/q] > "),
    )
    for field, prompt in prompts:
        while True:
            line = reader("  " + prompt)
            val = parse_usable(line)
            if val is None:
                print_fn("  未识别，请重试")
                continue
            if val in ("skip", "quit"):
                return val, None
            record[field] = val
            break
    issues_line = reader("  issues（逗号分隔：错字/夸大/与画面不符/卖点不成立，可空）> ")
    record["issues"] = parse_issues(issues_line)
    return "record", record


def label_session(
    version_dir: Path,
    layer: str,
    session_id: str,
    *,
    annotator: str = "cli",
    input_fn: Callable[[str], str] | None = None,
    print_fn: Callable[[str], None] | None = None,
) -> LabelStats:
    """交互式标注一场一层的 gold（**可中断续标**：每标一条立即落盘）。

    :param version_dir: benchmark 版本目录（如 ``data/benchmark/v1``）
    :param layer: ``L1`` / ``L3`` / ``L2``
    :param session_id: 场次 ID
    :param annotator: 标注人标识（写入每行 ``annotator``）
    :param input_fn: 读输入（默认 builtin ``input``；单测注入桩）
    :param print_fn: 打印（默认 builtin ``print``；单测注入桩）
    :raises GoldError: layer 非法
    """
    _validate_layer(layer)
    raw_reader: Callable[[str], str] = input if input_fn is None else input_fn

    def reader(prompt: str) -> str:
        try:
            return raw_reader(prompt)
        except EOFError as exc:
            raise _QuitRequested from exc

    flush: Callable[[str], None] = print if print_fn is None else print_fn

    items, source = build_label_items(version_dir, layer, session_id)
    labels_path = gold_layer_dir(version_dir, session_id) / f"{layer}.json"
    existing = load_gold(version_dir, layer, session_id)
    existing_keys = {_row_key(layer, row) for row in existing}
    pending = [it for it in items if it.key not in existing_keys]
    already = len(items) - len(pending)

    if not items:
        flush(f"[{layer}] 无可标注项（输入缺失或为空：{source or '未找到文案产物'}）")
        return LabelStats(
            layer=layer,
            session_id=session_id,
            total_items=0,
            already_labeled=0,
            newly_labeled=0,
            skipped=0,
            source=source,
            labels_path=labels_path.as_posix(),
        )

    flush(f"[{layer}] {session_id}：共 {len(items)} 项，已标 {already}，待标 {len(pending)}")

    rows = list(existing)
    skipped = 0
    newly = 0
    quit_now = False
    for idx, item in enumerate(pending, start=1):
        flush(f"[{idx}/{len(pending)}] {_fmt_fields(item.display)}")
        try:
            if layer == "L1":
                kind, fragment = _label_l1(reader, flush, item)
            elif layer == "L3":
                kind, fragment = _label_l3(reader, flush, item)
            else:
                kind, fragment = _label_l2(reader, flush, item)
        except _QuitRequested:
            quit_now = True
            break
        if kind == "quit":
            quit_now = True
            break
        if kind == "skip" or fragment is None:
            skipped += 1
            continue
        row: dict[str, Any] = {**item.payload, **fragment}
        row["annotator"] = annotator
        row["annotated_at"] = _now_iso()
        rows = [r for r in rows if _row_key(layer, r) != item.key]
        rows.append(row)
        write_gold(version_dir, layer, rows, session_id)
        newly += 1

    tail = "（提前退出，已标已落盘）" if quit_now else ""
    flush(
        f"[{layer}] 完成：新标 {newly}，跳过 {skipped}，已标 {already}{tail} "
        f"→ {labels_path.as_posix()}"
    )
    return LabelStats(
        layer=layer,
        session_id=session_id,
        total_items=len(items),
        already_labeled=already,
        newly_labeled=newly,
        skipped=skipped,
        source=source,
        labels_path=labels_path.as_posix(),
    )
