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
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from liveclip.copy import (
    fallback_copy_for_group,
    load_fallback_copy_context,
    load_trim_report_rows,
)
from liveclip.core.config import ConfigError, PackageConfig, load_step_config
from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.core.match_result import dedup_dropped_group_ids, load_match_result
from liveclip.core.visual_description import (
    MATCH_RESULT_REL,
    load_group_ranges,
    load_visual_descriptions,
    resolve_by_index,
    resolve_by_time,
)
from liveclip.core.workspace import Workspace, resolve_unit_id
from liveclip.package import TitleOverlay, extract_frames, load_submitted, package_many
from liveclip.product_resolve import suggest_style_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="环节 3 包装（开拍 smartedit + 标题覆盖）")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--config", default="config.toml", type=Path, help="配置文件")
    parser.add_argument("--session", required=True, help="场次 ID（如 20261207）")
    parser.add_argument(
        "--preselect",
        default=None,
        type=Path,
        help="预选择清单（默认 data/work/<unit_id>/segments/preselect.json）",
    )
    parser.add_argument(
        "--items",
        default=None,
        type=Path,
        help="款级清单（默认 data/work/<unit_id>/segments/dense.json）—— 逐条试跑时用",
    )
    parser.add_argument(
        "--recut-session",
        default=None,
        help=(
            "**2.0 组级出片**（选片目录名，如 ``s25``）—— 条目来源改成"
            "``<root>/work/<unit_id>/recut/group<NN>_素材.mp4`` + "
            "``segments/copy.json`` 的文案 + ``match/match_result.json`` 的款号。"
            "**给了这个开关，2.0 的组级链路才跑得通**（1.0 的 preselect/dense "
            "在 2.0 场次里根本不存在）"
        ),
    )
    parser.add_argument(
        "--submit",
        action="store_true",
        help="真提交（扣费）。**省略即 dry-run**，这是默认",
    )
    parser.add_argument(
        "--only", default=None, help="只处理某一条（台账 key，如 20261207@1153.000）"
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help=(
            "**幂等跳过**：已出片的条目（_packaged/<ledger_key>.mp4 已存在）不再重复提交。"
            "⚠️ 默认 False —— 真提交 8 豆/条，重跑不跳过会重复烧豆"
        ),
    )
    parser.add_argument(
        "--max-items",
        default=5,
        type=int,
        help=(
            "**最多出几条最终剪辑**（成本闸门，默认 5 —— prompt-03-v2-wrapup 任务三）。"
            "真提交 8 豆/条；只截最终出片，不作用过程步骤。0 = 不限"
        ),
    )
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
        "--reuse-raw",
        default=None,
        type=Path,
        help=(
            "**复用已有的开拍原片**（本地 mp4）—— **不提交 smartedit、不扣豆**，"
            "直接拿它当成片源补齐成片/meta/台账。"
            "用途：提交已扣豆但没拿到成片时的**补救路径**（重发会重复扣费）"
        ),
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
        help="文案索引 JSON（默认 data/work/<unit_id>/segments/copy.json）—— "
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
    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )

    # ── 快手链路必走剪开价（ADR-061 决策 1）：出片前硬校验留痕 ─────────
    if ws.platform == "kuaishou":
        from liveclip.opening_cut import OpeningCutError, ensure_opening_cut_applied

        try:
            ensure_opening_cut_applied(ws.work_dir)
        except OpeningCutError as exc:
            print(f"硬失败：{exc}", file=sys.stderr)
            return EXIT_FAILED

    # ── 人工补 sku（ADR-013 V1 退化方案的落点）────────────────────────
    if args.set_sku:
        return _set_sku(ws.ledger / "edited.json", args.set_sku)

    # ── 查台账里的重复款 ───────────────────────────────────────────────
    if args.list_ledger:
        return _list_ledger(ws.ledger / "edited.json")

    try:
        cfg: PackageConfig = load_step_config(args.config, "package", PackageConfig)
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

    if args.recut_session:
        recut_unit = resolve_unit_id(args.recut_session, config_path=args.config)
        items_path = Workspace(root=args.root, session_id=recut_unit).recut
        hashtag_base, title_max_chars = load_fallback_copy_context(args.config)
        items = _load_items_from_recut(
            items_path,
            ws.session_id,
            ws.segments / "copy.json",
            hashtag_base=hashtag_base,
            title_max_chars=title_max_chars,
        )
    elif args.items:
        items_path = args.items
        items = _load_items_from_dense(items_path)
    else:
        items_path = args.preselect or (ws.segments / "preselect.json")
        items = _load_items(items_path)
    if not items_path.exists():
        print(
            f"硬失败：缺少清单 {items_path}（preselect.json 或 dense.json）",
            file=sys.stderr,
        )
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

    # ── 画面描述 = match 的 video_description（ADR-043 决策 1）──────────
    # ⚠️ **候选目录**：选片目录名（--recut-session）+ 场次 ID（match 落盘处）
    # —— 谁有 match 结果用谁。
    recut_dirs = [ws.recut]
    if args.recut_session:
        recut_dirs.insert(0, Workspace(root=args.root, session_id=recut_unit).recut)
    items = _attach_visual_descriptions(items, recut_dirs)
    _apply_visual_description_as_subtitle(items)
    _print_visual_description_preview(items)

    if args.sku:
        for item in items:
            item["style_code"] = args.sku
    if args.apply_overlay:
        for item in items:
            item["apply_overlay"] = True

    if args.sku:
        for item in items:
            item["style_code"] = args.sku

    if args.reuse_raw:
        if not args.reuse_raw.exists():
            print(
                f"参数错误：--reuse-raw 指向的文件不存在 {args.reuse_raw}",
                file=sys.stderr,
            )
            return EXIT_USAGE
        for item in items:
            item["raw_clip"] = str(args.reuse_raw)

    out_dir = ws.output

    # ── 环节 2.6 文案接线（ADR-016 决策 2）──────────────────────────
    # ⚠️ **文案必须在这里接进 package_many** —— 否则成片 meta 的
    # ``title`` 为空 ⇒ 环节 5 的 ``title 为空即停线`` 判据必然触发。
    # 取不到就留空（**不编造**）—— 由环节 4 记警告。
    copy_index: dict[str, Any] = {}
    copy_path = args.copy or (ws.segments / "copy.json")
    if copy_path.exists():
        from liveclip.copy import load_copy_index

        copy_index = load_copy_index(copy_path)
        print(f"文案来源 {copy_path}（{len(copy_index)} 条索引）")

    # ⚠️ **幂等跳过**（--skip-existing）：已出片的条目不再重复提交（8 豆/条）
    # 成片存在优先于 submitted 命中（已出片的条目走快路）。
    if args.skip_existing and out_dir.exists():
        submitted = load_submitted(out_dir)
        kept_items = []
        skipped_n = 0
        for item in items:
            lk = str(item.get("ledger_key", "") or "")
            if lk and (out_dir / f"{lk}.mp4").exists():
                skipped_n += 1
                continue
            if lk in submitted:
                rec = submitted[lk]
                print(
                    f"⏭  跳过 {lk}：已提交未完成（session_id={rec.get('session_id', '')}）。"
                    f"先 `kaipai history-detail -r {rec.get('session_id', '')}` 确认任务状态；"
                    "确认失败后删掉 `_submitted.jsonl` 里对应行再重跑。"
                )
                skipped_n += 1
                continue
            kept_items.append(item)
        if skipped_n:
            print(f"⏭  跳过 {skipped_n} 条（--skip-existing：已出片或已提交未完成）")
        items = kept_items
        if not items:
            print("全部条目已出片 / 已提交 —— 无需提交")
            return EXIT_OK

    print(f"模式：{'DRY-RUN（不提交、不扣费）' if dry_run else '⚠️ 真提交（8 豆/条，不可退）'}")
    # ⚠️ **条数上限（成本闸门）** —— 真提交是 8 豆/条，几十组一次全提交
    # 就是几百豆。默认 0 = 不限（生产默认），编排层/验证跑用小值控成本。
    if args.max_items and args.max_items > 0 and len(items) > args.max_items:
        print(
            f"⚠️ 条数上限：只处理前 {args.max_items} 条（共 {len(items)} 条，"
            f"真提交每条 8 豆 ⇒ 约 {args.max_items * 8} 豆）"
        )
        items = items[: args.max_items]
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
        min_final_duration=cfg.min_final_duration_seconds,
    )

    failed = 0
    dropped = 0
    for result in results:
        mark = {
            "packaged": "✅",
            "dry_run": "🔍",
            "submitted": "⏳",
            "failed": "❌",
            "dropped": "🗑",
        }.get(result.status, "?")
        print(f"  {mark} {result.ledger_key}：{result.message}")
        if result.status == "failed":
            failed += 1
        if result.status == "dropped":
            dropped += 1
        # 抽帧 —— **只用于核对覆盖矩形**，不用于替用户做内容判断
        if args.frames and result.output_path:
            times = [float(x) for x in args.frames.split(",") if x.strip()]
            frames = extract_frames(result.output_path, times, out_dir / "_frames")
            for frame in frames:
                print(f"     📷 {frame}")
        # 抽帧 —— **只用于核对覆盖矩形**，不用于替用户做内容判断
        if args.frames and result.output_path:
            times = [float(x) for x in args.frames.split(",") if x.strip()]
            frames = extract_frames(result.output_path, times, out_dir / "_frames")
            for frame in frames:
                print(f"     📷 {frame}")

    if failed:
        print(f"\n❌ {failed} 条失败（已成功的条目照常记账）")
        return EXIT_FAILED
    if dropped:
        print(f"⚠️ {dropped} 条成片时长低于下限被丢弃（dropped：未记账、未产出）")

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


_TRIM_CLIP_RE = re.compile(r"^group(\d+)_精剪\.mp4$")
_RAW_CLIP_RE = re.compile(r"^group(\d+)_素材\.mp4$")


def _load_items_from_recut(
    recut_dir: Path,
    session: str,
    copy_path: Path,
    *,
    hashtag_base: Sequence[str] = (),
    title_max_chars: int = 40,
) -> list[dict[str, object]] | None:
    """**2.0 组级条目**（``--recut-session`` 模式）。

    **条目源 = ``<recut>/trimmed/group<NN>_精剪.mp4`` 精剪成片**（真实成片清单，
    2026-12-21 条目源解耦 —— 此前以 ``copy.json`` 为遍历主体，把「文案清单」当成
    了「成片清单」，trim 成功但没文案的组整组消失）。``copy.json`` 降级为
    **标题源**：有文案用文案（main 里的 ``copy_index`` 回填，不改），无文案用
    卖点词兜底标题（:func:`liveclip.copy.fallback_copy_for_group`）。

    每条目的来源：

    | 字段 | 来源 |
    |---|---|
    | ``clip`` | ``<recut>/trimmed/group<NN>_精剪.mp4``（精剪成片，ADR-044 步骤序）；``trimmed/`` 目录不存在（未跑 trim15concat）时回落 ``<recut>/group<NN>_素材.mp4`` |
    | ``ledger_key`` | ``<session>@<start:.3f>``，``start`` = 打分产物 ``group_range[0]`` —— **与 ``run_cover.py`` 同口径** |
    | ``style_index`` | 组号（= ``quality_score.json`` 的 ``group_id``） |
    | ``style_code`` | ``match/match_result.json`` 里 ``confirmed`` 的款号 —— **回绑**；``out_of_library`` 记「待确认」占位（B-5）；``manual_pending`` 跳过 |
    | ``platform_title`` 等 | 仅无文案的组预填兜底（卖点词标题 + 固定格 hashtags）；有文案的组留空由 ``copy_index`` 回填 |
    | ``title`` / ``subtitle`` | 空 —— **不动画面**（用户 2026-12-08 定） |

    ⚠️ **款号回绑**（ADR-038 的 ``manual``/``llm`` 两档产出落在这里）：
    款号必须由 match 环节落盘后在打包环节回绑 —— 没有匹配结果就留空（**不编造**）。
    """
    trimmed_dir = recut_dir / "trimmed"
    clips: dict[int, Path] = {}
    if trimmed_dir.exists():
        for path in sorted(trimmed_dir.glob("group*_精剪.mp4")):
            match = _TRIM_CLIP_RE.match(path.name)
            if match:
                clips[int(match.group(1))] = path
    else:
        # 没跑过 trim15concat ⇒ 回落粗剪素材（1.0 兜底）
        for path in sorted(recut_dir.glob("group*_素材.mp4")):
            match = _RAW_CLIP_RE.match(path.name)
            if match:
                clips[int(match.group(1))] = path

    # copy.json 降级为标题源：缺失/损坏不硬失败（全部走卖点词兜底标题）
    copy_rows: dict[int, dict[str, Any]] = {}
    if copy_path.exists():
        try:
            payload = json.loads(copy_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(
                f"⚠️ 文案清单读取失败（降级为无文案，全部用卖点词兜底标题）：{exc}", file=sys.stderr
            )
            payload = []
        if isinstance(payload, list):
            for row in payload:
                if not isinstance(row, dict):
                    continue
                try:
                    gid = int(row.get("style_index", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if gid > 0:
                    copy_rows[gid] = row
        else:
            print("⚠️ 文案清单根节点不是数组（降级为无文案，全部用卖点词兜底标题）", file=sys.stderr)
    else:
        print(f"⚠️ 未找到文案清单 {copy_path}（全部用卖点词兜底标题）", file=sys.stderr)

    ranges = _group_ranges(recut_dir)
    skus = _matched_skus(recut_dir)
    # 快手链路（match 退役）：款号走商品反查产物（recut/product/product_resolve.json）；
    # TikTok 链路无该产物 ⇒ 空串，行为不变。
    product_sku = suggest_style_code(recut_dir.parent)
    dropped_groups = dedup_dropped_group_ids(recut_dir)
    trim_rows = load_trim_report_rows(trimmed_dir) if trimmed_dir.exists() else []

    out: list[dict[str, object]] = []
    for group_id in sorted(clips):
        clip = clips[group_id]
        if group_id in dropped_groups:
            print(f"⏭ 跳过 group{group_id:02d}：同款去重已剔除（重复款，不剪辑不出片）")
            continue
        sku = skus.get(group_id, "") or product_sku
        # 多款号 sku（斜杠分隔）照常出片记账，1.0 口径（plan §6.7 B-4，2026-12-19 定案）。
        # 未来若要「账本款号唯一」再在此处加拦截，触发条件 = 下游选品/上架依赖单一款号。
        # ⚠️ **出片候选集 = match（confirmed ∪ out_of_library）∧ dedup kept**
        # （prompt-03-v2-wrapup 任务三 / T68；2026-12-20 B-5 放行库外组）：
        #   - confirmed ⇒ 用匹配款号；
        #   - out_of_library ⇒ 照常出片，款号记「待确认」占位、事后补（B-5）；
        #   - manual_pending 等 ⇒ 维持人工关口不绕过（ADR-047）⇒ 跳过；
        #   - 被同款去重丢弃的组 ⇒ 跳过。
        if not sku:
            print(f"⏭ 跳过 group{group_id:02d}：不在出片候选集（match 未放行款号）")
            continue

        # start = 打分产物 group_range[0]（与 run_cover.py 同口径）
        expected = ranges.get(group_id)
        copy_row = copy_rows.get(group_id)
        copy_start: float | None = None
        if copy_row is not None:
            try:
                copy_start = float(copy_row.get("start", 0.0) or 0.0)
            except (TypeError, ValueError):
                copy_start = None
        if expected is not None:
            start = expected
            # ⚠️ **区间口径自检（保留防御）** —— 有文案时 copy.json 的 start 必须等于
            # 打分产物 group_range[0]；不一致说明两份产物不是同一轮口径 ⇒ 不打包（不猜）。
            if copy_start is not None and abs(expected - copy_start) > 0.5:
                print(
                    f"⚠️ 跳过 group{group_id:02d}：区间口径不一致 —— "
                    f"copy.json start={copy_start:.3f} vs 打分产物 group_range[0]={expected:.3f}"
                )
                continue
        elif copy_start is not None:
            start = copy_start
        else:
            print(
                f"⚠️ 跳过 group{group_id:02d}：缺少组区间"
                "（打分产物无 group_range，copy.json 无 start）"
            )
            continue

        item: dict[str, object] = {
            "clip": str(clip),
            "ledger_key": f"{session}@{start:.3f}",
            "title": "",
            "subtitle": "",
            "style_index": group_id,
            "style_code": sku,
        }
        if copy_row is None:
            # 无文案 ⇒ 卖点词兜底标题 + 账号固定格 hashtags（description/specific_tag 留空）。
            # 有文案的组留空，由 main 里的 copy_index 回填（不改）。
            fallback = fallback_copy_for_group(
                group_id, trim_rows, hashtag_base, title_max_chars=title_max_chars
            )
            item["platform_title"] = str(fallback.get("title", "") or "")
            item["description"] = str(fallback.get("description", "") or "")
            raw_tags = fallback.get("hashtags")
            item["hashtags"] = (
                [str(t) for t in raw_tags] if isinstance(raw_tags, (list, tuple)) else []
            )
            item["specific_tag"] = str(fallback.get("specific_tag", "") or "")
            print(
                f"ℹ️ group{group_id:02d} 无文案 → 卖点词兜底标题："
                f"{item['platform_title'] or '（空）'}"
            )
        out.append(item)
    return out


def _group_ranges(recut_dir: Path) -> dict[int, float]:
    """读打分产物 → ``{组号: group_range[0]}``（文件不在就返回空 dict）。"""
    path = recut_dir / "scoring" / "quality_score.json"
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out: dict[int, float] = {}
    for row in payload.get("scores", []) or []:
        if not isinstance(row, dict):
            continue
        span = row.get("group_range") or []
        if len(span) < 2:
            continue
        try:
            out[int(row["group_id"])] = float(span[0])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _print_visual_description_preview(items: list[dict[str, object]]) -> None:
    """**dry-run 预览**：每款的画面描述来源与取值（ADR-043 验证方式）。

    打印两种状态之一：
    - 「画面描述来源 = video_description，值 = X」
    - 「video_description 空 → 降级为只写 fabric_term + 卖点」
    """
    print("\n═══ 画面描述预览（ADR-043 · 权威来源 = match video_description）═══")
    if not items:
        print("（没有条目）")
        return
    for item in items:
        style_index = int(str(item.get("style_index", 0) or 0))
        text = str(item.get("visual_description", "") or "")
        title = str(item.get("title", "") or "")
        if text.strip():
            print(f"  款 {style_index:>2} ｜ 画面描述来源 = video_description，值 = {text}")
        else:
            print(
                f"  款 {style_index:>2} ｜ video_description 空 → 降级为只写 "
                f"fabric_term + 卖点（面料：{title or '（无）'}）"
            )
    print("═══ 预览结束 ═══\n")


def _visual_descriptions(
    recut_dirs: list[Path],
) -> tuple[dict[int, Any], dict[int, tuple[float, float]]]:
    """读 match 的画面描述 + 打分产物的组区间。

    ⚠️ **多个候选目录** —— 2.0 的选片目录名（``--recut-session``）与场次 ID
    可能不同，而 match 的结果落在 ``data/work/<unit_id>/recut/match/`` ⇒
    **逐个找，谁有 match 结果用谁**。

    :return: ``(画面描述表, 组区间表)``；都没有 ⇒ ``({}, {})``
    """
    for recut_dir in recut_dirs:
        descriptions = load_visual_descriptions(recut_dir / MATCH_RESULT_REL)
        if descriptions:
            return descriptions, load_group_ranges(recut_dir)
    return {}, {}


def _attach_visual_descriptions(
    items: list[dict[str, object]],
    recut_dirs: list[Path],
) -> list[dict[str, object]]:
    """给每条填 ``visual_description``（ADR-043 决策 1 的权威来源）。

    ⚠️ **对齐口径**：
    - **2.0 组级条目**（``--recut-session``）⇒ ``style_index`` **==** match 的
      ``group_id``（``liveclip.steps.subcopy`` 的组号注释已确认）⇒ **按组号**取。
    - **1.0 预选条目** ⇒ 款序号与组号**不同源** ⇒ **按时间区间**取。

    ⚠️ **空就是空**（决策 3）—— **不退回** ``color_and_style``。
    """
    descriptions, group_ranges = _visual_descriptions(recut_dirs)
    if not descriptions:
        return items

    for item in items:
        style_index = int(str(item.get("style_index", 0) or 0))
        text = ""
        if style_index > 0:
            text = resolve_by_index(descriptions, style_index)
        if not text:
            start = item.get("start")
            end = item.get("end")
            if start is not None and end is not None and group_ranges:
                text = resolve_by_time(
                    descriptions,
                    group_ranges,
                    float(str(start)),
                    float(str(end)),
                )
        item["visual_description"] = text
    return items


def _apply_visual_description_as_subtitle(items: list[dict[str, object]]) -> None:
    """把画面描述落到**字幕**（ADR-043 决策 2 的第三处消费方）。

    ⚠️ **只写 match 的画面描述** —— **不退回** ``color_and_style``（决策 3）。
    ⚠️ 空 ⇒ **字幕留空**（不烧「（未识别）」之类的占位）。
    """
    for item in items:
        text = str(item.get("visual_description", "") or "")
        item["subtitle"] = text


def _matched_skus(recut_dir: Path) -> dict[int, str]:
    """读匹配结果 → ``{组号: 款号}``。

    ⚠️ 放行 ``confirmed`` + ``out_of_library``（库外组，款号记「待确认」占位、
    事后补，B-5 / 2026-12-20 定案）；``manual_pending`` 等维持人工关口跳过
    （ADR-047）—— 不猜款号、不绕过人工确认。
    """
    payload = load_match_result(recut_dir)
    if payload is None:
        return {}
    dropped = dedup_dropped_group_ids(recut_dir)
    out: dict[int, str] = {}
    for row in payload.get("groups", []) or []:
        if not isinstance(row, dict):
            continue
        assignment = row.get("assignment") or {}
        if not isinstance(assignment, dict):
            continue
        status = assignment.get("status")
        if status == "confirmed":
            sku = str(assignment.get("sku", "") or "").strip()
            if not sku:
                continue
        elif status == "out_of_library":
            # 库外：款号库里无此款 ⇒ 照常出片，款号记「待确认」占位，事后补（B-5）
            sku = "待确认"
        else:
            # manual_pending 等：维持人工关口，不绕过（ADR-047）
            continue
        try:
            gid = int(row["group_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if gid in dropped:
            continue
        out[gid] = sku
    return out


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
                # ⚠️ **画面描述 = match 的 video_description**（ADR-043 决策 1）。
                # ⚠️ **这里不写 color_and_style** —— 它是 chat 的段级描述，
                # 会张冠李戴（RES-046 §4.8）。⚠️ **空就是空**（决策 3），
                # **不退回** color_and_style ⇒ 字幕留空。
                "subtitle": "",
                "start": float(item.get("start", 0.0) or 0.0),
                "end": float(item.get("end", 0.0) or 0.0),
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
                # ⚠️ **画面描述 = match 的 video_description**（ADR-043 决策 1）。
                # ⚠️ **这里不写 color_and_style** —— 它是 chat 的段级描述，
                # 会张冠李戴（RES-046 §4.8）。⚠️ **空就是空**（决策 3）。
                "subtitle": "",
                "start": float(seg.get("start", 0.0) or 0.0),
                "end": float(seg.get("end", 0.0) or 0.0),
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
    return TitleOverlay(**payload)


if __name__ == "__main__":
    raise SystemExit(main())
