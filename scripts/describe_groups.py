#!/usr/bin/env python3
"""逐组画面描述（L1 选片标注辅助）。

给缺少 ``video_description`` 的候选片段组补一句画面语义描述：
- 从 ``groupNN_素材.mp4`` 均匀抽 N 帧（ffmpeg，抽帧即缩图省 token）
- 调 MiniMax-M4 客观描述画面（effort=low，只描述不判卖点）
- 合并 match 已有的描述，落 ``scoring/group_descriptions.json``

用法：
    uv run python scripts/describe_groups.py --session 7719888801599179541
    uv run python scripts/describe_groups.py --all --dry-run
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from liveclip.core.ffmpeg import run_ffmpeg
from liveclip.core.probe import probe
from liveclip.core.workspace import Workspace, iter_work_units, resolve_unit_id
from liveclip.match import MatchError, call_llm_with_usage

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

MODEL = "MiniMax-M4"
FRAMES = 6
MAX_SIDE = 1024  # 缩图最长边，省 token
MAX_TOKENS = 8000  # ADR-007：M4 带推理，上限撞线会 finish_reason=length 空返回
REASONING_EFFORT = "low"

PROMPT = (
    "这是香云纱女装直播中一段口播的按时间顺序画面（帧）。"
    "用一句中文客观描述画面里的衣服：款式、主色调、图案纹样、领型版型、主播上身还是人台展示。"
    "只描述可见内容，不推断卖点、不评价。直接输出一句，不超过 60 字。"
)


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _b64(path: Path) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _extract_frames(mp4: Path, n: int, dur: float) -> list[Path]:
    interval = max(dur / n, 0.5)
    tmp = Path(tempfile.mkdtemp(prefix="desc_"))
    pattern = tmp / "f_%02d.jpg"
    run_ffmpeg(
        [
            "-i",
            str(mp4),
            "-vf",
            f"fps=1/{interval:.4f},scale=-2:{MAX_SIDE}",
            "-q:v",
            "3",
            "-y",
            str(pattern),
        ],
        timeout=300.0,
    )
    return sorted(tmp.glob("f_*.jpg"))[:n]


def _describe(mp4: Path) -> tuple[str, dict[str, Any]]:
    info = probe(mp4)
    if info.duration_seconds <= 0:
        return "", {"error": "no_duration"}
    frames = _extract_frames(mp4, FRAMES, info.duration_seconds)
    if not frames:
        return "", {"error": "no_frames"}
    parts: list[dict[str, Any]] = [{"type": "text", "text": PROMPT}]
    parts += [{"type": "image_url", "image_url": {"url": _b64(f)}} for f in frames]
    content, usage = call_llm_with_usage(
        parts,
        model_id=MODEL,
        max_tokens=MAX_TOKENS,
        reasoning_effort=REASONING_EFFORT,
    )
    return content.strip(), asdict(usage)


def _ws(sid: str) -> Workspace:
    return Workspace(root=DATA, session_id=sid)


def _all_groups(ws: Workspace) -> list[int]:
    q = _read_json(ws.recut / "scoring" / "quality_score.json")
    if not isinstance(q, dict):
        return []
    out = [g["group_id"] for g in (q.get("scores") or []) if isinstance(g.get("group_id"), int)]
    return sorted(out)


def _existing(ws: Workspace) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    m = _read_json(ws.recut / "match" / "match_result.json")
    if isinstance(m, dict):
        for g in m.get("groups") or []:
            if (
                isinstance(g, dict)
                and isinstance(g.get("group_id"), int)
                and g.get("video_description")
            ):
                out[str(g["group_id"])] = {
                    "video_description": g["video_description"],
                    "source": "match",
                }
    gd = _read_json(ws.recut / "scoring" / "group_descriptions.json")
    if isinstance(gd, dict):
        for k, v in (gd.get("groups") or {}).items():
            if isinstance(v, dict) and v.get("source") == "describe" and v.get("video_description"):
                out[str(k)] = v
    return out


def _write(ws: Workspace, groups: dict[str, dict[str, Any]]) -> None:
    out_path = ws.recut / "scoring" / "group_descriptions.json"
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "model": MODEL,
        "frames_per_group": FRAMES,
        "groups": groups,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", action="append", default=[], help="unit_id / 场次 ID，可多次")
    ap.add_argument("--all", action="store_true", help="处理 data/work 下全部场次（recut）")
    ap.add_argument("--dry-run", action="store_true", help="只列缺描述组，不调 LLM")
    args = ap.parse_args(argv)

    sids = [resolve_unit_id(x) for x in args.session]
    if args.all:
        sids = [
            u
            for u in iter_work_units(DATA)
            if (_ws(u).recut / "scoring" / "quality_score.json").is_file()
        ]
    if not sids:
        print("未指定场次，用 --session 或 --all")
        return 1

    total_in = total_out = 0
    for sid in sids:
        ws = _ws(sid)
        groups = _all_groups(ws)
        existing = _existing(ws)
        missing = [g for g in groups if str(g) not in existing]
        print(f"[{sid}] 共 {len(groups)} 组，已有描述 {len(existing)}，待补 {len(missing)}")
        if args.dry_run:
            print("  待补:", missing)
            continue
        for gid in missing:
            mp4 = ws.recut / f"group{gid:02d}_素材.mp4"
            if not mp4.is_file():
                print(f"  [skip] group{gid} 缺素材 mp4")
                continue
            try:
                text, usage = _describe(mp4)
            except MatchError as exc:
                print(f"  [fail] group{gid}: {exc}")
                continue
            if not text:
                print(f"  [fail] group{gid}: {usage.get('error')}")
                continue
            existing[str(gid)] = {"video_description": text, "source": "describe", "usage": usage}
            i = usage.get("input_tokens", 0)
            o = usage.get("output_tokens", 0)
            total_in += i
            total_out += o
            print(f"  group{gid:>2}: in={i} out={o} | {text[:36]}")
        _write(ws, existing)
    print(f"合计 input={total_in} output={total_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
