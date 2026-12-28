"""gold 四层标注读写 + 交互式标注 + CSV 批量标（ADR-051 决策 3 / ADR-054 决策 1/2）。

**真值唯一来源 = 人**：AI 可预标，但未人确认的预标不得当真值入库。本模块的交互
shell 是给人用的 CLI（STD-010 载体无关）—— 读 stdin、逐条问判、写 gold 文件；
**已标注的跳过、未标注的续标**（每标一条立即落盘 ⇒ 随时 Ctrl-C 可恢复）。
L3 词库层量大（两场 212 词）⇒ 另有 CSV 批量通道（:func:`export_items_csv` /
:func:`import_gold_csv`：导出→Excel 填写→导回）。

四层各自独立文件（``data/benchmark/<version>/gold/<session>/<layer>.json``）：

- ``L1`` 选片：``{group_id, keep, tier, top_k_pref?, annotator, annotated_at}``
  —— 输入 ``<recut>/scoring/quality_score.json`` 的 ``scores[]``
- ``L3`` 词库：``{word, decision, correct_word?, asr_wrong?, annotator, annotated_at}``
  —— 输入 ``<recut>/scoring/unmatched_words.json``
- ``L2`` 表达：``{group_id, title_usable, desc_usable, selling_usable, issues[],
  annotator, annotated_at}`` —— 输入文案产物（见 :func:`l2_copy_source`）
- ``L4`` 精剪对错：``{group_id, selling_complete, no_chitchat, no_wrong_style,
  no_overlap, verdict, annotator, annotated_at}`` —— 输入 ``<recut>/trimmed/`` 的
  精剪成片 + ``trim_report.json``（反例在 ``trimmed/_negative/``，其 gold 行
  ``group_id = 1000 + 原组号`` 避免与正片撞键）

**容错口径**：读 gold 时坏行（非 dict / 缺关键字段 / 枚举非法）跳过，不阻断；
同一 key 重复出现时后写覆盖先写（续标语义）；文件缺失 → 空列表。
"""

from __future__ import annotations

import csv
import io
import json
import re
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
    "L4_BOOL_FIELDS",
    "L4_SELLING_COMPLETE",
    "L4_VERDICTS",
    "LAYERS",
    "CsvImportResult",
    "GoldError",
    "LabelItem",
    "LabelStats",
    "build_label_items",
    "export_items_csv",
    "gold_layer_dir",
    "import_gold_csv",
    "l2_copy_source",
    "label_session",
    "load_gold",
    "parse_bool",
    "parse_correct_word",
    "parse_issues",
    "parse_l1_input",
    "parse_l3_decision",
    "parse_selling_complete",
    "parse_usable",
    "parse_verdict",
    "parse_yes_no",
    "write_gold",
]

#: 四层（顺序即文档顺序；L3 在 L2 前，L4 精剪对错追加在后，ADR-054 决策 1）
LAYERS: tuple[str, ...] = ("L1", "L3", "L2", "L4")

L1_DECISIONS: tuple[str, ...] = ("keep", "drop")
L1_TIERS: tuple[str, ...] = ("推荐", "可用", "不要")
L3_DECISIONS: tuple[str, ...] = ("收", "不收")
L2_USABLE: tuple[str, ...] = ("可用", "需改", "不可用")
L2_FIELDS: tuple[str, ...] = ("title_usable", "desc_usable", "selling_usable")
L2_ISSUE_TAGS: tuple[str, ...] = ("错字", "夸大", "与画面不符", "卖点不成立", "逻辑性")
L4_SELLING_COMPLETE: tuple[str, ...] = ("完整", "部分", "缺失")
L4_BOOL_FIELDS: tuple[str, ...] = ("no_chitchat", "no_wrong_style", "no_overlap")
L4_VERDICTS: tuple[str, ...] = ("对", "错")

#: 反例（``trimmed/_negative/``）gold 行 group_id 偏移：1000 + 原组号 ⇒ 与正片不撞键
_NEGATIVE_GROUP_OFFSET = 1000

#: L4 成片文件名：``trimmed/group07_精剪.mp4``
_L4_POSITIVE_RE = re.compile(r"^group(\d+)_精剪\.mp4$")
_L4_NEGATIVE_GROUP_RE = re.compile(r"group(\d+)")

#: CSV 列定义（display 列 + 各层标注列）
_CSV_DISPLAY_COLUMNS: dict[str, tuple[str, ...]] = {
    "L1": (
        "group_id",
        "final_score",
        "verdict",
        "duration",
        "group_range",
        "strong_hits",
        "transcript",
        "video_description",
    ),
    "L3": ("word", "count"),
    "L2": ("group_id", "title", "description", "selling", "hashtags"),
    "L4": (
        "group_id",
        "negative",
        "source_group",
        "video",
        "duration",
        "selling_points_hit",
        "parts",
    ),
}
_CSV_ANNOTATION_COLUMNS: dict[str, tuple[str, ...]] = {
    "L1": ("keep", "tier"),
    "L3": ("decision", "correct_word", "asr_wrong"),
    "L2": ("title_usable", "desc_usable", "selling_usable", "issues"),
    "L4": ("selling_complete", *L4_BOOL_FIELDS, "verdict"),
}
_CSV_COMMENTS: dict[str, str] = {
    "L1": "# keep∈keep/drop；tier∈推荐/可用/不要（keep=drop 时 tier 默认 不要）；未填=跳过",
    "L3": "# decision∈收/不收；correct_word 仅 收 时填（空=同 word）；asr_wrong∈y/n",
    "L2": (
        "# title_usable/desc_usable/selling_usable∈可用/需改/不可用；"
        "issues 逗号分隔（错字/夸大/与画面不符/卖点不成立/逻辑性）"
    ),
    "L4": (
        "# selling_complete∈完整/部分/缺失；"
        "no_chitchat/no_wrong_style/no_overlap∈y/n；verdict∈对/错"
    ),
}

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


@dataclass(frozen=True, slots=True)
class CsvImportResult:
    """一次 ``import_gold_csv`` 的结果摘要。"""

    layer: str
    session_id: str
    imported: int
    skipped_empty: int
    errors: tuple[str, ...]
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
    if layer == "L2":
        gid = row.get("group_id")
        if isinstance(gid, bool) or not isinstance(gid, int):
            return None
        return dict(row)
    # L4 精剪对错（ADR-054 决策 1/2）
    gid = row.get("group_id")
    if isinstance(gid, bool) or not isinstance(gid, int):
        return None
    if row.get("selling_complete") not in L4_SELLING_COMPLETE:
        return None
    for field in L4_BOOL_FIELDS:
        if not isinstance(row.get(field), bool):
            return None
    if row.get("verdict") not in L4_VERDICTS:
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
    desc_map = _group_descriptions(recut_dir)
    transcript_map = _group_transcripts(recut_dir)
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
            strong = " / ".join(str(w) for w in row.get("strong_hits", []) or [])
            items.append(
                LabelItem(
                    key=str(gid),
                    display=(
                        ("group_id", str(gid)),
                        ("final_score", f"{final:.2f}"),
                        ("verdict", str(row.get("verdict", ""))),
                        ("duration", f"{duration}s"),
                        ("group_range", str(row.get("group_range", ""))),
                        ("strong_hits", strong),
                        ("transcript", transcript_map.get(str(gid), "")),
                        ("video_description", desc_map.get(str(gid), "")),
                    ),
                    payload={"group_id": gid},
                )
            )
    return items, path.as_posix()


def _group_descriptions(recut_dir: Path) -> dict[str, str]:
    """读 ``scoring/group_descriptions.json`` 的画面描述，返回 ``{group_id: 描述}``。

    该文件由 ``scripts/describe_groups.py`` 生成（match 已有描述 + 逐组补全），
    供 L1 选片标注回显画面内容、辅助独立判断。
    """
    payload = _read_json_lenient(recut_dir / "scoring" / "group_descriptions.json")
    if not isinstance(payload, dict):
        return {}
    groups = payload.get("groups")
    if not isinstance(groups, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in groups.items():
        if isinstance(v, dict) and v.get("video_description"):
            out[str(k)] = str(v["video_description"])
    return out


def _group_transcripts(recut_dir: Path) -> dict[str, str]:
    """读 ``scoring/group_transcripts.json`` 的 ASR 口播原句，返回 ``{group_id: 转写}``。

    该文件由 ``scripts/extract_group_transcripts.py`` 生成（transcript.json 按
    group_range 区间对齐取句），供 L1 标注回显口播原文 —— 比 strong_hits
    更完整、不依赖词库匹配准确率。
    """
    payload = _read_json_lenient(recut_dir / "scoring" / "group_transcripts.json")
    if not isinstance(payload, dict):
        return {}
    groups = payload.get("groups")
    if not isinstance(groups, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in groups.items():
        if isinstance(v, dict) and v.get("transcript"):
            out[str(k)] = str(v["transcript"])
    return out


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


def _format_parts(parts: Any) -> str:
    """把 trim_report row 的 ``parts``（区间列表）格式化成 ``a-b | c-d``。"""
    if not isinstance(parts, list):
        return ""
    out: list[str] = []
    for part in parts:
        if not isinstance(part, (list, tuple)) or len(part) != 2:
            continue
        try:
            out.append(f"{float(part[0]):.1f}-{float(part[1]):.1f}")
        except (TypeError, ValueError):
            continue
    return " | ".join(out)


def _l4_items(recut_dir: Path) -> tuple[list[LabelItem], str]:
    """L4 精剪对错待标项：正常成片 ``trimmed/groupNN_精剪.mp4`` + 反例 ``trimmed/_negative/*.mp4``。

    - 正片：key = ``str(group_id)``，display 含成片相对路径 / 时长 / 卖点命中数 / 区间
    - 反例：文件名保留原 group 号，但 gold ``group_id = 1000 + 原组号`` 防撞键；
      display 带 ``negative=是`` 与 ``source_group``
    - 成片缺失（目录不存在 / 无 mp4）⇒ 空列表，不报错（与 L2 无 copy.json 同口径）
    """
    trimmed = recut_dir / "trimmed"
    report_path = trimmed / "trim_report.json"
    payload = _read_json_lenient(report_path)
    rows_by_group: dict[int, dict[str, Any]] = {}
    if isinstance(payload, dict) and isinstance(payload.get("rows"), list):
        for row in payload["rows"]:
            if not isinstance(row, dict):
                continue
            gid = row.get("group")
            if isinstance(gid, bool) or not isinstance(gid, int):
                continue
            rows_by_group[gid] = row
    items: list[LabelItem] = []
    if not trimmed.is_dir():
        return items, report_path.as_posix()

    positive: list[tuple[int, Path]] = []
    for path in trimmed.iterdir():
        if not path.is_file():
            continue
        match = _L4_POSITIVE_RE.match(path.name)
        if match is None:
            continue
        positive.append((int(match.group(1)), path))
    for gid, path in sorted(positive):
        row = rows_by_group.get(gid, {})
        duration = row.get("duration")
        hits = row.get("selling_points_hit")
        hit_count = len(hits) if isinstance(hits, list) else 0
        items.append(
            LabelItem(
                key=str(gid),
                display=(
                    ("group_id", str(gid)),
                    ("negative", "否"),
                    ("source_group", str(gid)),
                    ("video", path.relative_to(recut_dir).as_posix()),
                    ("duration", f"{duration}s" if duration is not None else ""),
                    ("selling_points_hit", str(hit_count)),
                    ("parts", _format_parts(row.get("parts"))),
                ),
                payload={"group_id": gid},
            )
        )

    negative_dir = trimmed / "_negative"
    if negative_dir.is_dir():
        for path in sorted(negative_dir.glob("*.mp4")):
            match = _L4_NEGATIVE_GROUP_RE.search(path.name)
            source_gid = int(match.group(1)) if match is not None else 0
            gid = _NEGATIVE_GROUP_OFFSET + source_gid
            duration_text = ""
            try:
                from liveclip.core.probe import ProbeError, probe

                duration_text = f"{probe(path).duration_seconds:.3f}s"
            except (ProbeError, OSError):
                duration_text = ""
            items.append(
                LabelItem(
                    key=str(gid),
                    display=(
                        ("group_id", str(gid)),
                        ("negative", "是"),
                        ("source_group", str(source_gid)),
                        ("video", path.relative_to(recut_dir).as_posix()),
                        ("duration", duration_text),
                        ("selling_points_hit", ""),
                        ("parts", ""),
                    ),
                    payload={"group_id": gid},
                )
            )
    return items, report_path.as_posix()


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
    if layer == "L4":
        return _l4_items(recut_dir)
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

    - ``1`` / ``2`` / ``3`` → 保留 + tier 推荐/可用/不要（**快捷**）
    - ``k1`` / ``k2`` / ``k3``（或 ``keep 1``…）→ 保留 + tier 推荐/可用/不要（兼容旧）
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
    if text in _L1_KEEP_TIER:
        return L1Answer(kind="record", keep="keep", tier=_L1_KEEP_TIER[text])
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


_SELLING_COMPLETE_MAP = {
    "1": "完整",
    "完整": "完整",
    "2": "部分",
    "部分": "部分",
    "3": "缺失",
    "缺失": "缺失",
    "": "skip",
    "s": "skip",
    "skip": "skip",
    "q": "quit",
    "quit": "quit",
}


def parse_selling_complete(line: str) -> str | None:
    """解析 L4 卖点完整度：``完整/部分/缺失`` / ``skip`` / ``quit``；未识别 → None。"""
    return _SELLING_COMPLETE_MAP.get(line.strip().lower())


_VERDICT_MAP = {
    "1": "对",
    "对": "对",
    "ok": "对",
    "2": "错",
    "错": "错",
    "ng": "错",
    "": "skip",
    "s": "skip",
    "skip": "skip",
    "q": "quit",
    "quit": "quit",
}


def parse_verdict(line: str) -> str | None:
    """解析 L4 整片判定：``对/错`` / ``skip`` / ``quit``；未识别 → None。"""
    return _VERDICT_MAP.get(line.strip().lower())


_BOOL_TEXT_MAP = {
    "y": "true",
    "yes": "true",
    "是": "true",
    "1": "true",
    "true": "true",
    "n": "false",
    "no": "false",
    "否": "false",
    "0": "false",
    "false": "false",
    "": "skip",
    "s": "skip",
    "skip": "skip",
    "q": "quit",
    "quit": "quit",
}


def parse_yes_no(line: str) -> str | None:
    """解析布尔问：``y/是/1/true`` → ``"true"``，``n/否/0/false`` → ``"false"``，
    空/``s`` → ``"skip"``，``q`` → ``"quit"``；未识别 → ``None``。"""
    return _BOOL_TEXT_MAP.get(line.strip().lower())


# ── 交互式标注 shell ────────────────────────────────────────────────────────


class _QuitRequested(Exception):
    """读入遇到 EOF（Ctrl-D）—— 当作 quit 处理（已标已落盘）。"""


def _now_iso() -> str:
    return datetime.now(_BUSINESS_TZ).isoformat(timespec="seconds")


def _fmt_fields(fields: tuple[tuple[str, str], ...]) -> str:
    return " | ".join(f"{k}={v}" for k, v in fields)


#: 交互回显里单独换行展示的长字段（其余字段走 _fmt_fields 单行）
_LONG_DISPLAY_KEYS = ("transcript", "video_description")
_LONG_DISPLAY_LABELS = {"transcript": "口播", "video_description": "画面"}


def _render_display(item: LabelItem) -> str:
    """渲染一条待标项的交互回显：短字段一行，长字段（口播/画面）单独换行。"""
    m = dict(item.display)
    short = _fmt_fields(tuple((k, v) for k, v in item.display if k not in _LONG_DISPLAY_KEYS))
    lines = [short]
    for key in _LONG_DISPLAY_KEYS:
        val = m.get(key, "")
        if val:
            lines.append(f"    {_LONG_DISPLAY_LABELS[key]}: {val}")
    return "\n".join(lines)


def _label_l1(
    reader: Callable[[str], str],
    print_fn: Callable[[str], None],
    _item: LabelItem,
) -> tuple[str, dict[str, Any] | None]:
    """问一条 L1；返回 (kind, row 片段)。"""
    while True:
        line = reader("  [1=推荐 2=可用 3=不要 d=丢弃 s=跳过 q=退出] > ")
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
    issues_line = reader("  issues（逗号分隔：错字/夸大/与画面不符/卖点不成立/逻辑性，可空）> ")
    record["issues"] = parse_issues(issues_line)
    return "record", record


_L4_FIELD_LABELS: dict[str, str] = {
    "no_chitchat": "无闲聊残留",
    "no_wrong_style": "无别款混入",
    "no_overlap": "无重叠拼接",
}


def _label_l4(
    reader: Callable[[str], str],
    print_fn: Callable[[str], None],
    item: LabelItem,
) -> tuple[str, dict[str, Any] | None]:
    """问一条 L4 精剪对错（提示成片路径供人看视频）。"""
    video = dict(item.display).get("video", "")
    if video:
        print_fn(f"  ▶ 看片：{video}")
    while True:
        line = reader("  卖点完整 [1=完整 2=部分 3=缺失 s=跳过 q=退出] > ")
        selling = parse_selling_complete(line)
        if selling is None:
            print_fn("  未识别，请重试")
            continue
        if selling in ("skip", "quit"):
            return selling, None
        break
    flags: dict[str, Any] = {}
    for field in L4_BOOL_FIELDS:
        label = _L4_FIELD_LABELS[field]
        while True:
            line = reader(f"  {label}（y=是 n=否 s=跳过 q=退出）> ")
            ans = parse_yes_no(line)
            if ans is None:
                print_fn("  未识别，请重试")
                continue
            if ans in ("skip", "quit"):
                return ans, None
            flags[field] = ans == "true"
            break
    while True:
        line = reader("  整片判定 [1=对 2=错 s=跳过 q=退出] > ")
        verdict = parse_verdict(line)
        if verdict is None:
            print_fn("  未识别，请重试")
            continue
        if verdict in ("skip", "quit"):
            return verdict, None
        break
    return "record", {"selling_complete": selling, **flags, "verdict": verdict}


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
    :param layer: ``L1`` / ``L3`` / ``L2`` / ``L4``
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
        flush(f"[{idx}/{len(pending)}] {_render_display(item)}")
        try:
            if layer == "L1":
                kind, fragment = _label_l1(reader, flush, item)
            elif layer == "L3":
                kind, fragment = _label_l3(reader, flush, item)
            elif layer == "L4":
                kind, fragment = _label_l4(reader, flush, item)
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


# ── CSV 批量标（导出→Excel 填写→导回；ADR-054）─────────────────────────────


def export_items_csv(
    version_dir: Path,
    layer: str,
    session_id: str,
    out_path: Path | str,
) -> int:
    """把本层**待标项**（build_label_items 减去已标 gold）写成 CSV，返回行数。

    - 首行是 ``#`` 注释行（枚举取值说明）；第二行是表头
    - 列 = 该层 display 列（只读参考）+ 空的标注列（人填）
    - 编码 utf-8-sig（Excel 直接打开不乱码）
    """
    _validate_layer(layer)
    items, _source = build_label_items(version_dir, layer, session_id)
    existing = load_gold(version_dir, layer, session_id)
    existing_keys = {_row_key(layer, row) for row in existing}
    pending = [it for it in items if it.key not in existing_keys]
    display_cols = _CSV_DISPLAY_COLUMNS[layer]
    annotation_cols = _CSV_ANNOTATION_COLUMNS[layer]
    out = Path(out_path)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8-sig", newline="") as fh:
            fh.write(_CSV_COMMENTS[layer] + "\n")
            writer = csv.writer(fh)
            writer.writerow([*display_cols, *annotation_cols])
            for item in pending:
                display_map = dict(item.display)
                writer.writerow(
                    [display_map.get(col, "") for col in display_cols] + [""] * len(annotation_cols)
                )
    except OSError as exc:
        raise GoldError(f"导出 CSV 失败（{out}）：{exc}") from exc
    return len(pending)


def _parse_int_cell(text: str) -> int | None:
    try:
        return int(text.strip())
    except ValueError:
        return None


def _parse_l1_csv_row(cells: dict[str, str]) -> tuple[dict[str, Any] | None, str]:
    gid = _parse_int_cell(cells.get("group_id", ""))
    if gid is None:
        return None, f"group_id 非整数（{cells.get('group_id', '')!r}）"
    keep_raw = cells.get("keep", "").strip().lower()
    keep_map = {
        "keep": "keep",
        "保留": "keep",
        "k": "keep",
        "drop": "drop",
        "丢弃": "drop",
        "d": "drop",
    }
    keep = keep_map.get(keep_raw)
    if keep is None:
        return None, f"keep 非法（{cells.get('keep', '')!r}，应为 keep/drop）"
    tier = cells.get("tier", "").strip() or ("不要" if keep == "drop" else "可用")
    if tier not in L1_TIERS:
        return None, f"tier 非法（{tier!r}，应为 {'/'.join(L1_TIERS)}）"
    return {"group_id": gid, "keep": keep, "tier": tier}, ""


def _parse_l3_csv_row(cells: dict[str, str]) -> tuple[dict[str, Any] | None, str]:
    word = cells.get("word", "").strip()
    if not word:
        return None, "word 为空"
    decision_raw = cells.get("decision", "").strip().lower()
    decision_map = {
        "收": "收",
        "收进": "收",
        "accept": "收",
        "y": "收",
        "yes": "收",
        "1": "收",
        "不收": "不收",
        "拒绝": "不收",
        "reject": "不收",
        "n": "不收",
        "no": "不收",
        "0": "不收",
    }
    decision = decision_map.get(decision_raw)
    if decision is None:
        return None, f"decision 非法（{cells.get('decision', '')!r}，应为 收/不收）"
    correct_word = cells.get("correct_word", "").strip() or word
    asr_raw = cells.get("asr_wrong", "").strip()
    if asr_raw == "":
        asr_wrong = False
    else:
        ans = parse_yes_no(asr_raw)
        if ans not in ("true", "false"):
            return None, f"asr_wrong 非法（{asr_raw!r}，应为 y/n）"
        asr_wrong = ans == "true"
    return {
        "word": word,
        "decision": decision,
        "correct_word": correct_word,
        "asr_wrong": asr_wrong,
    }, ""


def _parse_l2_csv_row(cells: dict[str, str]) -> tuple[dict[str, Any] | None, str]:
    gid = _parse_int_cell(cells.get("group_id", ""))
    if gid is None:
        return None, f"group_id 非整数（{cells.get('group_id', '')!r}）"
    row: dict[str, Any] = {"group_id": gid}
    for field in L2_FIELDS:
        usable = parse_usable(cells.get(field, ""))
        if usable not in L2_USABLE:
            return None, f"{field} 非法（{cells.get(field, '')!r}，应为 {'/'.join(L2_USABLE)}）"
        row[field] = usable
    row["issues"] = parse_issues(cells.get("issues", ""))
    return row, ""


def _parse_l4_csv_row(cells: dict[str, str]) -> tuple[dict[str, Any] | None, str]:
    gid = _parse_int_cell(cells.get("group_id", ""))
    if gid is None:
        return None, f"group_id 非整数（{cells.get('group_id', '')!r}）"
    selling = parse_selling_complete(cells.get("selling_complete", ""))
    if selling not in L4_SELLING_COMPLETE:
        return (
            None,
            f"selling_complete 非法（{cells.get('selling_complete', '')!r}，应为 完整/部分/缺失）",
        )
    row: dict[str, Any] = {"group_id": gid, "selling_complete": selling}
    for field in L4_BOOL_FIELDS:
        ans = parse_yes_no(cells.get(field, ""))
        if ans not in ("true", "false"):
            return None, f"{field} 非法（{cells.get(field, '')!r}，应为 y/n）"
        row[field] = ans == "true"
    verdict = parse_verdict(cells.get("verdict", ""))
    if verdict not in L4_VERDICTS:
        return None, f"verdict 非法（{cells.get('verdict', '')!r}，应为 对/错）"
    row["verdict"] = verdict
    return row, ""


_CSV_ROW_PARSERS: dict[str, Callable[[dict[str, str]], tuple[dict[str, Any] | None, str]]] = {
    "L1": _parse_l1_csv_row,
    "L3": _parse_l3_csv_row,
    "L2": _parse_l2_csv_row,
    "L4": _parse_l4_csv_row,
}


def import_gold_csv(
    version_dir: Path,
    layer: str,
    session_id: str,
    csv_path: Path | str,
    *,
    annotator: str = "csv",
) -> CsvImportResult:
    """读回 CSV → 逐行解析成 gold 行 → 合并进已有 gold（后写覆盖、原子写）。

    - 整行标注列全空的视为「未标」跳过（不报错）
    - 校验失败的行报行号 + 原因，**不整体阻断**（其余行照常导入）
    - 没有任何行可导入时不改 gold 文件
    """
    _validate_layer(layer)
    path = Path(csv_path)
    if not path.is_file():
        raise GoldError(f"CSV 文件不存在：{path}")
    try:
        raw_lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise GoldError(f"读 CSV 失败（{path}）：{exc}") from exc

    filtered: list[str] = []
    linenos: list[int] = []
    for lineno, line in enumerate(raw_lines, start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        filtered.append(line)
        linenos.append(lineno)
    if not filtered:
        raise GoldError(f"CSV 为空（{path}）")

    reader = csv.DictReader(io.StringIO("\n".join(filtered)))
    if reader.fieldnames is None:
        raise GoldError(f"CSV 缺表头（{path}）")
    fieldnames = [name.strip() for name in reader.fieldnames if name is not None]
    annotation_cols = _CSV_ANNOTATION_COLUMNS[layer]
    missing = [col for col in annotation_cols if col not in fieldnames]
    if missing:
        raise GoldError(f"CSV 缺标注列：{', '.join(missing)}")

    parser = _CSV_ROW_PARSERS[layer]
    ts = _now_iso()
    imported: list[dict[str, Any]] = []
    errors: list[str] = []
    skipped_empty = 0
    for idx, raw_row in enumerate(reader):
        lineno = linenos[idx + 1] if idx + 1 < len(linenos) else (linenos[-1] + 1 + idx)
        cells = {
            (key.strip() if isinstance(key, str) else ""): (val or "").strip()
            for key, val in raw_row.items()
            if key is not None
        }
        if all(not cells.get(col, "") for col in annotation_cols):
            skipped_empty += 1
            continue
        row, reason = parser(cells)
        if row is None:
            errors.append(f"第 {lineno} 行：{reason}")
            continue
        row["annotator"] = annotator
        row["annotated_at"] = ts
        normalized = _normalize_row(layer, row)
        if normalized is None:
            errors.append(f"第 {lineno} 行：gold 行校验失败（字段不合 schema）")
            continue
        imported.append(normalized)

    labels_path = gold_layer_dir(version_dir, session_id) / f"{layer}.json"
    if imported:
        existing = load_gold(version_dir, layer, session_id)
        merged: dict[str, dict[str, Any]] = {_row_key(layer, r): r for r in existing}
        for row in imported:
            merged[_row_key(layer, row)] = row
        labels_path = write_gold(version_dir, layer, list(merged.values()), session_id)
    return CsvImportResult(
        layer=layer,
        session_id=session_id,
        imported=len(imported),
        skipped_empty=skipped_empty,
        errors=tuple(errors),
        labels_path=labels_path.as_posix(),
    )
