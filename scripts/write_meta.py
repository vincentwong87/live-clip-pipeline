#!/usr/bin/env python
"""为已成片补写同名元数据 ``<同名>.json``（环节 4 的机械校验输入）。

用法::

    uv run python scripts/write_meta.py \
        --clip data/sessions/20261207/clips/_packaged/20261207@1153.000.mp4 \
        --ledger data/ledger/edited.json

退出码：
- 0 = 写入成功
- 1 = 硬失败（成片不存在 / 台账读不出）
- 2 = 参数错误

**为什么需要这个脚本**：环节 3 包装时会自动写同名元数据，但**上轮落盘的成片
没有**（那时还没这个机制）⇒ 环节 4 机械校验会全部硬失败「缺少同名元数据文件」。
本脚本是那条路径的补写入口。

**款号从台账取**（``edited.json`` 的 ``sku`` 字段，按台账 key = 成片文件名匹配）：
- 台账里**没有**该 key ⇒ 款号写空串（匹配未落地是已知状态，**不编造**）
- 台账里有但 ``sku`` 为空 ⇒ 同样写空串

**文案（title / description / hashtags）本轮留空** —— 文案来源是未决项 Q20，
是下一轮上传环节的前置。**不编造文案。**
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from liveclip.package import compute_template_version, write_meta_sidecar


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="为成片补写同名元数据")
    parser.add_argument("--clip", required=True, type=Path, help="成片路径")
    parser.add_argument(
        "--ledger",
        default=Path("data/ledger/edited.json"),
        type=Path,
        help="已剪台账路径（取 sku 字段）",
    )
    parser.add_argument("--replay-id", default="", help="场次 ID（默认从台账 key 前缀取）")
    parser.add_argument("--style-code", default="", help="显式给款号（覆盖台账）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if not args.clip.exists():
        print(f"[error] 成片不存在: {args.clip}", file=sys.stderr)
        return 1

    key = args.clip.stem
    sku = args.style_code
    replay_id = args.replay_id

    if not sku or not replay_id:
        if args.ledger.exists():
            try:
                payload = json.loads(args.ledger.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                print(f"[error] 台账读取失败: {exc}", file=sys.stderr)
                return 1
            entry = payload.get(key) if isinstance(payload, dict) else None
            if isinstance(entry, dict):
                sku = sku or str(entry.get("sku", "") or "")
        if not replay_id:
            prefix = key.split("@", 1)[0].strip()
            replay_id = prefix if prefix.isdigit() and len(prefix) == 8 else ""

    path = write_meta_sidecar(
        args.clip,
        args.clip,
        sku=sku,
        replay_id=replay_id,
        template_version=compute_template_version(),
    )

    print(f"[ok] 已写入 {path}")
    print(f"     款号 {sku or '(空 —— 匹配未落地)'} ｜ 场次 {replay_id or '(空)'}")
    print("     文案留空（Q20 未决，下一轮上传前置）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
