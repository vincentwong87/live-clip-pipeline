#!/usr/bin/env python
"""环节 3 包装 CLI（ADR-012 / ADR-013 Step 6）。

CLI 薄壳：只做参数解析 + 退出码，不含业务逻辑（plan §3.1）。

用法::

    # ⚠️ 默认 dry-run：只预检，不提交不扣费
    uv run python scripts/run_package.py --root data --session 20261207

    # 确认后真提交（扣 8 豆/条，不可退）
    uv run python scripts/run_package.py --root data --session 20261207 --submit

    # 单条试跑
    uv run python scripts/run_package.py --root data --session 20261207 \\
      --submit --only 20261207@0.000

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功（含 dry-run 通过）
- 1 = 有条目失败（**已成功的条目照常记账**）
- 2 = 参数错误

**⚠️ 提交即扣 8 豆、不可退**（ADR-013 决策 1）。默认 dry-run 是刻意的。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from liveclip.config import ConfigError, PackageConfig, load_step_config
from liveclip.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.package import TitleOverlay, package_many
from liveclip.workspace import Workspace


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="环节 3 包装（开拍 smartedit + 标题覆盖）")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--config", default="config.toml", type=Path, help="配置文件")
    parser.add_argument("--session", required=True, help="场次 ID（如 20261207）")
    parser.add_argument(
        "--preselect",
        default=None,
        type=Path,
        help="预选择清单（默认 data/segments/<session>/preselect.json）",
    )
    parser.add_argument(
        "--submit",
        action="store_true",
        help="真提交（扣费）。**省略即 dry-run**，这是默认",
    )
    parser.add_argument("--only", default=None, help="只处理某一条（台账 key）")
    parser.add_argument(
        "--template-material-id",
        default=None,
        help="锁定模板。**默认不锁 = 随机**（用户 2026-12-08 定）",
    )
    parser.add_argument(
        "--wait-timeout",
        default=None,
        type=float,
        help="等成片的超时秒数",
    )
    parser.add_argument(
        "--overlay",
        default=None,
        type=Path,
        help="标题覆盖配置 JSON（覆盖 config.toml）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ws = Workspace(root=args.root)

    try:
        cfg: PackageConfig = load_step_config(  # type: ignore[assignment]
            args.config, "package", PackageConfig
        )
    except ConfigError as exc:
        print(f"参数错误：配置读取失败 —— {exc}", file=sys.stderr)
        return EXIT_USAGE

    overlay = cfg.overlay
    if args.overlay:
        try:
            overlay = _load_overlay(args.overlay)
        except ValueError as exc:
            print(f"参数错误：{exc}", file=sys.stderr)
            return EXIT_USAGE

    template_id = args.template_material_id or (cfg.template_material_id or None)
    wait_timeout = args.wait_timeout if args.wait_timeout is not None else cfg.wait_timeout
    dry_run = not args.submit

    preselect_path = args.preselect or (ws.segments / args.session / "preselect.json")
    if not preselect_path.exists():
        print(
            f"硬失败：缺少预选择清单 {preselect_path}，请先跑 run_preselect.py",
            file=sys.stderr,
        )
        return EXIT_FAILED

    items = _load_items(preselect_path)
    if items is None:
        return EXIT_FAILED
    if not items:
        print("没有可处理的条目（预选择清单为空）")
        return EXIT_OK

    if args.only:
        items = [i for i in items if i["ledger_key"] == args.only]
        if not items:
            print(f"参数错误：清单里没有 {args.only}", file=sys.stderr)
            return EXIT_USAGE

    out_dir = ws.clips / args.session / "_packaged"

    print(f"模式：{'DRY-RUN（不提交、不扣费）' if dry_run else '⚠️ 真提交（8 豆/条，不可退）'}")
    print(f"待处理 {len(items)} 条 ｜ 输出目录 {out_dir}")
    if dry_run:
        print("（加 --submit 才会真提交）")

    results = package_many(
        items,
        out_dir,
        dry_run=dry_run,
        stop_on_failure=True,
        overlay=overlay,
        enable_quick_cut=cfg.enable_quick_cut,
        lang=cfg.lang,
        template_material_id=template_id,
        wait_timeout=wait_timeout,
        ledger_path=ws.ledger / "edited.json",
    )

    failed = 0
    for result in results:
        mark = {"packaged": "✅", "dry_run": "🔍", "submitted": "⏳", "failed": "❌"}.get(
            result.status, "?"
        )
        print(f"  {mark} {result.ledger_key}：{result.message}")
        if result.status == "failed":
            failed += 1

    if failed:
        print(f"\n❌ {failed} 条失败（已成功的条目照常记账）")
        return EXIT_FAILED

    print(f"\n✅ 完成 {len(results)} 条" + ("（dry-run，未扣费）" if dry_run else ""))
    return EXIT_OK


def _load_items(preselect_path: Path) -> list[dict[str, object]] | None:
    """从预选择清单读待处理条目。"""
    try:
        payload = json.loads(preselect_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"硬失败：预选择清单读取失败 —— {exc}", file=sys.stderr)
        return None

    out: list[dict[str, object]] = []
    for item in payload.get("selected", []) or []:
        seg = item.get("segment", {})
        clip_path = str(seg.get("clip_path", ""))
        if not clip_path:
            continue
        out.append(
            {
                "clip": clip_path,
                "ledger_key": str(seg.get("ledger_key", "")),
                "title": str(item.get("fabric_term", "") or ""),
                "subtitle": str(item.get("color_and_style", "") or ""),
            }
        )
    return out


def _load_overlay(path: Path) -> TitleOverlay:
    """从 JSON 载入标题覆盖配置。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"覆盖配置读取失败 —— {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("覆盖配置根节点必须是对象")
    known = set(TitleOverlay.__dataclass_fields__)
    unknown = set(payload) - known
    if unknown:
        raise ValueError(f"覆盖配置含未知字段：{', '.join(sorted(unknown))}")
    return TitleOverlay(**payload)  # type: ignore[arg-type]


if __name__ == "__main__":
    raise SystemExit(main())
