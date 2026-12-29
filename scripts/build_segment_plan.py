#!/usr/bin/env python
"""从款清单生成切分计划（**兼容层**，非主路径）。

.. note::
   ADR-011 已否决「人工款清单时间轴」路线 —— 款边界改由空档检测得出，
   本脚本是保留的**兼容层**，仅供人工兜底录入使用。
   这里的 ``--ledger`` 是**款清单**（style ledger），
   **不是** ``data/ledger/upload.json`` / ``data/ledger/edited.json`` 这类上传账本。

用法::

    uv run python scripts/build_segment_plan.py \
        --ledger <款清单 JSON，见 liveclip.segment.load_ledger 文档> \
        --out data/work/<unit_id>/segments/plan.json

款清单 JSON 结构见 `liveclip.segment.load_ledger` 的文档字符串。

退出码：
- 0 = 计划生成成功（可能含警告）
- 1 = 款清单非法（硬失败）
- 2 = 参数/IO 错误

不切视频、不调模型 —— 只做校验与计划，落盘给下游步骤消费。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from liveclip.segment import SegmentError, SegmentPlanBuilder, load_ledger


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="生成按款切分计划")
    parser.add_argument("--ledger", required=True, type=Path, help="款清单 JSON 路径")
    parser.add_argument("--out", required=True, type=Path, help="切分计划输出路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        ledger = load_ledger(args.ledger)
    except SegmentError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    builder = SegmentPlanBuilder(
        replay_id=ledger.replay_id,
        total_duration=ledger.total_duration,
    )
    try:
        plan = builder.build(ledger.segments)
    except SegmentError as exc:
        print(f"[error] 款清单校验失败: {exc}", file=sys.stderr)
        return 1

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(plan.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print(f"款数: {len(plan.ledger.segments)}")
    print(f"覆盖: {plan.ledger.covered_seconds():.1f}s / {plan.ledger.total_duration:.1f}s")
    print(f"未覆盖段: {len(plan.unmatched)}")
    for start, end in plan.unmatched:
        print(f"  unmatched: [{start:.1f}, {end:.1f})")
    for warning in plan.warnings:
        print(f"  [警告] {warning}")
    print(f"计划已写入: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
