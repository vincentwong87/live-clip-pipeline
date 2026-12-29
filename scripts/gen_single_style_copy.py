#!/usr/bin/env python
"""**一次性**：给「四经绞罗小衫」（101-25B31）补固定 5 格文案。

⚠️ **为什么需要它**：这个款在视频 62 分钟处（3721.5s），**不在本次 subclip
范围** ⇒ ``run_copy.py`` / ``run_step.py subcopy`` 的款级入口跑不到它
（它们按本次 dense/子片段组生成）。

⇒ 本脚本**复用既有接口**（``build_style_prompt`` + ``parse_style_response``
+ ``make_usage_client``），构造一个**单组** :class:`StyleMaterial`（素材取
transcript 里 3721.5s 起的口播原句），走**真 LLM 生成**，产出固定 5 格文案。

⚠️ **不改任何既有代码**（只读既有模块 + 写目标 meta 的 4 个字段）。

用法::

    uv run python scripts/gen_single_style_copy.py --session 7716544547778398996 \\
        --key 7716544547778398996@3721.500 --sku 101-25B31 \\
        --start 3721.5 --end 3763.4 [--apply]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from liveclip.copy import (
    MaterialSentence,
    SellingPointRef,
    StyleMaterial,
    build_style_prompt,
    make_usage_client,
    merge_hashtags,
    parse_style_response,
)
from liveclip.core.config import SubCopyConfig, load_step_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="单款文案生成（既有接口复用，不改既有代码）")
    parser.add_argument("--root", default="data", type=Path)
    parser.add_argument("--config", default=Path("config.toml"), type=Path)
    parser.add_argument("--session", required=True)
    parser.add_argument("--key", required=True, help="成片 key（如 <sid>@<start>）")
    parser.add_argument("--sku", required=True)
    parser.add_argument("--start", type=float, required=True, help="组起始秒（绝对）")
    parser.add_argument("--end", type=float, required=True, help="组结束秒（绝对）")
    parser.add_argument("--style-index", type=int, default=42)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="**写进 meta**（默认只打印，不写）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    from liveclip.core.workspace import resolve_unit_id

    unit = resolve_unit_id(args.session, config_path=args.config)
    transcript_path = args.root / "work" / unit / "segments" / "transcript.json"
    if not transcript_path.exists():
        print(f"硬失败：找不到 transcript {transcript_path}", file=sys.stderr)
        return 2
    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
    sentences = transcript.get("sentences", [])

    # ⚠️ **只用组区间内的口播句**（同 subcopy 的取材口径）
    picked: list[MaterialSentence] = []
    for s in sentences:
        start = float(s.get("start", 0) or 0)
        end = float(s.get("end", 0) or 0)
        if end < args.start or start > args.end:
            continue
        text = str(s.get("text_corrected") or s.get("text") or "").strip()
        if not text:
            continue
        picked.append(MaterialSentence(start=start, end=end, text=text))
    if not picked:
        print(f"硬失败：{args.start}-{args.end}s 区间内没有口播句", file=sys.stderr)
        return 2
    print(f"取材：{len(picked)} 句口播原话（{args.start}-{args.end}s）")

    cfg: SubCopyConfig = load_step_config(args.config, "subcopy", SubCopyConfig)
    print(f"模型：{cfg.model} | max_tokens={cfg.max_tokens} | effort={cfg.reasoning_effort}")

    material = StyleMaterial(
        style_index=args.style_index,
        segment_id=0,
        start=args.start,
        end=args.end,
        # ⚠️ 卖点词**照抄主播原话**，不发挥
        selling_points=("版型", "合体", "显瘦", "四经绞罗"),
        sentences=tuple(picked),
        point_refs=(
            SellingPointRef(word="版型", start=args.start, end=args.end, weight=3),
            SellingPointRef(word="显瘦", start=args.start, end=args.end, weight=2),
            SellingPointRef(word="四经绞罗", start=args.start, end=args.end, weight=2),
        ),
    )

    prompt = build_style_prompt(
        material,
        language="zh-Hans",
        hashtag_base=cfg.hashtag_base,
    )
    print(f"prompt 长度：{len(prompt)} 字符")

    client = make_usage_client(
        cfg.model,
        max_tokens=cfg.max_tokens,
        reasoning_effort=cfg.reasoning_effort or None,
    )
    try:
        raw, usage = client(prompt)
    except Exception as exc:
        print(f"LLM 调用失败（留档交人，不反复撞）：{exc}", file=sys.stderr)
        return 2

    print(f"usage：{usage}")
    print("---- 模型原始输出 ----")
    print(raw[:1200])
    print("----------------------")

    try:
        style = parse_style_response(raw, args.style_index)
    except Exception as exc:
        print(f"输出解析失败（留档交人）：{exc}", file=sys.stderr)
        return 2

    # ⚠️ **固定格本地拼**（ADR-017）—— 与 `subcopy.py` 同一路径：
    # parse 只带出 `specific_tag`，最终 hashtags = 固定格 + 特有词。
    final_tags = merge_hashtags(style.specific_tag, cfg.hashtag_base)

    print(f"title       = {style.title}")
    print(f"description = {style.description}")
    print(f"specific_tag= {style.specific_tag}")
    print(f"hashtags    = {list(final_tags)}")

    # ⚠️ **红线**：title 和 hashtags 都不得出现「省」（制版词，用户明确禁）
    banned = "省"
    hits = []
    if banned in style.title:
        hits.append("title")
    if banned in style.description:
        hits.append("description")
    if any(banned in t for t in final_tags):
        hits.append("hashtags")
    if hits:
        print(f"❌ 含禁词「{banned}」：{hits} —— 不写盘，留档交人", file=sys.stderr)
        return 2
    print(f"✅ 禁词「{banned}」检查通过")

    if not args.apply:
        print("\n（未加 --apply：meta 未改动）")
        return 0

    meta_path = args.root / "output" / unit / f"{args.key}.json"
    if not meta_path.exists():
        print(f"硬失败：找不到 meta {meta_path}", file=sys.stderr)
        return 2
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    # ⚠️ **只改 4 个字段**，其余一个都不动
    meta["title"] = style.title
    meta["description"] = style.description
    meta["hashtags"] = list(final_tags)
    meta["specific_tag"] = style.specific_tag
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"✅ 已写进 meta：{meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
