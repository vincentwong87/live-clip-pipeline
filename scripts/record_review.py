#!/usr/bin/env python
"""记录人工审核结论（append-only）。

用法::

    uv run python scripts/record_review.py \
        --log data/reviews.jsonl \
        --clip data/pending/A001.mp4 \
        --approved \
        --note "封面好，字幕对齐"

退出码：
- 0 = 记录成功（含**追加更正记录**）
- 1 = （不再使用）—— 早期版本「幂等命中返回 1」，现同键照常追加
- 2 = 参数/IO 错误

红线（spec §4.1）：审核结论必须单独落盘、append-only。
「数据不备份」的红线覆盖不到人的判断 —— 目录被误删或重跑覆盖，结论就没了。
所以这个脚本**只追加不覆盖**。

⚠️ **D-4（2026-12-09）**：同键**不再拒绝写入** —— 记错时**追加一条
带 ``corrects`` 的更正记录**，旧记录一个字节都不动（spec §2.7）。
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from liveclip.audit import ReviewDecision, ReviewLog
from liveclip.core.hashing import file_sha256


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

    # ⚠️ **D-4**：同键已存在时**不拒绝** —— 追加一条带 ``corrects`` 的更正记录。
    # 旧记录保持原样（append-only，spec §3.5）。
    existing = log.get(style_code, digest)
    if existing is not None:
        decision = ReviewDecision(
            style_code=style_code,
            clip_sha256=digest,
            approved=args.approved,
            note=args.note,
            decided_at=decision.decided_at,
            corrects=_corrects_ref(existing),
        )
        old_verdict = "通过" if existing.approved else "驳回"
        print(
            f"[correct] 款 {style_code} (hash {digest[:12]}…) 已有结论：{old_verdict}"
            f"（{existing.decided_at}）"
        )
        print(
            f"          这是对上述结论的**更正** —— 新结论："
            f"{'通过' if decision.approved else '驳回'}"
        )

    is_first = log.append(decision)
    log.save(args.log)

    verdict = "通过" if decision.approved else "驳回"
    if is_first:
        print(f"[ok] 款 {style_code} 审核结论: {verdict}  hash={digest[:12]}…")
    else:
        print(f"[ok] 款 {style_code} 已追加更正记录: {verdict}  hash={digest[:12]}…")
    print(f"     已追加到 {args.log}（append-only，旧记录未改写）")
    return 0


def _corrects_ref(decision: ReviewDecision) -> str:
    """更正指向 —— 标识被更正的那条旧记录。

    用「决定时间 + 内容指纹」而不是纯序号 ——
    **序号会漂移**（日志被人工追加过就变了），时间戳 + hash 才是稳定标识。

    ⚠️ **加内容指纹的原因**：同一秒内追加的两条记录 ``decided_at`` 相同
    （秒级精度），单靠时间戳 + 成片 hash 无法区分是哪一条被更正 ⇒
    指纹里带上「结论 + 备注」，保证指向唯一。
    """
    import hashlib

    fingerprint = hashlib.sha256(
        f"{decision.decided_at}|{decision.approved}|{decision.note}".encode()
    ).hexdigest()[:8]
    return f"{decision.decided_at}#{decision.clip_sha256[:12]}#{fingerprint}"


if __name__ == "__main__":
    raise SystemExit(main())
