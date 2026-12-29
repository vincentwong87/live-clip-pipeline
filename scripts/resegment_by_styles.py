#!/usr/bin/env python
"""按 chat **卖点密集区间**重切（本地 ffmpeg，0 豆）。

**目标区间 = ``selling_point_dense_range``**（不是 style 区间）。

⚠️ 为什么不是 style 区间（用户 2026-12-08 定）：style 区间是「主播讲这款的
全部时间」—— 实测 17 款中位 66s、10/17 超 60s、最长 389s。而成片要的是
**卖点密集段**，实测 dense_range 5–50s、中位 28s。

**仍从 ``raw/<session>.mp4`` 切**（不从 ``_styles/`` 的片段再切）——
三条理由见下：二次有损压缩、时间轴误差累积、raw 是唯一无损源。

**保留 ``_styles/`` 目录不动** —— 它是 style 区间全貌的证据，本轮要能对照。

**从 ``raw/<session>.mp4`` 切，不从 ``_pending/`` 的段 clip 切。** 三条理由：

1. **避免二次有损压缩** —— 段 clip 已重编码过一次（实测 113MB/354s ≈ 0.32MB/s，
   raw 为 0.234MB/s）。再切就是第二次有损，而款边界切点必须精确。
2. **避免时间轴误差累积** —— 段 clip 的起止经过环节 2 取整（段10 目录名
   ``3376-3636`` vs plan 的 ``3376-3635.987``），从它再切会带上这段偏差。
3. **raw 是唯一无损源** —— 款边界是秒级精度，直接对 raw 切最干净。

**产出落点**：``clips/<session>/_dense/<起>-<止>/clip_NN.mp4``
（与 ``_pending/``（环节 2 粗切）、``_styles/``（style 区间）三者分开，
避免混淆三套粒度）。

**输入**：``segments/<session>/styles.json``（上一轮的 style 区间清单）。

用法::

    uv run python scripts/resegment_by_styles.py --session 20261207
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from liveclip.core.workspace import Workspace, resolve_unit_id
from liveclip.cut import CutError, cut_clip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按 chat 款边界重切（从 raw）")
    parser.add_argument("--root", default="data", type=Path)
    parser.add_argument("--session", required=True)
    parser.add_argument("--preset", default="veryfast")
    parser.add_argument("--crf", default=20, type=int)
    parser.add_argument("--dry-run", action="store_true", help="只列计划，不切")
    args = parser.parse_args(argv)

    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )
    seg_dir = ws.segments
    analysis_path = seg_dir / "analysis.json"
    if not analysis_path.exists():
        print(f"硬失败：缺少 {analysis_path}", file=sys.stderr)
        return 1

    payload = json.loads(analysis_path.read_text(encoding="utf-8"))
    styles = payload.get("styles", []) or []
    if not styles:
        print("硬失败：analysis.json 里没有 styles", file=sys.stderr)
        return 1

    source = ws.raw / f"{ws.session_id}.mp4"
    if not source.exists():
        print(f"硬失败：缺少源回放 {source}", file=sys.stderr)
        return 1

    out_root = ws.clips / "_dense"
    manifest: list[dict[str, Any]] = []
    failed = 0

    for index, style in enumerate(styles, start=1):
        style_start = float(style["start"])
        style_end = float(style["end"])
        style_duration = float(style.get("duration", style_end - style_start))

        # ⚠️ 切的是**卖点密集区间**，不是 style 区间
        dense = style.get("selling_point_dense_range")
        if not (isinstance(dense, (list, tuple)) and len(dense) >= 2):
            print(f"⚠️ 款{index:02d} 无 selling_point_dense_range，跳过", file=sys.stderr)
            continue
        start = float(dense[0])
        end = float(dense[1])
        dense_duration = end - start
        label = f"{start:.0f}-{end:.0f}"
        dest_dir = out_root / label
        filename = f"clip_{index:02d}"

        print(
            f"▶  款{index:02d} dense[{start:.0f}-{end:.0f}] {dense_duration:.0f}s "
            f"(style {style_start:.0f}-{style_end:.0f} {style_duration:.0f}s) "
            f"{(style.get('fabric_term') or '')[:20]}"
        )
        if args.dry_run:
            manifest.append(
                {
                    "index": index,
                    "start": start,
                    "end": end,
                    "duration": round(dense_duration, 3),
                    "path": str(dest_dir / f"{filename}.mp4"),
                }
            )
            continue

        try:
            result = cut_clip(
                source,
                dest_dir,
                start=start,
                end=end,
                filename=filename,
                reencode=True,
                preset=args.preset,
                crf=args.crf,
                audio_codec="aac",
            )
        except CutError as exc:
            failed += 1
            print(f"   ❌ {exc}", file=sys.stderr)
            continue

        print(f"   ✅ {result.duration:.1f}s  {result.bytes // 1024}KB → {result.path}")
        manifest.append(
            {
                "index": index,
                # 重切后的片段 = 卖点密集区间
                "start": start,
                "end": end,
                "duration": round(result.duration, 3),
                "dense_seconds": round(dense_duration, 3),
                "path": str(result.path),
                # ⚠️ **原 style 区间长度** —— 衡量「主推程度」，与 dense 长度不同信号
                "style_start": style_start,
                "style_end": style_end,
                "style_duration": round(style_duration, 3),
                "fabric_term": style.get("fabric_term") or "",
                "color_and_style": style.get("color_and_style") or "",
                "carried_or_worn": style.get("carried_or_worn") or "",
                "selling_point_dense_range": style.get("selling_point_dense_range"),
                # ⚠️ 段级款号**不继承**（ADR-013 决策 7.4）
                "style_code": "",
            }
        )

    if not args.dry_run:
        manifest_path = seg_dir / "dense.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "session": ws.session_id,
                    "source": str(source),
                    "timeline": "全场绝对秒",
                    "note": (
                        "按 selling_point_dense_range 重切。dense_seconds = 卖点密集区间长度（=片段时长）；"
                        "style_duration = 原 style 区间长度（主推程度）。两者是不同信号。"
                        "style_code 一律留空 —— 段级款号不得复制给拆出的所有款（ADR-013 决策 7.4）"
                    ),
                    "styles": manifest,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"\n清单 → {manifest_path}（{len(manifest)} 款，失败 {failed}）")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
