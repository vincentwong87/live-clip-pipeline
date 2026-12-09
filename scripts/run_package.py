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
from typing import Any

from liveclip.core.config import ConfigError, PackageConfig, load_step_config
from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.core.workspace import Workspace
from liveclip.package import TitleOverlay, extract_frames, package_many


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
        "--items",
        default=None,
        type=Path,
        help="款级清单（默认 data/segments/<session>/dense.json）—— 逐条试跑时用",
    )
    parser.add_argument(
        "--submit",
        action="store_true",
        help="真提交（扣费）。**省略即 dry-run**，这是默认",
    )
    parser.add_argument("--only", default=None, help="只处理某一条（台账 key，如 20261207@1153.000）")
    parser.add_argument(
        "--style-index",
        default=None,
        type=int,
        help="只处理第几款（配合 --items）。**逐条试跑用**，防并发/防多提交",
    )
    parser.add_argument(
        "--sku",
        default=None,
        help="款号（如 101-25C23）—— 写进台账的 sku 字段（R5 跨场去重靠它）",
    )
    parser.add_argument(
        "--apply-overlay",
        action="store_true",
        help="做本地标题覆盖。**默认不做** —— 用户 2026-12-08 定「不要对画面处理」",
    )
    parser.add_argument(
        "--frames",
        default="",
        help="成片后抽这几个时间点的帧（秒，逗号分隔），供核对覆盖矩形",
    )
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
    parser.add_argument(
        "--set-sku",
        default=None,
        metavar="KEY=SKU",
        help="人工补台账的 sku 字段（如 20261207@0.000=769-25069），不跑包装",
    )
    parser.add_argument(
        "--copy",
        default=None,
        type=Path,
        help="文案索引 JSON（默认 data/segments/<session>/copy.json）—— "
        "接进成片元数据（ADR-016 决策 2）",
    )
    parser.add_argument(
        "--list-ledger",
        action="store_true",
        help="列台账：按 sku 分组标出重复剪过的款，不跑包装",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ws = Workspace(root=args.root)

    # ── 人工补 sku（ADR-013 V1 退化方案的落点）────────────────────────
    if args.set_sku:
        return _set_sku(ws.ledger / "edited.json", args.set_sku)

    # ── 查台账里的重复款 ───────────────────────────────────────────────
    if args.list_ledger:
        return _list_ledger(ws.ledger / "edited.json")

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

    if args.items:
        items_path = args.items
        items = _load_items_from_dense(items_path)
    else:
        items_path = args.preselect or (ws.segments / args.session / "preselect.json")
        items = _load_items(items_path)
    if not items_path.exists():
        print(
            f"硬失败：缺少清单 {items_path}（preselect.json 或 dense.json）",
            file=sys.stderr,
        )
        return EXIT_FAILED
    if items is None:
        return EXIT_FAILED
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

    if args.style_index is not None:
        items = [i for i in items if i.get("style_index") == args.style_index]
        if not items:
            print(f"参数错误：清单里没有第 {args.style_index} 款", file=sys.stderr)
            return EXIT_USAGE

    if args.sku:
        for item in items:
            item["style_code"] = args.sku
    if args.apply_overlay:
        for item in items:
            item["apply_overlay"] = True

    if args.sku:
        for item in items:
            item["style_code"] = args.sku

    out_dir = ws.clips / args.session / "_packaged"

    # ── 环节 2.6 文案接线（ADR-016 决策 2）──────────────────────────
    # ⚠️ **文案必须在这里接进 package_many** —— 否则成片 meta 的
    # ``title`` 为空 ⇒ 环节 5 的 ``title 为空即停线`` 判据必然触发。
    # 取不到就留空（**不编造**）—— 由环节 4 记警告。
    copy_index: dict[str, Any] = {}
    copy_path = args.copy or (ws.segments / args.session / "copy.json")
    if copy_path.exists():
        from liveclip.copy import load_copy_index

        copy_index = load_copy_index(copy_path)
        print(f"文案来源 {copy_path}（{len(copy_index)} 条索引）")

    print(f"模式：{'DRY-RUN（不提交、不扣费）' if dry_run else '⚠️ 真提交（8 豆/条，不可退）'}")
    print(f"待处理 {len(items)} 条 ｜ 输出目录 {out_dir}")
    if dry_run:
        print("（加 --submit 才会真提交）")

    for item in items:
        item["copy_index"] = copy_index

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
        # 抽帧 —— **只用于核对覆盖矩形**，不用于替用户做内容判断
        if args.frames and result.output_path:
            times = [
                float(x)
                for x in args.frames.split(",")
                if x.strip()
            ]
            frames = extract_frames(
                result.output_path, times, out_dir / "_frames"
            )
            for frame in frames:
                print(f"     📷 {frame}")
        # 抽帧 —— **只用于核对覆盖矩形**，不用于替用户做内容判断
        if args.frames and result.output_path:
            times = [
                float(x)
                for x in args.frames.split(",")
                if x.strip()
            ]
            frames = extract_frames(
                result.output_path, times, out_dir / "_frames"
            )
            for frame in frames:
                print(f"     📷 {frame}")

    if failed:
        print(f"\n❌ {failed} 条失败（已成功的条目照常记账）")
        return EXIT_FAILED

    print(f"\n✅ 完成 {len(results)} 条" + ("（dry-run，未扣费）" if dry_run else ""))
    return EXIT_OK


def _list_ledger(ledger_path: Path) -> int:
    """列台账，按 sku 分组标出**重复剪过**的款。

    **这正是 V1 跨场去重的实际形态**：key 是时间戳（去不掉），
    人工补的 sku 在这里才发挥作用 —— **靠人看这份清单**。
    """
    if not ledger_path.exists():
        print(f"台账不存在（还没有剪过任何条）：{ledger_path}")
        return EXIT_OK

    try:
        payload = json.loads(ledger_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"硬失败：台账读取失败 —— {exc}", file=sys.stderr)
        return EXIT_FAILED
    if not isinstance(payload, dict):
        print("硬失败：台账根节点必须是对象", file=sys.stderr)
        return EXIT_FAILED

    by_sku: dict[str, list[str]] = {}
    unknown = 0
    for key, entry in payload.items():
        if not isinstance(entry, dict):
            continue
        sku = str(entry.get("sku", "") or "")
        if not sku:
            unknown += 1
            continue
        by_sku.setdefault(sku, []).append(key)

    print(f"台账共 {len(payload)} 条 ｜ 已补 sku {len(payload) - unknown} 条 ｜ 未补 {unknown} 条")
    if unknown:
        print(f"（未补 sku 的 {unknown} 条无法参与跨场去重 —— 用 --set-sku 补）")

    duplicates = {sku: keys for sku, keys in by_sku.items() if len(keys) > 1}
    if duplicates:
        print("\n⚠️ 重复剪过的款（跨场去重的实际依据）：")
        for sku, keys in sorted(duplicates.items()):
            print(f"  {sku} × {len(keys)}")
            for key in sorted(keys):
                entry = payload[key]
                print(
                    f"    {key}  {entry.get('last_edited_at', '')}  "
                    f"场次 {entry.get('source_session', '')}"
                )
    else:
        print("\n（暂无重复款）")
    return EXIT_OK


def _set_sku(ledger_path: Path, assignment: str) -> int:
    """人工补台账的 ``sku`` 字段。

    **ADR-013 V1 退化方案的落点**：台账 key 是「场次ID + 款起始时间戳」，
    跨场同款去不掉 ⇒ 人工补 sku，靠**人比对台账里的 sku 字段**识别重复。

    不做自动匹配 —— ADR-013 未决项明写「无可靠方案」。
    """
    if "=" not in assignment:
        print("参数错误：--set-sku 格式为 KEY=SKU（如 20261207@0.000=769-25069）", file=sys.stderr)
        return EXIT_USAGE

    key, _, sku = assignment.partition("=")
    key = key.strip()
    sku = sku.strip()
    if not key or not sku:
        print("参数错误：--set-sku 的 key 与 sku 都不能为空", file=sys.stderr)
        return EXIT_USAGE

    if not ledger_path.exists():
        print(f"硬失败：台账不存在 {ledger_path}", file=sys.stderr)
        return EXIT_FAILED

    try:
        payload = json.loads(ledger_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"硬失败：台账读取失败 —— {exc}", file=sys.stderr)
        return EXIT_FAILED
    if not isinstance(payload, dict):
        print("硬失败：台账根节点必须是对象", file=sys.stderr)
        return EXIT_FAILED

    entry = payload.get(key)
    if not isinstance(entry, dict):
        print(f"硬失败：台账里没有 {key}", file=sys.stderr)
        return EXIT_FAILED

    old = entry.get("sku", "")
    entry["sku"] = sku
    ledger_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"✅ {key}：sku {old or '(空)'} → {sku}")
    return EXIT_OK


def _load_items_from_dense(dense_path: Path) -> list[dict[str, object]] | None:
    """从 ``dense.json``（款级清单）读条目。

    **逐条试录用** —— 与 ``preselect.json`` 的区别：那份是**预选择结果**
    （已剔掉不合格的款），这份是**全部款**（含会被剔的）。
    """
    import json

    try:
        payload = json.loads(dense_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"硬失败：款级清单读取失败 —— {exc}", file=sys.stderr)
        return None

    out: list[dict[str, object]] = []
    for item in payload.get("styles", []) or []:
        clip_path = str(item.get("path", ""))
        if not clip_path:
            continue
        out.append(
            {
                "clip": clip_path,
                "ledger_key": f"{payload.get('session', '')}@{float(item['start']):.3f}",
                "title": str(item.get("fabric_term", "") or ""),
                "subtitle": str(item.get("color_and_style", "") or ""),
                "style_index": int(item.get("index", 0)),
                "style_code": str(item.get("style_code", "") or ""),
            }
        )
    return out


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
                # ⚠️ 款属性都在 ``segment`` 里（不是 selected 顶层）——
                # 取错层级会让 title/subtitle 全空。
                "title": str(seg.get("fabric_term", "") or ""),
                "subtitle": str(seg.get("color_and_style", "") or ""),
                # ⚠️ **必须带 style_index** —— ``package_many`` 用它查文案索引
                # （``copy_index[str(style_index)]``）；漏了 ⇒ 文案查不到 ⇒
                # 成片 meta 的 title/description/hashtags 全空。
                "style_index": int(seg.get("index", 0) or 0),
                "style_code": str(seg.get("style_code", "") or ""),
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
