"""候选收集器 —— 聚合收集产物 + 指纹去重 + 补 candidate_id/短序号（ADR-047 决策 7）。

**零 LLM、纯本地**。首期输入源只聚合一处：
``<root>/work/<unit_id>/recut/scoring/unmatched_words.json``
（ADR-060 生命周期分层；``[{"word": "...", "count": N}]``，scoring 已按 count 降序）。

产出：``<root>/assets/candidates/<key>/candidates.json``（人机可读清单）。
``key`` 取平台原始 ID（``tt_<sid>`` 去前缀 → ``<sid>``，与迁移前既有资产目录同名）。

去重规则：
- 本场 candidates 内去重（同一归一化词只一条，count 累加）；
- 跨场去重：查台账，fingerprint 已有 confirm / reject / edit 记录 ⇒ 跳过不推荐。

独立 CLI（STD-010 执行载体无关，不依赖任何 AI 对话界面）::

    python -m liveclip.assets.collector --session <id> [--root data]
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from liveclip.assets.ledger import (
    LedgerError,
    content_fingerprint,
    is_processed,
    ledger_path,
    normalize_word,
    read_records,
)
from liveclip.core.errors import EXIT_FAILED, EXIT_OK

__all__ = [
    "CollectorError",
    "CollectorResult",
    "candidates_path",
    "collect_candidates",
    "main",
    "scoring_unmatched_path",
]

#: 首期资产类型（scoring 未命中词 = 候选新术语）
_DEFAULT_ASSET_TYPE = "term"


class CollectorError(RuntimeError):
    """收集失败（缺输入源 / 输入格式非法）。"""


@dataclass(frozen=True, slots=True)
class CollectorResult:
    session_id: str
    candidates_path: Path
    total_input: int
    emitted: int
    skipped_processed: int
    skipped_duplicate: int
    candidates: tuple[dict[str, Any], ...]


def _asset_key(session_id: str) -> str:
    """资产目录 key：带平台前缀的 unit_id 去前缀，保持与既有 assets/candidates 同名。"""
    from liveclip.core.workspace import parse_unit_id

    return parse_unit_id(session_id)[1]


def candidates_path(root: Path, session_id: str) -> Path:
    """候选清单落点：``<root>/assets/candidates/<key>/candidates.json``。"""
    return root / "assets" / "candidates" / _asset_key(session_id) / "candidates.json"


def scoring_unmatched_path(root: Path, session_id: str) -> Path:
    """首期输入源：``<root>/work/<unit_id>/recut/scoring/unmatched_words.json``。"""
    from liveclip.core.workspace import Workspace, resolve_unit_id

    unit = resolve_unit_id(session_id)
    return (
        Workspace(root=root, session_id=unit).work_dir
        / "recut"
        / "scoring"
        / "unmatched_words.json"
    )


def collect_candidates(root: Path, session_id: str) -> CollectorResult:
    """聚合本场未命中词 → 指纹去重 → 落 ``candidates.json``（零 LLM）。

    :raises CollectorError: 输入 ``unmatched_words.json`` 不存在 / 格式非法
    :raises LedgerError: 台账损坏
    """
    source = scoring_unmatched_path(root, session_id)
    if not source.exists():
        raise CollectorError(f"无收集产物：缺少 {source}（请先跑 scoring 步骤）")
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CollectorError(f"读取收集产物失败 {source}：{exc}") from exc
    if not isinstance(raw, list):
        raise CollectorError(f"收集产物根节点必须是数组：{source}")

    records = read_records(ledger_path(root))

    # 本场去重（按归一化词合并 count，保持输入顺序 = count 降序）
    merged: dict[str, dict[str, Any]] = {}
    total_input = 0
    for item in raw:
        if not isinstance(item, dict):
            continue
        total_input += 1
        word = normalize_word(str(item.get("word", "") or ""))
        if not word:
            continue
        try:
            count = int(item.get("count", 0) or 0)
        except (TypeError, ValueError):
            count = 0
        fp = content_fingerprint(word)
        bucket = merged.get(fp)
        if bucket is None:
            merged[fp] = {"word": word, "count": count}
        else:
            bucket["count"] = int(bucket["count"]) + count

    candidates: list[dict[str, Any]] = []
    skipped_processed = 0
    # 本场重复合并数 = 原始条数 − 唯一词条数
    skipped_duplicate = total_input - len(merged)

    for fp, bucket in merged.items():
        word = str(bucket["word"])
        count = int(bucket["count"])
        asset_type = _DEFAULT_ASSET_TYPE
        if is_processed(records, asset_type, fp):
            skipped_processed += 1
            continue
        candidate_id = f"{asset_type}:{fp}"
        seq = len(candidates) + 1
        candidates.append(
            {
                "id": candidate_id,
                "candidate_id": candidate_id,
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
        )

    out = candidates_path(root, session_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(candidates, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out)

    return CollectorResult(
        session_id=session_id,
        candidates_path=out,
        total_input=total_input,
        emitted=len(candidates),
        skipped_processed=skipped_processed,
        skipped_duplicate=skipped_duplicate,
        candidates=tuple(candidates),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m liveclip.assets.collector",
        description="候选收集器：聚合 scoring 未命中词 → candidates.json（零 LLM）",
    )
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--session", required=True, help="场次 ID（如 7719888801599179541）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = collect_candidates(args.root, args.session)
    except (CollectorError, LedgerError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAILED
    print(f"候选清单 → {result.candidates_path}")
    print(
        f"输入未命中词 {result.total_input} 条 → 产出候选 {result.emitted} 条"
        f"（台账已处理跳过 {result.skipped_processed}、本场重复合并 {result.skipped_duplicate}）"
    )
    for cand in result.candidates[:10]:
        print(
            f"  [{cand['seq']:>3}] {cand['asset_type']:<12} {cand['word']}（count={cand['count']}）"
        )
    if len(result.candidates) > 10:
        print(f"  … 其余 {len(result.candidates) - 10} 条见清单")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
