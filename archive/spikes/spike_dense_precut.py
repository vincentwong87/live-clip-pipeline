"""prompt-03-dense-sellpoint-precut-spike 一次性探针：dense 卖点锚定子句精剪（g8）。

用法：
  uv run python archive/spikes/spike_dense_precut.py

零豆、零 LLM、全本地。只取证，不改任何生产代码。

流程：
1. 用 asr.extract_audio 从 clip_15.mp4 抽 16k 单声道 wav；
2. 固定 torch.manual_seed(42) 后调 FunASR SenseVoiceSmall（output_timestamp=True），
   拿 raw payload 的 text（strip_rich_tags 后）/ timestamp / words；
3. 用 asr._align_char_timestamps 拿字级时间戳；
4. 6 个卖点词两级匹配锚到字（strict 子串 → loose 近音/助词切分）；
5. 卖点核心区间前后延伸到最近句末标点或 >0.3s 字级停顿 = 子句；
   多个卖点落同一子句时合并；
6. cut.py hybrid 硬切 + concat.py 拼接，不留过渡。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CLIP = REPO / "data/sessions/7719888801599179541/clips/_dense/855-921/clip_15.mp4"
REFERENCE = REPO / "data/spike/dense/e2e/runs/g08_analysis.json"
OUT_DIR = REPO / "data/spike/dense/precut"
OUT_VIDEO = OUT_DIR / "g8_precut.mp4"
OUT_REPORT = OUT_DIR / "g8_precut_report.json"

SELLING_POINTS = [
    "重缎香云纱",
    "比较丰实",
    "阔一点的一个版型",
    "不挑人的",
    "不挑你的一个身材",
    "女胸大肩宽肚子大，或者是说瘦都可以",
]

#: 句末标点（子句边界之一，与 asr._SENTENCE_END 同口径）
SENT_END = set("。！？!?；;…～~")
#: 字级停顿阈值（毫秒）—— 相邻字时间戳间隙超过它即视为子句边界
PAUSE_MS = 300
#: SenseVoice 非确定性，固定种子（asr.DEFAULT_SEED 同值）
SEED = 42

# ── 宽松匹配：助词/虚词切分（prompt §2 点名的切分词）────────────────
_FUNC_WORDS = ("就是", "其实", "比较", "或者", "一个")
_FUNC_CHARS = "的地得了是和很"
_PUNCT = "，、。！？；：…～~"
_SPLIT_RE = re.compile(
    "|".join(re.escape(w) for w in _FUNC_WORDS)
    + "|[" + re.escape(_FUNC_CHARS + _PUNCT) + "\\s]+"
)
_MIN_FRAG_LEN = 2

#: 近音/同音容错表（对称）。覆盖 prompt 点名的三对：重↔中、丰↔松、女↔你；
#: 另加 缎↔断（重缎↔中断，缎/断同音 duàn，clip_15 ASR 实测把「重缎」听成「中断」）。
_NEAR = {
    "重": "中", "中": "重",
    "丰": "松", "松": "丰",
    "女": "你", "你": "女",
    "缎": "断锻段", "断": "缎锻段", "锻": "缎断段", "段": "缎断锻",
}


def _near_equal(a: str, b: str) -> bool:
    if a == b:
        return True
    return b in _NEAR.get(a, "") or a in _NEAR.get(b, "")


def _find_near(frag: str, text: str, start: int = 0) -> int:
    """在 text 里从 start 起找 frag 的逐字（含近音容错）匹配，返回首下标，找不到 -1。"""
    n = len(frag)
    if n == 0:
        return -1
    for i in range(start, len(text) - n + 1):
        if all(_near_equal(frag[j], text[i + j]) for j in range(n)):
            return i
    return -1


def _split_fragments(word: str) -> list[str]:
    return [seg for seg in _SPLIT_RE.split(word) if len(seg) >= _MIN_FRAG_LEN]


def _match_word(word: str, text: str) -> tuple[str, int, int] | None:
    """两级匹配：strict 子串 → loose（整词近音 → 助词切分逐片段近音）。"""
    pos = text.find(word)
    if pos >= 0:
        return "strict", pos, pos + len(word)
    pos = _find_near(word, text, 0)
    if pos >= 0:
        return "loose", pos, pos + len(word)
    frags = _split_fragments(word)
    if not frags:
        return None
    spans: list[tuple[int, int]] = []
    cursor = 0
    for frag in frags:
        idx = _find_near(frag, text, cursor)
        if idx < 0:
            return None
        spans.append((idx, idx + len(frag)))
        cursor = idx + len(frag)
    return "loose", spans[0][0], spans[-1][1]


def _build_units(text_raw: str, aligned: list) -> tuple[list[dict], str]:
    """把字级时间戳整理成紧凑 units（非空格、有时间戳的字）+ 归一文本。"""
    units: list[dict] = []
    for ch, span in zip(text_raw, aligned):
        if span is None:  # 空格或无时间戳
            continue
        units.append({"char": ch, "start_ms": int(span[0]), "end_ms": int(span[1])})
    norm_text = "".join(u["char"] for u in units)
    return units, norm_text


def _dump_chars(units: list[dict]) -> None:
    """取证留痕：字级时间戳与字间间隙落到 precut/g8_chars.json。"""
    rows = []
    prev_end = None
    for u in units:
        gap = (u["start_ms"] - prev_end) if prev_end is not None else None
        rows.append(
            {
                "char": u["char"],
                "start_s": round(u["start_ms"] / 1000.0, 3),
                "end_s": round(u["end_ms"] / 1000.0, 3),
                "gap_before_ms": gap,
            }
        )
        prev_end = u["end_ms"]
    (OUT_DIR / "g8_chars.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def _run_asr(wav: Path) -> tuple[str, list, list | None, list | None]:
    import torch
    from funasr import AutoModel

    from liveclip.asr import _align_char_timestamps, strip_rich_tags

    torch.manual_seed(SEED)
    model = AutoModel(model="iic/SenseVoiceSmall", disable_update=True, log_level="ERROR")
    results = model.generate(
        input=str(wav), batch_size_s=60, use_itn=True, output_timestamp=True
    )
    if not results:
        raise RuntimeError("ASR 返回空结果")
    payload = results[0]
    text = strip_rich_tags(str(payload.get("text", "")))
    timestamps = payload.get("timestamp") or []
    words = payload.get("words") or None
    aligned = _align_char_timestamps(text, words, timestamps)
    return text, timestamps, words, aligned


def _anchor(word: str, level: str, c0: int, c1: int, units: list[dict]) -> dict:
    """卖点核心区间前后延伸成子句。"""
    core_start = units[c0]["start_ms"] / 1000.0
    core_end = units[c1 - 1]["end_ms"] / 1000.0
    asr_fragment = "".join(u["char"] for u in units[c0:c1])

    # 向后延伸：到最近句末标点或 >0.3s 停顿
    lo = c0
    i = c0 - 1
    while i >= 0:
        gap = units[i + 1]["start_ms"] - units[i]["end_ms"]
        if gap > PAUSE_MS:
            break
        if units[i]["char"] in SENT_END:
            lo = i + 1
            break
        lo = i
        i -= 1

    # 向前延伸
    hi = c1
    i = c1
    while i < len(units):
        gap = units[i]["start_ms"] - units[i - 1]["end_ms"]
        if gap > PAUSE_MS:
            break
        hi = i + 1
        if units[i]["char"] in SENT_END:
            break
        i += 1

    sub_start = units[lo]["start_ms"] / 1000.0
    sub_end = units[hi - 1]["end_ms"] / 1000.0
    sub_text = "".join(u["char"] for u in units[lo:hi])
    return {
        "match_level": level,
        "asr_fragment": asr_fragment,
        "core_start": round(core_start, 3),
        "core_end": round(core_end, 3),
        "sub_start": round(sub_start, 3),
        "sub_end": round(sub_end, 3),
        "sub_text": sub_text,
        "lo": lo,
        "hi": hi,
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    parts_dir = OUT_DIR / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    from liveclip.asr import extract_audio
    from liveclip.core.probe import probe

    from liveclip.glossary import correct_text, default_glossary

    source_s = round(probe(CLIP).duration_seconds, 3)

    wav = Path("/tmp/g8_precut_clip15.wav")
    print(f"[1/4] 抽音频 {CLIP} -> {wav}")
    extract_audio(CLIP, wav)

    print("[2/4] ASR（SenseVoiceSmall，seed=42）…")
    text_raw, _timestamps, words, aligned = _run_asr(wav)

    if aligned is None:
        print("!! _align_char_timestamps 对齐失败，无法取字级时间戳", file=sys.stderr)
        return 2

    units, norm_text = _build_units(text_raw, aligned)
    # 取证留痕：字级时间戳 + 前向间隙（毫秒）
    _dump_chars(units)
    corrected = correct_text(norm_text, default_glossary())
    # 术语表校正均为 1:1 等长替换 ⇒ 校正后位置与字级时间戳对齐；不等长则退回未校正文本
    if len(corrected) == len(units):
        match_text = corrected
    else:
        match_text = norm_text
    print(f"    字级时间戳 {len(units)} 字；校正 {'1:1' if match_text is corrected else '退回未校正'}")
    print(f"    ASR（校正后）: {match_text}")

    print("[3/4] 锚定 6 卖点…")
    records: list[dict] = []
    for word in SELLING_POINTS:
        hit = _match_word(word, match_text)
        if hit is None:
            records.append(
                {
                    "selling_point": word,
                    "match_level": "miss",
                    "asr_fragment": None,
                    "sub_start": None,
                    "sub_end": None,
                    "sub_text": None,
                }
            )
            print(f"    ✗ 漏锚: {word}")
            continue
        level, c0, c1 = hit
        info = _anchor(word, level, c0, c1, units)
        records.append(
            {
                "selling_point": word,
                "match_level": info["match_level"],
                "asr_fragment": info["asr_fragment"],
                "sub_start": info["sub_start"],
                "sub_end": info["sub_end"],
                "sub_text": info["sub_text"],
                "_lo": info["lo"],
                "_hi": info["hi"],
            }
        )
        print(
            f"    ✓ [{info['match_level']}] {word!r} -> {info['asr_fragment']!r} "
            f"子句 [{info['sub_start']:.2f}, {info['sub_end']:.2f})"
        )

    # 合并同一子句（多个卖点落在同一子句 → 合并成一个子句，不重复剪）
    merged: list[dict] = []
    for rec in sorted(records, key=lambda r: (r.get("_lo") or 0, r.get("_hi") or 0)):
        if rec["match_level"] == "miss":
            continue
        if merged and rec["_lo"] < merged[-1]["_hi"]:
            merged[-1]["_hi"] = max(merged[-1]["_hi"], rec["_hi"])
            merged[-1]["words"].append(rec["selling_point"])
        else:
            merged.append({"_lo": rec["_lo"], "_hi": rec["_hi"], "words": [rec["selling_point"]]})

    subclauses: list[dict] = []
    for m in merged:
        sub_start = units[m["_lo"]]["start_ms"] / 1000.0
        sub_end = units[m["_hi"] - 1]["end_ms"] / 1000.0
        subclauses.append(
            {
                "sub_start": round(sub_start, 3),
                "sub_end": round(sub_end, 3),
                "sub_text": "".join(u["char"] for u in units[m["_lo"] : m["_hi"]]),
                "selling_points": m["words"],
            }
        )
    # 把合并后的子句区间回填到每条记录（同子句的卖点共享同一区间）
    word_to_clause = {w: i for i, m in enumerate(merged) for w in m["words"]}
    for rec in records:
        if rec["match_level"] != "miss":
            sc = subclauses[word_to_clause[rec["selling_point"]]]
            rec["sub_start"] = sc["sub_start"]
            rec["sub_end"] = sc["sub_end"]
            rec["sub_text"] = sc["sub_text"]
            rec.pop("_lo", None)
            rec.pop("_hi", None)

    print(f"    合并后子句数 = {len(subclauses)}")
    for sc in subclauses:
        print(
            f"      子句 [{sc['sub_start']:.2f}, {sc['sub_end']:.2f}) "
            f"({sc['sub_end']-sc['sub_start']:.2f}s) <- {sc['selling_points']}"
        )

    print("[4/4] 硬切 + concat…")
    from liveclip.concat import concat_videos
    from liveclip.cut import cut_range

    parts: list[Path] = []
    for k, sc in enumerate(subclauses):
        seg = parts_dir / f"seg_{k:02d}.mp4"
        cut_range(CLIP, seg, start=sc["sub_start"], end=sc["sub_end"])
        parts.append(seg)
    concat_videos(parts, OUT_VIDEO)

    total_s = round(sum(sc["sub_end"] - sc["sub_start"] for sc in subclauses), 3)
    out_s = round(probe(OUT_VIDEO).duration_seconds, 3)
    n_strict = sum(1 for r in records if r["match_level"] == "strict")
    n_loose = sum(1 for r in records if r["match_level"] == "loose")
    n_miss = sum(1 for r in records if r["match_level"] == "miss")

    report = {
        "source": str(CLIP.relative_to(REPO)),
        "source_duration_s": source_s,
        "asr_text": match_text,
        "output": str(OUT_VIDEO.relative_to(REPO)),
        "output_duration_s": out_s,
        "selling_points": records,
        "subclauses": subclauses,
        "summary": {
            "total_selling_points": len(SELLING_POINTS),
            "anchored": n_strict + n_loose,
            "missed": n_miss,
            "strict_hits": n_strict,
            "loose_hits": n_loose,
            "subclause_count": len(subclauses),
            "concat_total_s": total_s,
            "compression_ratio": round(out_s / source_s, 4) if source_s else None,
            "compression_pct": round((1 - out_s / source_s) * 100, 1) if source_s else None,
        },
    }
    OUT_REPORT.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"\n完成: {OUT_VIDEO} ({out_s:.2f}s) / 素材 {source_s:.2f}s "
        f"压缩比 {report['summary']['compression_ratio']} "
        f"(strict={n_strict} loose={n_loose} miss={n_miss})"
    )
    print(f"报告: {OUT_REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
