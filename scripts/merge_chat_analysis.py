#!/usr/bin/env python
"""合并各段 chat 分析成全场 ``analysis.json``（ADR-013 决策 7.2）。

**时间轴平移**：``absolute = relative + 段.start``。
``analysis.json`` **只存全场绝对秒** —— 下游不再做换算，避免两套口径混算。

**段级原始文件保留**（``analysis_segNN.json``，相对秒）—— 证据不丢，
出问题能回溯每段的原始标注。

用法::

    uv run python scripts/merge_chat_analysis.py --session 20261207
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from liveclip.core.workspace import Workspace, resolve_unit_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="合并段级 chat 分析（时间轴平移）")
    parser.add_argument("--root", default="data", type=Path)
    parser.add_argument("--session", required=True)
    args = parser.parse_args(argv)

    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )
    seg_dir = ws.segments
    plan_path = seg_dir / "plan.json"
    if not plan_path.exists():
        print(f"硬失败：缺少 {plan_path}", file=sys.stderr)
        return 1

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    segments = plan["ledger"]["segments"]

    merged_segments: list[dict[str, Any]] = []
    merged_styles: list[dict[str, Any]] = []
    merged_empty: list[dict[str, Any]] = []
    style_index = 0
    covered: list[int] = []

    for index, seg in enumerate(segments, start=1):
        path = seg_dir / f"analysis_seg{index:02d}.json"
        if not path.exists():
            # 段01 首跑时用的是 analysis.json（还没分段落盘）—— 兼容它
            legacy = seg_dir / "analysis.json"
            if index == 1 and legacy.exists():
                payload = json.loads(legacy.read_text(encoding="utf-8"))
                if payload.get("_source", {}).get("segment_index") == 1:
                    path = legacy
                else:
                    print(f"⚠️ 段{index:02d} 缺 {path.name}，跳过", file=sys.stderr)
                    continue
            else:
                print(f"⚠️ 段{index:02d} 缺 {path.name}，跳过", file=sys.stderr)
                continue
        else:
            payload = json.loads(path.read_text(encoding="utf-8"))
        source = payload.get("_source", {})
        offset = float(source.get("segment_start", seg["start"]))

        for item in payload.get("segments", []) or []:
            merged_segments.append(
                {
                    "start": round(float(item["start"]) + offset, 3),
                    "end": round(float(item["end"]) + offset, 3),
                    "category": item.get("category", ""),
                    "summary": item.get("summary", ""),
                }
            )

        for item in payload.get("styles", []) or []:
            style_index += 1
            entry = {
                "style_index": style_index,
                "start": round(float(item["start"]) + offset, 3),
                "end": round(float(item["end"]) + offset, 3),
                "fabric_term": item.get("fabric_term", ""),
                "color_and_style": item.get("color_and_style", ""),
                "carried_or_worn": item.get("carried_or_worn", ""),
            }
            dense = item.get("selling_point_dense_range")
            if isinstance(dense, (list, tuple)) and len(dense) >= 2:
                entry["selling_point_dense_range"] = [
                    round(float(dense[0]) + offset, 3),
                    round(float(dense[1]) + offset, 3),
                ]
            else:
                entry["selling_point_dense_range"] = None
            # 段级款号**不继承**（ADR-013 决策 7.4）—— 哪一款继承由人工判断
            merged_styles.append(entry)

        for item in payload.get("empty_frames", []) or []:
            merged_empty.append(
                {
                    "start": round(float(item["start"]) + offset, 3),
                    "end": round(float(item["end"]) + offset, 3),
                }
            )

        covered.append(index)

    merged_segments.sort(key=lambda x: x["start"])
    merged_styles.sort(key=lambda x: x["start"])
    merged_empty.sort(key=lambda x: x["start"])

    out = {
        "segments": merged_segments,
        "styles": merged_styles,
        "empty_frames": merged_empty,
        "_meta": {
            "session": ws.session_id,
            "timeline": "**全场绝对秒**（ADR-013 决策 7.2）",
            "merged_from": [f"analysis_seg{i:02d}.json" for i in covered],
            "covered_segments": covered,
            "total_duration": plan["ledger"].get("total_duration"),
            "style_count": len(merged_styles),
            "note": "段级款号未继承到款级（ADR-013 决策 7.4）—— 人工判断哪一款继承",
        },
    }
    out_path = seg_dir / "analysis.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"✅ 合并 {len(covered)} 段 → {out_path}")
    print(
        f"   segments={len(merged_segments)} styles={len(merged_styles)} empty={len(merged_empty)}"
    )
    if merged_styles:
        print(f"   款时间轴: {merged_styles[0]['start']:.0f}–{merged_styles[-1]['end']:.0f}s")
    missing = [i for i in range(1, len(segments) + 1) if i not in covered]
    if missing:
        print(f"   ⚠️ 未覆盖段: {missing}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
