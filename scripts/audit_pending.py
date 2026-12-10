#!/usr/bin/env python
"""校验待审目录，产出机械校验结果。

用法::

    uv run python scripts/audit_pending.py --dir data/pending --review-log data/reviews.jsonl
    uv run python scripts/audit_pending.py --dir data/pending --json-only

退出码：
- 0 = 无硬失败（有警告也算通过，但警告会打印出来）
- 1 = 存在硬失败
- 2 = 参数/IO 错误

这个脚本是 spec §3.3 环节 4「槽位齐备可机械检查，不靠人眼」的实现。
不含模型调用 —— CI 里可以直接跑。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from liveclip.audit import ReviewLog, audit_directory
from liveclip.core.report import ReportWriter


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="校验待审目录")
    parser.add_argument("--dir", required=True, type=Path, help="待审目录")
    parser.add_argument(
        "--review-log",
        type=Path,
        default=None,
        help="审核结论 JSONL 路径（append-only），传入则检查重跑是否改动了已审条目",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="运行报告输出路径（JSON）。不指定则不落盘。",
    )
    parser.add_argument("--json-only", action="store_true", help="只输出 JSON，不打印人可读摘要")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if not args.dir.exists():
        print(f"[error] 目录不存在: {args.dir}", file=sys.stderr)
        return 2

    review_log = ReviewLog.load(args.review_log) if args.review_log else None
    result = audit_directory(args.dir, review_log=review_log)

    writer = ReportWriter(run_id=f"audit-{args.dir.name}", stage="audit_pending")
    for issue in result.issues:
        if issue.is_hard:
            writer.hard_failure("audit_pending", issue.target, issue.message)
        else:
            writer.warning("audit_pending", issue.target, issue.message)
    if not result.issues:
        writer.success("audit_pending", args.dir.name, f"检查 {result.checked} 条，未发现问题")

    if args.json_only:
        print(writer.build().to_json(), end="")
    else:
        report = writer.build()
        print(f"检查条目: {result.checked}")
        print(
            f"成功: {report.success_count}  警告: {report.warning_count}  失败: {report.failed_count}"
        )
        for entry in report.entries:
            mark = {"success": "✓", "warning": "!", "local_failure": "✗", "hard_failure": "✗"}[
                entry.severity.value
            ]
            print(f"  [{mark}] {entry.target}: {entry.message}")

    if args.report:
        writer.write(args.report)

    return 1 if result.hard_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
