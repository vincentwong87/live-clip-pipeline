#!/usr/bin/env python3
"""771654 口播转写重建：从切片素材本地重跑 ASR（SenseVoice，CPU，零豆）。

背景：771654 源视频已失效、``segments/transcript.json`` 丢失，但切片素材还在
``data/work/<unit_id>/recut/_work/gNN/``。本脚本对其本地重跑 ASR，落成与 771988 同结构的
``data/work/<unit_id>/recut/scoring/group_transcripts.json``（读取侧 ``_group_transcripts`` 零改动复用）。

素材选择（每组）：
1. 优先 unit 级拼接 mp4：``gNN/groupNN_素材_uMM.mp4``（自然排序）
2. 缺 unit 级 mp4 的组 ⇒ 用该组全部 unit 目录下的 p 段 mp4（``gNN/unitMM/*.mp4``，自然排序）

取舍：**不做时间轴对齐**（p 段时间戳是去静音后的相对时间，与 group_range 原始
时间轴对不上）；``range`` 直接取 ``scoring/quality_score.json`` 的 ``group_range``
（参考标签）。转写文本取 ``AsrResult.text_corrected``（含 STD-005 词表层校正）。

用法：
    uv run python scripts/reasr_771654.py
    uv run python scripts/reasr_771654.py --root data --session 7716544547778398996
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from liveclip.asr import AsrError, extract_audio, transcribe_many
from liveclip.glossary import load_glossary

DEFAULT_ROOT = Path("data")
DEFAULT_SESSION = "7716544547778398996"
DEFAULT_GLOSSARY = Path("docs/standards/005-fabric-glossary.md")
DEFAULT_MODEL_ID = "iic/SenseVoiceSmall"
SOURCE_TEMPLATE = "data/work/{sid}/recut/_work/*（本地重跑 ASR，源视频失效）"


def _natural_key(name: str) -> tuple[Any, ...]:
    """自然排序 key（u2 < u10；数字段按 int 比较）。"""
    parts = re.split(r"(\d+)", name)
    return tuple(int(part) if part.isdigit() else part for part in parts)


def _collect_group_audio(group_dir: Path) -> tuple[list[Path], str]:
    """返回 ``(音频文件列表, 形态)``：优先 unit 级 mp4，缺则用全部 p 段 mp4。"""
    unit_mp4 = sorted(
        (p for p in group_dir.glob("*.mp4") if p.is_file()),
        key=lambda p: _natural_key(p.name),
    )
    if unit_mp4:
        return unit_mp4, "unit"
    parts = [p for p in group_dir.glob("unit*/*.mp4") if p.is_file()]
    parts.sort(key=lambda p: _natural_key(p.relative_to(group_dir).as_posix()))
    return parts, "parts"


def _load_ranges(scoring_dir: Path) -> dict[str, list[float]]:
    quality = json.loads((scoring_dir / "quality_score.json").read_text(encoding="utf-8"))
    ranges: dict[str, list[float]] = {}
    for row in quality.get("scores", []):
        if not isinstance(row, dict):
            continue
        gid = row.get("group_id")
        rng = row.get("group_range")
        if isinstance(gid, int) and isinstance(rng, list) and len(rng) == 2:
            ranges[str(gid)] = [float(rng[0]), float(rng[1])]
    return ranges


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="771654 本地重跑 ASR 重建每组口播转写")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="data 根目录（默认 data）")
    parser.add_argument("--session", default=DEFAULT_SESSION, help="场次 ID")
    parser.add_argument(
        "--glossary",
        type=Path,
        default=DEFAULT_GLOSSARY,
        help="术语表路径（STD-005，用于词表层校正）",
    )
    parser.add_argument("--model-id", default=DEFAULT_MODEL_ID, help="ASR 模型 ID")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="输出路径（默认 <root>/work/<unit>/recut/scoring/group_transcripts.json）",
    )
    args = parser.parse_args(argv)

    from liveclip.core.workspace import resolve_unit_id

    sid = resolve_unit_id(args.session)
    recut_dir = args.root / "work" / sid / "recut"
    work_dir = recut_dir / "_work"
    scoring_dir = recut_dir / "scoring"
    if not work_dir.is_dir():
        print(f"错误：素材目录不存在：{work_dir}", file=sys.stderr)
        return 1
    if not (scoring_dir / "quality_score.json").is_file():
        print(f"错误：缺 quality_score.json：{scoring_dir}", file=sys.stderr)
        return 1

    ranges = _load_ranges(scoring_dir)
    group_dirs = sorted(
        (d for d in work_dir.iterdir() if d.is_dir() and re.fullmatch(r"g\d+", d.name)),
        key=lambda d: int(d.name[1:]),
    )
    if not group_dirs:
        print(f"错误：{work_dir} 下没有 gNN 组目录", file=sys.stderr)
        return 1

    group_files: dict[int, list[Path]] = {}
    group_forms: dict[int, str] = {}
    for gdir in group_dirs:
        gid = int(gdir.name[1:])
        files, form = _collect_group_audio(gdir)
        group_files[gid] = files
        group_forms[gid] = form

    glossary = load_glossary(args.glossary) if args.glossary else None
    began = time.monotonic()

    with tempfile.TemporaryDirectory(prefix="reasr-771654-") as tmp_name:
        tmp = Path(tmp_name)
        # (gid, mp4, wav) 按组号 + 文件顺序排列
        mapping: list[tuple[int, Path, Path]] = []
        for gid in sorted(group_files):
            for idx, mp4 in enumerate(group_files[gid]):
                wav = tmp / f"g{gid:02d}_{idx:03d}.wav"
                extract_audio(mp4, wav, sample_rate=16000)
                mapping.append((gid, mp4, wav))
        print(f"[extract] {len(mapping)} 个音频素材 → wav 完成（{time.monotonic() - began:.1f}s）")

        texts: dict[int, str] = {}
        failed: list[tuple[Path, str]] = []
        pending = list(range(len(mapping)))
        while pending:
            wavs = [mapping[i][2] for i in pending]
            try:
                results = transcribe_many(
                    wavs,
                    model_id=args.model_id,
                    glossary=glossary,
                    use_itn=True,
                    batch_size_s=60,
                )
            except AsrError as exc:
                # 单文件失败（如极短片段返回空）⇒ 剔除该文件后重试剩余
                message = str(exc)
                bad = next((i for i in pending if str(mapping[i][2]) in message), None)
                if bad is None:
                    raise
                failed.append((mapping[bad][1], message))
                print(f"[warn] 跳过失败素材 {mapping[bad][1]}：{message}", file=sys.stderr)
                pending.remove(bad)
                continue
            if len(results) != len(pending):
                print(
                    f"错误：转写结果数 {len(results)} != 输入数 {len(pending)}",
                    file=sys.stderr,
                )
                return 1
            for i, result in zip(pending, results, strict=True):
                texts[i] = result.text_corrected or result.text
            pending = []
            for wav_i in range(len(mapping)):
                mapping[wav_i][2].unlink(missing_ok=True)

    out_groups: dict[str, dict[str, Any]] = {}
    for gid in sorted(group_files):
        pieces: list[str] = []
        for i, (m_gid, _mp4, _wav) in enumerate(mapping):
            if m_gid != gid:
                continue
            text = texts.get(i, "").strip()
            if text:
                pieces.append(text)
        out_groups[str(gid)] = {
            "transcript": " ".join(pieces).strip(),
            "range": ranges.get(str(gid), []),
        }

    out_path = args.output if args.output is not None else scoring_dir / "group_transcripts.json"
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "source": SOURCE_TEMPLATE.format(sid=sid),
        "groups": out_groups,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_name(out_path.name + ".tmp")
    tmp_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_out.replace(out_path)

    elapsed = time.monotonic() - began
    empty = [gid for gid, entry in out_groups.items() if not entry["transcript"]]
    unit_groups = [gid for gid, form in group_forms.items() if form == "unit"]
    part_groups = [gid for gid, form in group_forms.items() if form == "parts"]
    print(
        f"[done] {len(out_groups)} 组 → {out_path}｜非空 {len(out_groups) - len(empty)}"
        f"｜空 {len(empty)}（{', '.join(empty) or '无'}）"
    )
    print(
        f"[info] 素材 {len(mapping)} 个（unit 级组 {len(unit_groups)} / p 段组 {len(part_groups)}）"
        f"｜失败素材 {len(failed)}｜耗时 {elapsed:.1f}s"
    )
    for empty_gid in sorted(empty):
        forms = group_forms.get(int(empty_gid), "?")
        print(
            f"[empty] group {empty_gid}：形态={forms}，"
            f"素材数={len(group_files.get(int(empty_gid), []))}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
