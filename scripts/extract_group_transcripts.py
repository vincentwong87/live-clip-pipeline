#!/usr/bin/env python3
"""从 transcript.json 按 group_range 提取每组 ASR 口播原句（本地，零 LLM）。

生成 ``data/work/<unit_id>/recut/scoring/group_transcripts.json``，供 L1 选片标注回显
ASR 原句 —— 比 ``strong_hits``（词库命中）更完整，不受词库匹配准确率限制。

用法：
    uv run python scripts/extract_group_transcripts.py --session 7719888801599179541
    uv run python scripts/extract_group_transcripts.py --all
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _group_transcripts(unit: str) -> dict[str, dict[str, Any]] | None:
    t = _read_json(DATA / "work" / unit / "segments" / "transcript.json")
    if not isinstance(t, dict):
        return None
    sentences = t.get("sentences")
    if not isinstance(sentences, list):
        return None
    q = _read_json(DATA / "work" / unit / "recut" / "scoring" / "quality_score.json")
    if not isinstance(q, dict):
        return None

    out: dict[str, dict[str, Any]] = {}
    for g in q.get("scores") or []:
        gid = g.get("group_id")
        rng = g.get("group_range")
        if not isinstance(gid, int) or not (isinstance(rng, list) and len(rng) == 2):
            continue
        start, end = float(rng[0]), float(rng[1])
        picked: list[str] = []
        for s in sentences:
            if not isinstance(s, dict):
                continue
            try:
                s_start = float(s["start"])
                s_end = float(s["end"])
            except (KeyError, TypeError, ValueError):
                continue
            # 句子与 [start, end] 有交集 ⇒ 属该组
            if s_end > start and s_start < end:
                text = str(s.get("text_corrected") or s.get("text") or "").strip()
                if text:
                    picked.append(text)
        out[str(gid)] = {"transcript": " ".join(picked), "range": [start, end]}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", action="append", default=[], help="场次 ID，可多次")
    ap.add_argument("--all", action="store_true", help="处理 data/work 下全部场次")
    args = ap.parse_args(argv)

    from liveclip.core.workspace import resolve_unit_id

    units = [resolve_unit_id(x) for x in args.session]
    if args.all:
        work = DATA / "work"
        units = [
            p.name for p in sorted(work.iterdir()) if p.is_dir() and not p.name.startswith("_")
        ]
    if not units:
        print("未指定场次，用 --session 或 --all")
        return 1

    for sid in units:
        groups = _group_transcripts(sid)
        if groups is None:
            print(f"[{sid}] 无 transcript.json（源转写缺失），跳过")
            continue
        out_path = DATA / "work" / sid / "recut" / "scoring" / "group_transcripts.json"
        payload = {
            "generated_at": datetime.now(UTC).isoformat(),
            "source": f"data/work/{sid}/segments/transcript.json",
            "groups": groups,
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(out_path)
        empty = sum(1 for v in groups.values() if not v["transcript"])
        print(f"[{sid}] 生成 {len(groups)} 组转写，空转写 {empty} 组 → {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
