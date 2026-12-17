#!/usr/bin/env python
"""记录平台侧删除（append-only）—— **D-3**。

用法::

    uv run python scripts/record_deletion.py \
        --ledger data/ledger/deleted.jsonl \
        --clip data/sessions/20261207/clips/_packaged/20261207@1153.000.mp4 \
        --style-code 101-25C23 \
        --account my_account \
        --reason "文案有错，字幕烧错词"

退出码：
- 0 = 记录成功
- 2 = 参数/IO 错误

**为什么必须有这个**（spec §2.7 D-3 / §3.6）：
删除是**唯一发生在流水线之外**的纠错动作 —— 用户在 TikTok 后台手工删掉
不合格的成片，流水线这边不留痕就会出两个后果：

1. 查重（R5）与上传幂等把「发过但已删」的款永久当成「发过」
   ⇒ 好款被白白跳过
2. 「删了多少条、为什么删」无处可查
   ⇒ 失去校准 AI 质检判据的**唯一真实数据**

**append-only，只追加不校验幂等** —— 同一条成片被删多次（删了又发又删）
是合法历史，每次都记（``ledger.py`` 的 ``append_jsonl``，原子 ``O_APPEND``）。

⚠️ **本脚本只记账，不碰平台** —— 不调用任何平台接口、不删任何东西。
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from liveclip.core.hashing import file_sha256
from liveclip.ledger import DeletionRecord, append_jsonl


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="记录平台侧删除（append-only）")
    parser.add_argument(
        "--ledger",
        default=Path("data/ledger/deleted.jsonl"),
        type=Path,
        help="删除账 JSONL 路径（默认 data/ledger/deleted.jsonl）",
    )
    parser.add_argument(
        "--clip",
        type=Path,
        default=None,
        help="被删成片路径（据此算 hash）",
    )
    parser.add_argument(
        "--clip-sha256",
        default=None,
        help="直接给**成片** hash（不给 --clip 时用这个）",
    )
    parser.add_argument(
        "--source-clip",
        type=Path,
        default=None,
        help="**开拍原片**路径（据此算 source_sha256）—— "
        "上传幂等键用的是它（ADR-015 决策 5），烧帧后与成片 hash 不同",
    )
    parser.add_argument("--style-code", default="", help="款号（可为空）")
    parser.add_argument("--account", default="", help="账号（V1 只跑大账号）")
    parser.add_argument("--reason", default="", help="删除原因（人给，AI 不自定）")
    parser.add_argument(
        "--platform-video-id",
        default="",
        help="被删视频的平台 ID（能拿到就填）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.clip:
        if not args.clip.exists():
            print(f"[error] 成片不存在: {args.clip}", file=sys.stderr)
            return 2
        try:
            digest = file_sha256(args.clip)
        except OSError as exc:
            print(f"[error] 计算 hash 失败: {exc}", file=sys.stderr)
            return 2
    elif args.clip_sha256:
        digest = args.clip_sha256
    else:
        print("[error] 必须提供 --clip 或 --clip-sha256", file=sys.stderr)
        return 2

    source_digest = ""
    if args.source_clip:
        if not args.source_clip.exists():
            print(f"[error] 开拍原片不存在: {args.source_clip}", file=sys.stderr)
            return 2
        try:
            source_digest = file_sha256(args.source_clip)
        except OSError as exc:
            print(f"[error] 计算原片 hash 失败: {exc}", file=sys.stderr)
            return 2

    record = DeletionRecord(
        style_code=args.style_code,
        clip_sha256=digest,
        account=args.account,
        deleted_at=datetime.now(UTC).isoformat(timespec="seconds"),
        source_sha256=source_digest,
        reason=args.reason,
        platform_video_id=args.platform_video_id,
    )

    try:
        append_jsonl(args.ledger, record.to_dict())
    except OSError as exc:
        print(f"[error] 写入删除账失败: {exc}", file=sys.stderr)
        return 2

    print(f"[ok] 已记录平台侧删除：款 {args.style_code or '(空)'}  hash={digest[:12]}…")
    if source_digest:
        print(f"     原片 hash: {source_digest[:12]}…（上传幂等键用这个）")
    if source_digest:
        print(f"     原片 hash: {source_digest[:12]}…（上传幂等键用这个）")
    if args.reason:
        print(f"     原因: {args.reason}")
    print(f"     已追加到 {args.ledger}（append-only）")
    print("     ⇒ 「发过但已删」不再算「发过」（R5 与上传幂等已联动）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
