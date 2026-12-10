#!/usr/bin/env python
"""归档一场直播的中间态（ADR-020 决策 2）。

把一场直播不再需要在线查询的中间产物挪进 ``data/archive/<id>/``：

- ``data/raw/<id>.mp4``
- ``data/clips/<id>/_dense`` / ``_pending`` / ``_cover``
- ``data/unmatched/<id>/``

**保留**：``data/clips/<id>/_packaged``（交付物）、``data/ledger/``（账本）、
``data/reports/``（报告）—— 这三样不归档、不删。

默认归档（**move，不删**）；``--purge`` 直接删（不可逆）。

归档目录结构 = 原始相对路径，保持可回查：::

    data/archive/<id>/raw/<id>.mp4
    data/archive/<id>/clips/<id>/_dense
    data/archive/<id>/unmatched/<id>

用法::

    # 归档（挪进 data/archive/<id>/）
    uv run python scripts/archive_session.py --session 7716544547778398996 --root data

    # 直接删（不可逆）
    uv run python scripts/archive_session.py --session 7716544547778398996 --root data --purge

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功（含「无中间态可归档」）
- 1 = 硬失败（移动 / 删除失败）
- 2 = 参数错误
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="归档一场直播的中间态")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument(
        "--config",
        default="config.toml",
        type=Path,
        help="配置文件路径（默认 config.toml；归档暂不读配置，保留与其它 CLI 一致）",
    )
    parser.add_argument("--session", required=True, help="场次 ID（如 7716544547778398996）")
    parser.add_argument(
        "--purge",
        action="store_true",
        help="直接删除中间态，不归档（不可逆）",
    )
    return parser


def _intermediate(root: Path, session: str) -> list[Path]:
    """一场直播的中间态清单 —— 只动这些，不碰 _packaged / ledger / reports。"""
    clips = root / "clips" / session
    return [
        root / "raw" / f"{session}.mp4",
        clips / "_dense",
        clips / "_pending",
        clips / "_cover",
        root / "unmatched" / session,
    ]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if not args.session.strip():
        print("参数错误：--session 不能为空", file=sys.stderr)
        return EXIT_USAGE

    session = args.session.strip()
    targets = [p for p in _intermediate(args.root, session) if p.exists()]

    if not targets:
        verb = "删" if args.purge else "归档"
        print(f"无中间态可{verb}（{session}）")
        return EXIT_OK

    try:
        if args.purge:
            for p in targets:
                if p.is_dir():
                    shutil.rmtree(p)
                else:
                    p.unlink()
                print(f"已删：{p}")
        else:
            for p in targets:
                rel = p.relative_to(args.root)
                dest = args.root / "archive" / session / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), str(dest))
                print(f"已归档：{p} → {dest}")
    except OSError as exc:
        print(f"硬失败：{exc}", file=sys.stderr)
        return EXIT_FAILED

    print(f"完成（{len(targets)} 项，{'purge' if args.purge else 'archive'}）")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
