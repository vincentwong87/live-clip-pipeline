#!/usr/bin/env python
"""检查上传账本的幂等与「哪几条已经发出」。

用法::

    # 查看当前账本状态
    uv run python scripts/check_upload_ledger.py --ledger data/uploads.json

    # 检查某批待传条目里有哪些会被幂等闸门拦住
    uv run python scripts/check_upload_ledger.py \
        --ledger data/uploads.json \
        --batch data/pending_batch.json

`--batch` 文件格式::

    {"account": "my_account", "items": [["A001", "<sha256>"], ["A002", "<sha256>"]]}

退出码：
- 0 = 无阻断项
- 1 = 存在已被上传过的条目（批次必须停下等人工决策）
- 2 = 参数/IO 错误

这个脚本是**只读**的，不触发任何上传。真正的上传在 V1b 实现，
且必须走 HITL 显式确认。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from liveclip.upload import UploadLedger, plan_upload_batch


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="检查上传账本")
    parser.add_argument("--ledger", required=True, type=Path, help="上传账本 JSON 路径")
    parser.add_argument("--batch", type=Path, default=None, help="待传批次 JSON 路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        ledger = UploadLedger.load(args.ledger)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[error] 读取账本失败: {exc}", file=sys.stderr)
        return 2

    print(f"账本条目: {len(ledger.records)}")
    print(f"  已成功: {len(ledger.succeeded())}")
    print(f"  已失败: {len(ledger.failed())}")
    print(f"  待处理: {len(ledger.pending())}")

    if ledger.succeeded():
        print("\n已发出的条目（spec §3.6：部分成功时必须能准确回答「哪几条已发出」）:")
        for record in ledger.succeeded():
            vid = record.platform_video_id or "(无平台视频 ID)"
            print(f"  {record.style_code}  hash={record.clip_sha256[:12]}…  video_id={vid}")

    if args.batch is None:
        return 0

    try:
        payload = json.loads(args.batch.read_text(encoding="utf-8"))
        account = str(payload["account"])
        raw_items = payload["items"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        print(f"[error] 批次文件格式错误: {exc}", file=sys.stderr)
        return 2

    items = [(str(i[0]), str(i[1])) for i in raw_items]
    uploadable, blocked = plan_upload_batch(ledger, items, account)

    print(f"\n本批共 {len(items)} 条，可传 {len(uploadable)} 条，被阻断 {len(blocked)} 条")
    if blocked:
        print("\n被幂等闸门拦下（必须停下等人工决策，不得自动跳过继续发）:")
        for record in blocked:
            print(f"  {record.style_code}  {record.message}")
    return 1 if blocked else 0


if __name__ == "__main__":
    raise SystemExit(main())
