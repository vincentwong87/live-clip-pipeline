#!/usr/bin/env python
"""记录人工审核结论（append-only）。

用法::

    uv run python scripts/record_review.py \
        --log data/reviews.jsonl \
        --clip data/pending/A001.mp4 \
        --approved \
        --note "封面好，字幕对齐"

退出码：
- 0 = 记录成功
- 1 = 幂等命中（同款号+同 hash 已有结论，未改写）
- 2 = 参数/IO 错误

红线（spec §4.1）：审核结论必须单独落盘、append-only。
「数据不备份」的红线覆盖不到人的判断 —— 目录被误删或重跑覆盖，结论就没了。
所以这个脚本**只追加不覆盖**，同键重复写入时保留最早那条。
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from liveclip.audit import ReviewDecision, ReviewLog, file_sha256


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="记录人工审核结论")
    parser.add_argument("--log", required=True, type=Path, help="审核日志 JSONL 路径")
    parser.add_argument("--clip", required=True, type=Path, help="成片文件路径（用于计算 hash）")
    parser.add_argument(
        "--approved",
        action="store_true",
        help="通过审核；不指定则记为驳回",
    )
    parser.add_argument("--note", default="", help="备注")
    parser.add_argument(
        "--style-code",
        default=None,
        help="款号；默认取成片文件名（去扩展名）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if not args.clip.exists():
        print(f"[error] 成片不存在: {args.clip}", file=sys.stderr)
        return 2

    style_code = args.style_code or args.clip.stem

    try:
        digest = file_sha256(args.clip)
    except OSError as exc:
        print(f"[error] 计算 hash 失败: {exc}", file=sys.stderr)
        return 2

    log = ReviewLog.load(args.log)
    decision = ReviewDecision(
        style_code=style_code,
        clip_sha256=digest,
        approved=args.approved,
        note=args.note,
        decided_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )

    if not log.append(decision):
        print(f"[skip] 款 {style_code} (hash {digest[:12]}…) 已有审核结论，未改写")
        return 1

    log.save(args.log)
    verdict = "通过" if decision.approved else "驳回"
    print(f"[ok] 款 {style_code} 审核结论: {verdict}  hash={digest[:12]}…")
    print(f"     已追加到 {args.log}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
