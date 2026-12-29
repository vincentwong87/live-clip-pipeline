#!/usr/bin/env python
"""归档一场直播的中间态（ADR-020 决策 2 + ADR-018 决策 9 方案 B）。

把一场直播不再需要在线查询的中间产物删掉（默认），或 ``--archive`` 挪进
``data/archive/<id>/``。

**场次内聚后（2.0）**，一场 = ``data/sessions/<id>/`` 一个子树：

::

    data/sessions/<id>/raw/<id>.mp4
    data/sessions/<id>/segments/
    data/sessions/<id>/audio/
    data/sessions/<id>/clips/_pending/ _dense/
    data/sessions/<id>/unmatched/

**保留**（不归档、不删）：

- ``data/sessions/<id>/clips/_packaged/`` —— **交付物**（成片 + 封面内联）
- ``data/ledger/`` —— 账本（**全局**，跨场共享，不内聚）
- ``data/reports/`` —— 报告（全局）

⚠️ **归档/删除 = 只动中间态子目录，不是挪整棵 session 子树** —— 因为
``_packaged`` 必须留在原地（交付物要能直接找到）。

默认直删（不可逆）；``--archive`` 才归档（move）。

用法::

    # 直接删（不可逆，默认）
    uv run python scripts/archive_session.py --session <场次ID> --root data

    # 归档（挪进 data/archive/<id>/）
    uv run python scripts/archive_session.py --session <场次ID> --root data --archive

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功（含「无中间态可删/归档」）
- 1 = 硬失败（移动 / 删除失败）
- 2 = 参数错误
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.core.workspace import Workspace

__all__ = ["main"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="归档一场直播的中间态")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument(
        "--config",
        default="config.toml",
        type=Path,
        help="配置文件路径（默认 config.toml；归档暂不读配置，保留与其它 CLI 一致）",
    )
    parser.add_argument("--session", required=True, help="场次 ID（如 <场次ID>）")
    parser.add_argument(
        "--archive",
        action="store_true",
        help="归档中间态到 data/archive/<id>/（默认是直删，不可逆）",
    )
    return parser


def _intermediate(root: Path, session: str) -> list[Path]:
    """一场直播的中间态清单 —— 只动这些，不碰 _packaged / ledger / reports。

    **白名单式硬编码**（不扫目录）—— 避免「顺手归档了交付物」。
    路径统一由 :class:`Workspace` 派生（ADR-020 / ADR-003 决策 3）。
    """
    ws = Workspace(root=root, session_id=session)
    return [
        ws.raw,
        ws.segments,
        ws.clips / "_dense",
        ws.clips / "_pending",
        ws.unmatched,
        ws.audio,
    ]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if not args.session.strip():
        print("参数错误：--session 不能为空", file=sys.stderr)
        return EXIT_USAGE

    session = args.session.strip()
    ws = Workspace(root=args.root, session_id=session)
    targets = [p for p in _intermediate(args.root, session) if p.exists()]

    if not targets:
        verb = "归档" if args.archive else "删"
        print(f"无中间态可{verb}（{session}）")
        return EXIT_OK

    try:
        if args.archive:
            archive_root = ws.archive / session
            for p in targets:
                # 相对 session 目录，保持归档后的结构可回查
                rel = p.relative_to(ws.session_dir)
                dest = archive_root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), str(dest))
                print(f"已归档：{p} → {dest}")
        else:
            for p in targets:
                if p.is_dir():
                    shutil.rmtree(p)
                else:
                    p.unlink()
                print(f"已删：{p}")
    except OSError as exc:
        print(f"硬失败：{exc}", file=sys.stderr)
        return EXIT_FAILED

    print(f"完成（{len(targets)} 项，{'archive' if args.archive else 'purge'}）")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
