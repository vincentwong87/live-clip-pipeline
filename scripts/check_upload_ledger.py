#!/usr/bin/env python
"""检查上传账本的幂等与「哪几条已经发出」。

用法::

    # 查看当前账本状态
    uv run python scripts/check_upload_ledger.py --ledger data/ledger/upload.json

    # 检查某批待传条目里有哪些会被幂等闸门拦住
    uv run python scripts/check_upload_ledger.py \
        --ledger data/ledger/upload.json \
        --batch data/pending_batch.json

`--batch` 文件格式::

    {"account": "my_account", "items": [["A001", "<source_sha256>"], ["A002", "<source_sha256>"]]}

退出码：
- 0 = 无阻断项、无待决策项
- 1 = 存在**待决策项**（已上传过，需人选择）或硬阻断项（批次必须停下等人工决策）
- 2 = 参数/IO 错误

这个脚本是**只读**的，不触发任何上传。真正的上传在 V1b 实现，
且必须走 HITL 显式确认。

**D-2（2026-12-09）**：「已上传过」不再硬拒绝 —— 进 ``warned`` 列表，
等**用户明确选择**（仍然上传 / 跳过 / 先去平台确认）。
``--allow-reupload`` 是「用户明确选择重发」的显式开关。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from liveclip.ledger import read_jsonl
from liveclip.upload import UploadLedger, plan_upload_batch


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="检查上传账本")
    parser.add_argument(
        "--ledger",
        default=Path("data/ledger/upload.json"),
        type=Path,
        help="上传账本 JSON 路径（默认 data/ledger/upload.json）",
    )
    parser.add_argument("--batch", type=Path, default=None, help="待传批次 JSON 路径")
    parser.add_argument(
        "--deleted",
        type=Path,
        default=None,
        help="平台侧删除账 JSONL（**D-3**）——「发过但已删」不算已上传过",
    )
    parser.add_argument(
        "--allow-reupload",
        action="store_true",
        help="**用户明确选择重发**的显式开关（默认关 = 只提醒不上传）",
    )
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
    print(f"  已提交未验证: {len(ledger.submitted_unverified())}")
    print(f"  已失败: {len(ledger.failed())}")
    print(f"  待处理: {len(ledger.pending())}")

    if ledger.succeeded():
        print("\n已发出的条目（spec §3.6：部分成功时必须能准确回答「哪几条已发出」）:")
        for record in ledger.succeeded():
            vid = record.platform_video_id or "(无平台视频 ID)"
            print(f"  {record.style_code}  hash={record.source_sha256[:12]}…  video_id={vid}")

    if ledger.submitted_unverified():
        print("\n⚠️ **可能已发布，回读未确认**（先去后台确认，不要直接重发）:")
        for record in ledger.submitted_unverified():
            print(f"  {record.style_code}  hash={record.source_sha256[:12]}…  {record.message}")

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

    deleted_hashes = (
        frozenset(
            str(row.get("clip_sha256", "") or "")
            for row in read_jsonl(args.deleted)
            if row.get("clip_sha256")
        )
        if args.deleted
        else frozenset()
    )
    # ⚠️ 删除账本记的是**成片** hash，幂等键用的是**原片** hash ——
    # 本期两者同源（烧帧前产物 = 原片拷贝），但语义不同，改名时保留原字段名。

    plan = plan_upload_batch(
        ledger,
        items,
        account,
        allow_reupload=args.allow_reupload,
        deleted_hashes=deleted_hashes,
    )

    print(
        f"\n本批共 {len(items)} 条，可传 {len(plan.uploadable)} 条，"
        f"待决策 {len(plan.warned)} 条，被阻断 {len(plan.blocked)} 条"
    )
    if plan.warned:
        print("\n⚠️ 强提醒 —— **已上传过，等你选**（默认不上传）:")
        for warning in plan.warned:
            print(f"  {warning.style_code}  {warning.message}")
    if plan.blocked:
        print("\n被硬阻断（批次必须停下等人工决策，不得自动跳过继续发）:")
        for record in plan.blocked:
            print(f"  {record.style_code}  {record.message}")
    if plan.warned and not args.allow_reupload:
        print("\n（要发这些条，请显式加 --allow-reupload —— 那是「用户明确选择重发」的开关）")
    return 1 if (plan.warned or plan.blocked) else 0


if __name__ == "__main__":
    raise SystemExit(main())
