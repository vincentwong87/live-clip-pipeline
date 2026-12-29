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
import re
import sys
from pathlib import Path
from typing import Any

from liveclip.copy import (
    fallback_copy_for_group,
    load_fallback_copy_context,
    load_trim_report_rows,
)
from liveclip.core.config import CoverConfig, load_step_config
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
from liveclip.cover import (
    CoverError,
    build_cover_prompt,
    build_cover_prompt_from_attrs,
    cover_lines,
    extract_visual_attrs,
    generate_cover,
    infer_category_hint,
    locate_torso_frame,
    pick_frame,
    resolve_cover_reference,
)
from liveclip.product_resolve import suggest_style_code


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
        "--sku",
        default="",
        help=(
            "款号 —— **封面参考图优先用它的商品图**（ADR-040 决策 2）。"
            "给了就查商品图，没有商品图才回落到切片帧"
        ),
    )
    parser.add_argument(
        "--color",
        default=None,
        help=(
            "成片颜色（商品图变体后缀，如 ``black``）—— "
            "多色款选对变体图，**选错颜色就错**（ADR-040 最可能错的地方 #1）"
        ),
    )
    parser.add_argument(
        "--cover-sec",
        default=None,
        type=float,
        help=(
            "封面帧秒数（**切片帧兜底场景必填**）—— "
            "match 段2 人挑候选帧后反查的秒数（``match_result.json`` 的 ``cover_sec``）。"
            "**物理量兜底已退役**（ADR-040 决策 2），不给会报错"
        ),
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
    parser.add_argument(
        "--config",
        default=Path("config.toml"),
        type=Path,
        help="配置文件路径（读 ``[steps.cover]`` 段）",
    )
    parser.add_argument(
        "--vision",
        action="store_true",
        help=(
            "**双图视觉识别链路**（ADR-041）：商品图 + 直播人台帧 ⇒ "
            "识别具体视觉属性 ⇒ 填进详细 prompt。"
            "**不给这个开关就走旧的「空参数」路径**（颜色/款式描述是空的）"
        ),
    )
    parser.add_argument(
        "--cover-lines",
        default=None,
        help=(
            "**直接给定封面两行文案**（格式 ``主标题|副标题``）—— "
            "**跳过钩子 LLM 生成**。"
            "用途：模型额度不可用时，由对话层按同一套 prompt 口径产出钩子，"
            "脚本只做搬运（与 match manual 档同构）"
        ),
    )
    parser.add_argument(
        "--vision-attrs",
        default=None,
        type=Path,
        help=(
            "**直接给定视觉识别结果**（JSON：``values`` / ``missing`` / ``vague``）"
            "—— **跳过视觉识别 LLM 调用**。用途同 ``--cover-lines``："
            "模型额度不可用时由对话层出识别结果，脚本只做搬运"
        ),
    )
    parser.add_argument(
        "--torso-frames",
        default=6,
        type=int,
        help="定位人台帧时抽几帧候选（默认 6）",
    )
    parser.add_argument(
        "--mode",
        default="manual",
        choices=("manual", "llm"),
        help=(
            "**跟 match 档的 mode 走**（T46）—— 决定「人台帧谁挑」："
            "``manual`` = 人指认（用 --cover-sec，**零 LLM**）/ "
            "``llm`` = M4 挑（抽帧拼网格 → 单问，约 3k token）"
        ),
    )
    # ⚠️ ``--category`` 已退役（任务八 / ADR-041 决策 2）—— 品类 = M4 视觉自判
    #    （三档全列 + 画面语义 hint），整场单一品类会把下装按上装字段识别。
    parser.add_argument(
        "--recut-session",
        default=None,
        help=(
            "选片目录名（如 ``s25``）—— **切片路径来源**。"
            "``copy.json`` 里没有 path 字段，切片要按 group 号从选片目录找："
            "``<root>/work/<unit_id>/recut/group<NN>_素材.mp4``。"
            "不给就用 ``copy.json`` 的 path 字段（1.0 时代才有）"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )
    recut_unit = (
        resolve_unit_id(args.recut_session, config_path=getattr(args, "config", None))
        if args.recut_session
        else None
    )
    recut_work = Workspace(root=args.root, session_id=recut_unit).recut if recut_unit else None

    cfg: CoverConfig | None = None
    try:
        cfg = load_step_config(args.config, "cover", CoverConfig)
    except Exception as exc:  # 配置读不到不该阻断（默认值兜底）
        print(f"⚠️ 读配置失败（用默认值）：{exc}", file=sys.stderr)

    copy_path = ws.segments / "copy.json"
    copies: dict[int, dict[str, Any]] = {}
    if copy_path.exists():
        try:
            copies = _load_copy(copy_path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print(f"硬失败：读取输入失败 —— {exc}", file=sys.stderr)
            return EXIT_FAILED
    else:
        # 条目源已解耦（2026-12-21）：copy.json 只是标题源，缺失降级为空文案索引
        # （无文案的组用卖点词兜底标题），不再硬失败。
        print(
            f"⚠️ 未找到文案索引 {copy_path}（降级为空文案，全部用卖点词兜底标题）",
            file=sys.stderr,
        )

    # ⚠️ **2.0 已无 ``dense.json``**（`backfill_session_segments.py` 明说不读旧版文件）
    # ⇒ 款级清单直接用 ``copy.json``（每条自带 start/end/title/hashtags）。
    # ⚠️ **画面描述 = match 的 video_description**（ADR-043 决策 1）。
    # ⚠️ **copy.json 里本来就没有 color_and_style 字段**（CopyItem/StyleCopy
    # 的 to_dict 都不含它）⇒ 旧代码 ``copy_item.get("color_and_style")``
    # **恒为空串** ⇒ 封面的画面描述其实一直是空的。现在补上真来源。
    descriptions, group_ranges = _load_visual_descriptions(args.root, ws.session_id, recut_unit)

    # ⚠️ **款号从 match_result.json 回绑**（同 package 口径）——
    # copy.json 的 style_code 是空的（款号是**禁传字段**，模型不接触）。
    # 不回绑 ⇒ cover 的 sku 恒空 ⇒ `--vision` 全跳（2026-12-15 实测）。
    matched_skus: dict[int, str] = _matched_skus(recut_work) if recut_work is not None else {}
    # 快手链路（match 退役）：款号走商品反查产物；TikTok 链路无该产物 ⇒ 空串（行为不变）。
    product_sku = suggest_style_code(recut_work.parent) if recut_work is not None else ""
    # ⚠️ **封面帧秒数从 match_result.json 回绑** —— 只有 **manual 档**才有
    # （人填的成片秒数）；llm 档 cover_sec 恒为 None（cover_frame 已退役，任务九C），
    # llm 档定位人台帧走 locate_torso_frame(mode=llm) 在**成片**上重新抽帧让 M4 挑。
    matched_cover_secs: dict[int, float] = (
        _matched_cover_secs(recut_work) if recut_work is not None else {}
    )
    # ⚠️ **同款去重丢弃的组 ⇒ 不出封面**（ADR-038 §4 决策 2「从候选剔除」）。
    # 2026-12-15 真跑实测：group19 与 group17 同款 101-25C10，dedup 已把 19 丢掉，
    # 但 downstream 没人读 dedup ⇒ 19 照样生成了封面。
    dropped_groups: set[int] = (
        dedup_dropped_group_ids(recut_work) if recut_work is not None else set()
    )

    # ⚠️ **条目源解耦**（2026-12-21）：遍历主体 = trimmed/ 精剪成片 ∪ copy.json 的组。
    # 精剪成片是真实成片清单；copy.json 只提供文案（标题源），无文案的组走卖点词兜底。
    recut_root = recut_work
    recut_trimmed_dir = (recut_root / "trimmed") if recut_root is not None else None
    trimmed_clips: dict[int, Path] = {}
    if recut_trimmed_dir is not None and recut_trimmed_dir.exists():
        for clip_path in sorted(recut_trimmed_dir.glob("group*_精剪.mp4")):
            match = _TRIM_CLIP_RE.match(clip_path.name)
            if match:
                trimmed_clips[int(match.group(1))] = clip_path
    if not group_ranges and recut_root is not None:
        group_ranges = load_group_ranges(recut_root)
    trim_rows = load_trim_report_rows(recut_trimmed_dir) if recut_trimmed_dir is not None else []
    hashtag_base, title_max_chars = load_fallback_copy_context(args.config)
    group_ids = sorted(set(trimmed_clips) | set(copies))

    packaged_dir = ws.output
    targets: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for _style_index in group_ids:
        copy_item = copies.get(_style_index)
        if copy_item is None:
            # 无文案 ⇒ 卖点词兜底标题（basis 空）；start 取打分产物 group_range[0]
            group_range = group_ranges.get(_style_index)
            if group_range is None:
                print(f"⏭ 跳过 group{_style_index:02d}：无文案且缺组区间（打分产物无 group_range）")
                continue
            fallback = fallback_copy_for_group(
                _style_index, trim_rows, hashtag_base, title_max_chars=title_max_chars
            )
            raw_tags = fallback.get("hashtags")
            copy_item = {
                "style_index": _style_index,
                "start": float(group_range[0]),
                "end": float(group_range[1]),
                "title": str(fallback.get("title", "") or ""),
                "description": str(fallback.get("description", "") or ""),
                "hashtags": (
                    [str(t) for t in raw_tags] if isinstance(raw_tags, (list, tuple)) else []
                ),
                "specific_tag": str(fallback.get("specific_tag", "") or ""),
                "basis": [],
                "style_code": "",
            }
        # ⚠️ **key 口径 = 打分产物 group_range[0]**（与 run_package 同口径）——
        # copy.json 的 start 是 dense 原值（如 73.11），而打分产物/质检清单把
        # group_range 舍入到 1 位小数（73.1）⇒ 直接用 copy.start 拼 key 会与
        # package 落盘的 `@73.100.mp4` 对不上（实测快手首条出片踩到：73.110 vs 73.100）。
        _key_start = float(copy_item.get("start", 0.0))
        if args.recut_session and group_ranges.get(_style_index) is not None:
            _key_start = float(group_ranges[_style_index][0])
        key = f"{ws.session_id}@{_key_start:.3f}"
        if args.only and key != args.only:
            continue
        if _style_index in dropped_groups:
            print(f"⏭ 跳过 {key}：同款去重已剔除（group{_style_index:02d} 是重复款）")
            continue
        # ⚠️ **封面只跟着成片走**（prompt-03-v2-wrapup 任务三 / T68）：
        # package 已出片（`_packaged/<ledger_key>.mp4` 存在）才做封面，
        # 不再独立按 sku 过滤 / --max-items 截断 ⇒ 封面口径 ≡ 成片口径。
        if not (packaged_dir / f"{key}.mp4").exists():
            print(f"⏭ 跳过 {key}：尚未出片（无 _packaged/{key}.mp4）")
            continue
        visual_description = _visual_description_for(
            descriptions, group_ranges, _style_index, copy_item
        )
        # 切片路径：优先选片产物 ``group<NN>_素材.mp4``，否则回落到全片
        style: dict[str, Any] = {
            "path": str(copy_item.get("path", "")),
            "fabric_term": str(copy_item.get("fabric_term", "")),
            "visual_description": visual_description,
            "group_id": copy_item.get("group_id"),
            "style_index": _style_index,
        }
        if args.recut_session:
            # ⚠️ **优先用精剪成片**（ADR-044 步骤序：trim15+concat 在 cover 之前）
            # —— 封面应从**最终成片**抽帧，不是粗剪素材。缺失才回落素材。
            recut_dir = recut_work
            assert recut_dir is not None
            trimmed_dir = recut_dir / "trimmed"
            trimmed = trimmed_dir / f"group{int(_style_index):02d}_精剪.mp4"
            raw_clip = recut_dir / f"group{int(_style_index):02d}_素材.mp4"
            if trimmed_dir.exists():
                # trim15 跑过 ⇒ 只用精剪成片（没有 = 该组被跳过 ⇒ 不出封面）
                if not trimmed.exists():
                    continue
                style["path"] = str(trimmed)
            else:
                style["path"] = str(raw_clip)
        sku_for_style = (
            str(matched_skus.get(_style_index, "") or "")
            or str(copy_item.get("style_code", "") or "")
            or product_sku
        )
        style["sku"] = sku_for_style
        style["cover_sec"] = matched_cover_secs.get(_style_index)
        # ⚠️ **--vision 下只处理有商品图的条目**（2026-12-15 实测）：
        # `--vision` 的双图识别以商品图作平面细节来源，没商品图（sku 空 /
        # 图库无图）⇒ 整条 `_handle_one` 抛错 ⇒ cover 整体退 1。
        # 而**无 sku 是常态**（match top_n=7，41 组里只有 7 组有 sku）
        # ⇒ 跳过并提示（**不静默**），不让单条拖垮整条链。
        if args.vision:
            _sku = args.sku or sku_for_style
            if resolve_cover_reference(_sku, args.color) is None:
                print(f"⚠️ 跳过 {key}：无商品图（sku={_sku or '空'}）—— --vision 需要商品图")
                continue
        targets.append((key, style, copy_item))

    if not targets:
        print(
            f"没有可处理的款（{'没匹配到 ' + args.only if args.only else '尚无已出片成片'}）",
            file=sys.stderr,
        )
        return EXIT_USAGE

    skipped = 0
    for key, style, copy_item in targets:
        try:
            _handle_one(
                key=key,
                style=style,
                copy_item=copy_item,
                ws=ws,
                root=args.root,
                cover_override=args.cover,
                kaipai_session=args.kaipai_session,
                dry_run=args.dry_run,
                sku=str(style.get("sku", "") or "") or args.sku,
                color=args.color,
                cover_sec=args.cover_sec if args.cover_sec is not None else style.get("cover_sec"),
                cfg=cfg,
                vision=args.vision,
                torso_frames=args.torso_frames,
                mode=args.mode,
                cover_lines_arg=args.cover_lines,
                vision_attrs_path=args.vision_attrs,
            )
        except CoverError as exc:
            # ⚠️ **单条封面失败 = 跳过该组，不拖垮整批**（任务四第 4 点 /
            # T66 教训：group03 无人台帧曾让整条 batch 停在 cover）。
            skipped += 1
            print(f"  ⏭ 跳过 {key}：{exc}", file=sys.stderr)

    if skipped:
        print(f"\n⚠️ 跳过 {skipped} 条（不拖垮整批）")
    print("\n✅ 完成" + ("（dry-run，未调开拍、未扣豆）" if args.dry_run else ""))
    return EXIT_OK


def _handle_one(
    *,
    key: str,
    style: dict[str, Any],
    copy_item: dict[str, Any],
    ws: Workspace,
    root: Path,
    cover_override: Path | None,
    kaipai_session: str,
    dry_run: bool,
    sku: str = "",
    color: str | None = None,
    cover_sec: float | None = None,
    cfg: CoverConfig | None = None,
    vision: bool = False,
    torso_frames: int = 6,
    mode: str = "manual",
    cover_lines_arg: str | None = None,
    vision_attrs_path: Path | None = None,
) -> None:
    """处理一条：定位切片 → 生成两行文案 → 拼提示词 → 选参考图 → 出图。

    **两条链路**（ADR-041）：

    - ``vision=True``（**新**）：商品图 + 直播人台帧 ⇒ **双图视觉识别** ⇒
      具体视觉属性逐项填进详细 prompt ⇒ 出图。
    - ``vision=False``（旧）：``build_cover_prompt`` 的「空参数」路径 ——
      ``color_and_style`` 没颜色 ⇒ 开拍空猜（v1 虚构的根因）。

    **参考图优先级（ADR-040 决策 2）**：sku 商品图（首选）→ 切片帧（兜底）。
    """
    clip = _resolve_clip(str(style.get("path", "")), root)
    if not clip.exists():
        raise CoverError(f"切片不存在 {clip}")

    # ⚠️ **钩子输入是 basis（主播原话卖点），不是 hashtags** ——
    # hashtags 已回填成账号级固定格（ADR-040 决策 4 输入来源演进）。
    basis_rows = copy_item.get("basis", []) or []
    if cover_lines_arg:
        # ⚠️ **对话层产出的钩子**（模型额度不可用时的降级路径）——
        # 口径与 ``cover_lines`` 里的 prompt 一致，脚本只做搬运 + 合规复查。
        lines = _parse_cover_lines(cover_lines_arg)
    else:
        lines = cover_lines(
            str(copy_item.get("title", "")),
            [b for b in basis_rows if isinstance(b, dict)],
        )

    # ── 参考图：商品图优先，切片帧兜底 ──────────────────────────────────
    product_img = resolve_cover_reference(sku, color) if sku else None

    work_dir = ws.clips / "_cover" / key
    torso_img: Path | None = None
    frame_type: str = "人台"
    attrs = None

    if vision:
        if product_img is None:
            raise CoverError(
                "--vision 需要商品图（sku 在图库有图）—— "
                "双图识别的平面细节来源是商品图，没有它整条链路不成立"
            )
        if vision_attrs_path is not None:
            # ⚠️ **对话层产出的识别结果**（模型额度不可用时的降级路径）——
            # 字段框架、品类分派、缺字段硬判都照常走，只是不再调视觉模型。
            attrs = _load_vision_attrs(vision_attrs_path)
            # 人台帧仍留痕（**manual 档 = 零 LLM**，直接取 match 给的秒数）
            if cover_sec is not None:
                torso_img, located_type = locate_torso_frame(
                    clip, work_dir, mode="manual", cover_sec=cover_sec
                )
                frame_type = located_type or frame_type
        else:
            # ① 定位版型参考帧（分层判据：人台首选 → 挂拍/展开次选 → 排除揉皱特写）
            torso_img, raw_frame_type = locate_torso_frame(
                clip,
                work_dir,
                mode=mode,
                cover_sec=cover_sec,
                frame_count=torso_frames,
                model_id=(cfg.vision_model if cfg else "MiniMax-M4"),
                max_tokens=(cfg.vision_max_tokens if cfg else 8000),
                reasoning_effort=(cfg.vision_reasoning_effort if cfg else "low"),
                cell=(cfg.torso_cell_px if cfg else 300),
            )
            if torso_img is None:
                raise CoverError(
                    "定位不到合格帧（人台/挂拍/展开均无，全是揉皱/遮挡/特写）"
                    " —— **不瞎猜**，跳过该组"
                )
            frame_type = raw_frame_type or "其他"
            # ② 双图识别（品类自判 = 三档全列 + 画面语义 hint；非人台帧走保守模板）
            category_hint = infer_category_hint(str(style.get("visual_description", "")))
            attrs = extract_visual_attrs(
                product_img,
                torso_img,
                category_hint=category_hint,
                frame_type=frame_type,
                model_id=(cfg.vision_model if cfg else "MiniMax-M4"),
                max_tokens=(cfg.vision_max_tokens if cfg else 8000),
                reasoning_effort=(cfg.vision_reasoning_effort if cfg else "low"),
            )
        if attrs.missing or attrs.vague:
            print(
                f"  ⚠️ 识别字段缺失={attrs.missing} 模糊={attrs.vague}（不脑补，照标注值出图）",
                file=sys.stderr,
            )
        for issue in attrs.category_issues:
            print(f"  ⚠️ 品类/字段归属异常：{issue}", file=sys.stderr)
        prompt = build_cover_prompt_from_attrs(
            attrs,
            lines[0],
            lines[1],
            category=(attrs.category or None),
            frame_type=frame_type,
        )
        # usage 落盘（ADR-016）
        _write_vision_usage(work_dir, key, attrs, torso_img, frame_type)
    else:
        prompt = build_cover_prompt(
            lines,
            fabric_term=str(style.get("fabric_term", "")),
            # ⚠️ **画面描述 = match 的 video_description**（ADR-043 决策 1）。
            # ⚠️ **不传 color_and_style** —— 红线 3：不退回 chat 的段级描述。
            visual_description=str(style.get("visual_description", "")),
            product_reference=product_img is not None,
        )

    print(f"\n═══ {key} ═══")
    print(f"输入切片：{clip}")
    print(f"两行文案：{lines[0]} / {lines[1]}")
    # ⚠️ **dry-run 预览画面描述来源**（ADR-043 验证方式）
    _description = str(style.get("visual_description", "") or "").strip()
    if _description:
        print(f"画面描述来源 = video_description，值 = {_description}")
    else:
        print(
            f"video_description 空 → 降级为只写 fabric_term + 卖点（面料：{style.get('fabric_term', '') or '（无）'}）"
        )
    print(f"参考图：{'商品图 ' + str(product_img) if product_img else '切片帧（兜底）'}")
    if torso_img is not None:
        print(f"参考帧（{frame_type}）：{torso_img}")
    if attrs is not None:
        print(f"品类（M4 自判）：{attrs.category or '未识别（按上装兜底）'}")
        for field, value in attrs.values.items():
            print(f"  · {field}: {value}")
    print("提示词全文：")
    print("-" * 60)
    print(prompt)
    print("-" * 60)

    if dry_run:
        return

    if product_img is not None:
        reference = product_img
    else:
        # ⚠️ **物理量兜底已退役**（ADR-040 决策 2）—— 切片帧场景必须显式给秒数
        reference = pick_frame(clip, work_dir / "source.jpg", cover_sec=cover_sec)
    print(f"参考图落盘：{reference}")

    dest = cover_override or (ws.output / f"{key}.cover.jpg")
    out = generate_cover(
        reference,
        prompt,
        dest,
        work_dir=work_dir,
        session_id=kaipai_session,
    )
    print(f"✅ 封面已落盘：{out}")


def _parse_cover_lines(raw: str) -> tuple[str, str]:
    """解析 ``主标题|副标题`` ⇒ 两行文案（**对话层产出的钩子**）。

    ⚠️ **仍要过合规红线** —— 与 LLM 生成路径同一把尺子
    （:func:`liveclip.copy.scan_risk`），命中即停**不静默改写**。
    """
    from liveclip.copy import scan_risk

    title, _, subtitle = raw.partition("|")
    title = title.strip()
    subtitle = subtitle.strip()
    if not title or not subtitle:
        raise CoverError("--cover-lines 格式为「主标题|副标题」，两行都不能空")
    hits = scan_risk(f"{title} {subtitle}")
    if hits:
        raise CoverError("封面文案命中合规红线（**不静默改写**，需人决定）：" + "、".join(hits))
    return title, subtitle


def _load_vision_attrs(path: Path) -> Any:
    """读对话层产出的视觉识别结果 ⇒ :class:`VisualAttrs`。

    格式 = ``{"values": {...}, "missing": [...], "vague": [...]}``
    （与 :meth:`VisualAttrs.to_dict` 同构）。
    """
    from liveclip.cover import VisualAttrs

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CoverError(f"视觉识别结果读取失败 —— {exc}") from exc
    if not isinstance(payload, dict):
        raise CoverError("视觉识别结果根节点必须是对象")
    return VisualAttrs.from_dict(payload)


def _write_vision_usage(
    work_dir: Path,
    key: str,
    attrs: Any,
    torso_img: Path | None,
    frame_type: str = "人台",
) -> Path:
    """把视觉识别结果 + token 用量落盘（ADR-016）。

    ⚠️ **不落款号** —— 识别结果里没有款号，禁传红线在本地文件层面也守得住。
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    payload = attrs.to_dict()
    payload["torso_frame"] = str(torso_img) if torso_img else ""
    payload["frame_type"] = frame_type
    out = work_dir / "vision_attrs.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def _resolve_clip(raw_path: str, root: Path) -> Path:
    """把 ``dense.json`` 里的切片路径解析成可用的绝对路径。

    ⚠️ ``dense.json`` 里的 path 是**相对仓库根**的（如
    ``data/work/tt_20261207/clips/_dense/676-718/clip_06.mp4``），而 ``--root``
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


def _matched_cover_secs(recut_dir: Path) -> dict[int, float]:
    """读匹配结果 → ``{组号: 封面帧秒数}``（**manual 档**成片秒数；llm 档恒空）。

    ⚠️ 只认 ``cover_sec`` 非空的行 —— llm 档记录里 ``cover_sec`` 恒为 None
    （cover_frame 已退役，任务九C），空 dict 时 llm 档走 M4 成片抽帧网格定位。
    """
    path = recut_dir / "match" / "match_result.json"
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    dropped = dedup_dropped_group_ids(recut_dir)
    out: dict[int, float] = {}
    for row in payload.get("groups", []) or []:
        if not isinstance(row, dict):
            continue
        raw = row.get("cover_sec")
        if raw is None:
            continue
        try:
            gid = int(row["group_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if gid in dropped:
            continue
        out[gid] = float(raw)
    return out


def _matched_skus(recut_dir: Path) -> dict[int, str]:
    """读匹配结果 → ``{组号: 款号}``（**与 ``run_package._matched_skus`` 同口径**）。

    ⚠️ 放行 ``confirmed`` + ``out_of_library``（库外组，款号记「待确认」占位，
    B-5 / 2026-12-20 定案）；``manual_pending`` / ``needs_confirm`` 等维持人工
    关口跳过（ADR-047）—— 不猜款号、不绕过人工确认。

    ⚠️ cover 侧 sku 用于 ``resolve_cover_reference`` 查商品图 ——「待确认」查不到
    图：默认（开拍）模式走切片帧兜底，``--vision`` 模式无商品图会被跳过（预期行为）。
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
            # 库外：款号库里无此款 ⇒ 照常出封面，款号记「待确认」占位（B-5）
            sku = "待确认"
        else:
            # manual_pending / needs_confirm 等：维持人工关口，不绕过（ADR-047）
            continue
        try:
            gid = int(row["group_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if gid in dropped:
            continue
        out[gid] = sku
    return out


_TRIM_CLIP_RE = re.compile(r"^group(\d+)_精剪\.mp4$")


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


def _load_visual_descriptions(
    root: Path,
    session: str,
    recut_session: str | None,
) -> tuple[dict[int, Any], dict[int, tuple[float, float]]]:
    """读 match 的画面描述 + 打分产物的组区间（ADR-043）。

    ⚠️ **候选目录**：选片目录名（``--recut-session``）+ 场次 ID（match 落盘处）
    —— 谁有 match 结果用谁。

    :return: ``(画面描述表, 组区间表)``；都没有 ⇒ ``({}, {})``
    """
    from liveclip.core.workspace import Workspace as _Ws

    candidates = [_Ws(root=root, session_id=resolve_unit_id(session)).recut]
    if recut_session:
        candidates.insert(0, _Ws(root=root, session_id=resolve_unit_id(recut_session)).recut)
    for recut_dir in candidates:
        descriptions = load_visual_descriptions(recut_dir / MATCH_RESULT_REL)
        if descriptions:
            return descriptions, load_group_ranges(recut_dir)
    return {}, {}


def _visual_description_for(
    descriptions: dict[int, Any],
    group_ranges: dict[int, tuple[float, float]],
    style_index: int,
    copy_item: dict[str, Any],
) -> str:
    """取某款的画面描述 —— **空就是空**（ADR-043 决策 3）。

    ⚠️ **对齐口径**：
    - **2.0 组级**（``--recut-session``）⇒ ``style_index`` **==** match 的
      ``group_id`` ⇒ **按组号**取。
    - **1.0 预选** ⇒ 款序号与组号**不同源** ⇒ **按时间区间**取。
    """
    if style_index > 0:
        text = resolve_by_index(descriptions, style_index)
        if text:
            return text
    if group_ranges:
        start = copy_item.get("start")
        end = copy_item.get("end")
        if start is not None and end is not None:
            return resolve_by_time(descriptions, group_ranges, float(start), float(end))
    return ""


if __name__ == "__main__":
    raise SystemExit(main())
