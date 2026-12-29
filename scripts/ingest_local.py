"""本地文件入口：把用户已有的 mp4 登记为流程源（ADR-018 决策 7 形态 A）。

**为什么需要**：回放 HLS 下载是几十分钟的长任务，且 CDN 限速、容易中途失败。
用户手上可能已经有录屏/导出的 mp4 —— 那就没必要再下一遍。本脚本把本地文件
**登记**进流程的源位（``data/work/<unit_id>/raw/<session>.mp4``），后续环节照常跑，
``download`` 环节被跳过。

**边界**：
- **不猜文件名** —— ``--local`` 和 ``--session`` 都是显式必填参数，缺一即报错。
  猜错源文件比不跑更糟（错的素材会做出错的成片）。
- 默认**软链**（不复制大文件），``--copy`` 才真复制。
- 目标已存在 → 幂等跳过，**不覆盖**（不猜是不是要换素材；换素材请人自己处理）。

用法::

    uv run python scripts/ingest_local.py --local /full/path/xxx.mp4 --session 20261207
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="本地 mp4 登记为流程源 → data/work/<unit_id>/raw/<session>.mp4",
    )
    parser.add_argument(
        "--local",
        required=True,
        type=Path,
        help="本地源文件完整路径（含文件名），必填",
    )
    parser.add_argument(
        "--session",
        required=True,
        type=str,
        help="场次标识（YYYYMMDD），后续所有环节的 key，必填",
    )
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument(
        "--copy",
        action="store_true",
        help="复制而非软链（默认软链）",
    )
    args = parser.parse_args(argv)

    src = args.local.expanduser()
    if not src.is_file():
        print(
            f"参数错误：--local 指向的文件不存在：{src}\n"
            "请给出完整路径 + 文件名（如 /Users/you/Movies/xxx.mp4）。",
            file=sys.stderr,
        )
        return EXIT_USAGE

    if not args.session.strip():
        print(
            "参数错误：--session 不能为空。\n"
            "用法：uv run python scripts/ingest_local.py --local <完整路径> --session YYYYMMDD",
            file=sys.stderr,
        )
        return EXIT_USAGE

    from liveclip.core.workspace import resolve_unit_id

    unit = resolve_unit_id(args.session)
    dest = args.root / "raw" / unit / f"{unit}.mp4"
    if dest.exists() or dest.is_symlink():
        print(f"已存在，跳过：{dest}")
        print("如需更换素材，请自行处理该文件后重跑（脚本不覆盖已登记的源）。")
        return EXIT_OK

    dest.parent.mkdir(parents=True, exist_ok=True)
    # 软链用绝对路径 —— 相对路径会随 cwd 漂移
    src_abs = src.resolve()
    try:
        if args.copy:
            shutil.copy2(src, dest)
            mode = "复制"
        else:
            dest.symlink_to(src_abs)
            mode = "软链"
    except OSError as exc:
        print(f"硬失败：{mode}失败：{exc}", file=sys.stderr)
        return EXIT_FAILED

    print(f"已{mode}登记：{dest}")
    print(f"  源文件：{src_abs}（{src.stat().st_size / 1048576:.1f} MB）")

    print(
        "\n后续从 segment 开始（跳过 download）：\n"
        f"  uv run python scripts/run_batch.py --root {args.root} "
        f"--session {unit} --resume-from segment"
    )
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
