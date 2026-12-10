#!/usr/bin/env python
"""环节 3.x 封面脚本化 CLI（ADR-018 决策 3）。

把开拍 ``chat`` 出图封装成脚本（现在封面是手搓的，e2e 里手搓过一次）。

用法::

    # 只打印提示词（不真调开拍、不扣 15 豆）
    uv run python scripts/run_cover.py --root data --session 20261207 \\
      --only 20261207@676.000 --dry-run

    # 实跑（扣 15 豆/次）
    uv run python scripts/run_cover.py --root data --session 20261207 \\
      --only 20261207@676.000

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功
- 1 = 硬失败（合规命中 / CLI 失败 / 产物缺失）
- 2 = 参数错误

**⚠️ 本步骤 15 豆/次、提交即扣**（RES-006 §1 实测口径）。
**⚠️ 提示词前置「不需要提案」= 免确认烧豆**（RES-006 §4 / §9 #5 未决）——
自动化前须补豆数上限。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.core.workspace import Workspace
from liveclip.cover import (
    CoverError,
    build_cover_prompt,
    cover_lines,
    generate_cover,
    pick_frame,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="环节 3.x 封面生成（开拍 chat 出图）")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--session", required=True, help="场次 ID（如 20261207）")
    parser.add_argument(
        "--only",
        default=None,
        help="只处理某一条（台账 key，如 20261207@676.000）；省略则处理全部有文案的款",
    )
    parser.add_argument(
        "--cover",
        default=None,
        type=Path,
        help="封面图输出路径（覆盖按 key 约定的自动查找）",
    )
    parser.add_argument(
        "--kaipai-session",
        default="",
        help=(
            "复用已有开拍会话（v2:xxx）取产物 —— **不重新出图、不扣豆**。"
            "用于「chat 已出图但本地解析失败」的补救"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印提示词与将用的输入帧，**不调开拍、不扣豆**",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ws = Workspace(root=args.root)

    dense_path = ws.segments / args.session / "dense.json"
    copy_path = ws.segments / args.session / "copy.json"
    if not dense_path.exists():
        print(f"硬失败：缺少款级清单 {dense_path}", file=sys.stderr)
        return EXIT_FAILED
    if not copy_path.exists():
        print(f"硬失败：缺少文案索引 {copy_path}", file=sys.stderr)
        return EXIT_FAILED

    try:
        dense = _load_json(dense_path)
        copies = _load_copy(copy_path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"硬失败：读取输入失败 —— {exc}", file=sys.stderr)
        return EXIT_FAILED

    # copy.json 用 style_index 索引；dense.json 的款按 index 编号
    by_style: dict[int, dict[str, Any]] = {}
    for style in dense.get("styles", []) or []:
        index = style.get("index")
        if index is None:
            continue
        by_style[int(index)] = style

    targets: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for style_index, copy_item in sorted(copies.items()):
        style = by_style.get(style_index)
        if style is None:
            continue
        key = f"{args.session}@{float(style.get('start', 0.0)):.3f}"
        if args.only and key != args.only:
            continue
        targets.append((key, style, copy_item))

    if not targets:
        print(
            f"没有可处理的款（{'没匹配到 ' + args.only if args.only else 'copy.json 无文案'}）",
            file=sys.stderr,
        )
        return EXIT_USAGE

    failed = 0
    for key, style, copy_item in targets:
        try:
            _handle_one(
                key=key,
                style=style,
                copy_item=copy_item,
                root=args.root,
                session=args.session,
                cover_override=args.cover,
                kaipai_session=args.kaipai_session,
                dry_run=args.dry_run,
            )
        except CoverError as exc:
            failed += 1
            print(f"  ❌ {key}：{exc}", file=sys.stderr)

    if failed:
        print(f"\n❌ {failed} 条失败")
        return EXIT_FAILED
    print("\n✅ 完成" + ("（dry-run，未调开拍、未扣豆）" if args.dry_run else ""))
    return EXIT_OK


def _handle_one(
    *,
    key: str,
    style: dict[str, Any],
    copy_item: dict[str, Any],
    root: Path,
    session: str,
    cover_override: Path | None,
    kaipai_session: str,
    dry_run: bool,
) -> None:
    """处理一条：定位切片 → 提炼三行 → 拼提示词 → 选帧 → 出图。"""
    clip = _resolve_clip(str(style.get("path", "")), root)
    if not clip.exists():
        raise CoverError(f"切片不存在 {clip}")

    lines = cover_lines(
        str(copy_item.get("title", "")),
        str(copy_item.get("description", "")),
        [str(t) for t in copy_item.get("hashtags", [])],
    )
    prompt = build_cover_prompt(
        lines,
        fabric_term=str(style.get("fabric_term", "")),
        color_and_style=str(style.get("color_and_style", "")),
    )

    print(f"\n═══ {key} ═══")
    print(f"输入切片：{clip}")
    print(f"三行文案：{' / '.join(lines)}")
    print("提示词全文：")
    print("-" * 60)
    print(prompt)
    print("-" * 60)

    if dry_run:
        return

    work_dir = root / "clips" / session / "_cover" / key
    frame = pick_frame(clip, work_dir / "source.jpg")
    print(f"选中帧：{frame}")

    dest = cover_override or (root / "clips" / session / "_packaged" / f"{key}.cover.jpg")
    out = generate_cover(
        frame,
        prompt,
        dest,
        work_dir=work_dir,
        session_id=kaipai_session,
    )
    print(f"✅ 封面已落盘：{out}")


def _resolve_clip(raw_path: str, root: Path) -> Path:
    """把 ``dense.json`` 里的切片路径解析成可用的绝对路径。

    ⚠️ ``dense.json`` 里的 path 是**相对仓库根**的（如
    ``data/clips/20261207/_dense/676-718/clip_06.mp4``），而 ``--root``
    本身可能就是 ``data`` ⇒ 直接拼 ``root / path`` 会得到 ``data/data/...``。

    ⇒ 候选顺序：绝对路径 → 仓库根相对 → root 相对 → root 的父目录相对。
    """
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate
    options = [
        Path.cwd() / candidate,
        root / candidate,
        candidate,
        root.parent / candidate,
    ]
    for option in options:
        if option.exists():
            return option
    return options[0]


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} 根节点必须是对象")
    return payload


def _load_copy(path: Path) -> dict[int, dict[str, Any]]:
    """读 ``copy.json`` → ``{style_index: 条目}``。"""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"{path} 根节点必须是数组")
    out: dict[int, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        index = item.get("style_index")
        if index is None:
            continue
        out[int(index)] = item
    return out


if __name__ == "__main__":
    raise SystemExit(main())
