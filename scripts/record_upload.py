#!/usr/bin/env python
"""记录上传结果（逐条，立即落盘）。

用法::

    uv run python scripts/record_upload.py \
        --ledger data/ledger/upload.json \
        --account my_account \
        --result '{"style_code":"A001","source_sha256":"...","ok":true,"video_id":"123456"}'

或从文件批量读入（JSON 数组）。

退出码：
- 0 = 记录成功
- 2 = 参数/IO 错误

红线（spec §3.6 / §3.4）：
- **逐条记录**，不记批次成败 —— 部分成功时要能回答「哪几条已发出」
- **写操作零自动重试** —— 本脚本只记账，不重试任何上传
- 账本每次写完立刻落盘，避免进程中断后账本落后于实际状态
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from liveclip.upload import UploadLedger, UploadRecord, UploadStatus


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="记录上传结果")
    parser.add_argument(
        "--ledger",
        default=Path("data/ledger/upload.json"),
        type=Path,
        help="上传账本 JSON 路径（默认 data/ledger/upload.json）",
    )
    parser.add_argument("--account", required=True, help="目标账号")
    parser.add_argument("--result", default=None, help="单条结果 JSON 字符串")
    parser.add_argument("--results-file", type=Path, default=None, help="结果 JSON 数组文件")
    return parser


def _parse_rows(args: argparse.Namespace) -> list[dict[str, object]]:
    if args.result:
        return [json.loads(args.result)]
    if args.results_file:
        payload = json.loads(args.results_file.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError("结果文件根节点必须是数组")
        return payload
    raise ValueError("必须提供 --result 或 --results-file")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        rows = _parse_rows(args)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"[error] 解析结果失败: {exc}", file=sys.stderr)
        return 2

    try:
        ledger = UploadLedger.load(args.ledger)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[error] 读取账本失败: {exc}", file=sys.stderr)
        return 2

    now = datetime.now(UTC).isoformat(timespec="seconds")
    for row in rows:
        ok = bool(row.get("ok", False))
        # ⚠️ **回读未确认** ⇒ ``submitted_unverified``，不是 ``failed``
        # （ADR-015 决策 6）：记 FAILED 会让重跑**重发已发布的视频**。
        status = str(row.get("status", "") or "")
        if status == UploadStatus.SUBMITTED_UNVERIFIED.value:
            resolved = UploadStatus.SUBMITTED_UNVERIFIED
        elif ok:
            resolved = UploadStatus.SUCCEEDED
        else:
            resolved = UploadStatus.FAILED
        record = UploadRecord(
            style_code=str(row["style_code"]),
            source_sha256=str(row["source_sha256"]),
            account=args.account,
            status=resolved,
            platform_video_id=str(row.get("video_id", "")),
            published_sha256=str(row.get("published_sha256", "")),
            scheduled_at=str(row.get("scheduled_at", "") or ""),
            message=str(row.get("message", "")),
            updated_at=now,
        )
        ledger = ledger.with_record(record)
        mark = "✓" if ok else "✗"
        print(f"  [{mark}] {record.style_code}  {record.message or record.status.value}")

    ledger.save(args.ledger)
    print(
        f"账本已更新: {args.ledger}  （共 {len(ledger.records)} 条，"
        f"成功 {len(ledger.succeeded())}，"
        f"已提交未验证 {len(ledger.submitted_unverified())}）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
