"""spike-dense 取证 1：句级切点精度（一次性取证脚本，非生产代码）。

产出到 ``data/spike/dense/``：
- ``01_boundary_stats.json``   全场句边界重叠/间隙统计
- ``clips/sent<idx>.mp3``        20 句原生切片（[start, end] 原样切）
- ``wav/``                       同 20 句 16k 单声道 wav（给本地 ASR 听写复核）
- ``01_sample_selection.json``   20 句抽样元数据（覆盖标签）
- ``01_verify.json``             听写复核结果（原切 vs 加边）
"""

from __future__ import annotations

import difflib
import json
import re
import statistics
import subprocess
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSION = ROOT / "data/sessions/7719888801599179541"
SEG = SESSION / "segments"
RAW_VIDEO = SESSION / "raw/7719888801599179541.mp4"
OUT = ROOT / "data/spike/dense"
CLIPS = OUT / "clips"
WAVS = OUT / "wav"

PAD_SECONDS = 0.15

from liveclip.copy import parse_transcript_sentences  # noqa: E402
from liveclip.core.ffmpeg import ffmpeg_binary  # noqa: E402
from liveclip.glossary import default_glossary  # noqa: E402

GENERIC_TERMS = {
    "面料", "漂亮", "特别", "舒服", "高级", "低调", "传统", "好看",
    "质感", "中式", "版型", "好穿", "耐穿", "真丝", "丝绸",
}
DIGIT_RE = re.compile(r"[0-9零一二三四五六七八九十百千万]")
PUNCT = "。！？!?，,.、；;：:…～~\"'‘’“”()（） \n\t"


def _norm(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch not in PUNCT)


def _evenly(items: list[int], k: int) -> list[int]:
    if not items or k <= 0:
        return []
    if len(items) <= k:
        return list(items)
    if k == 1:
        return [items[len(items) // 2]]
    idxs = [round(i * (len(items) - 1) / (k - 1)) for i in range(k)]
    out: list[int] = []
    for j in idxs:
        if items[j] not in out:
            out.append(items[j])
    # 去重后补足
    for j in items:
        if len(out) >= k:
            break
        if j not in out:
            out.append(j)
    return out


def boundary_stats(sents) -> dict:
    gaps = [round(b.start - a.end, 3) for a, b in zip(sents, sents[1:])]
    overlaps = [(i, i + 1, g) for i, g in enumerate(gaps) if g < 0]
    big = [(i, i + 1, g) for i, g in enumerate(gaps) if g > 1.5]
    normal = len(gaps) - len(overlaps) - len(big)
    return {
        "sentence_count": len(sents),
        "adjacent_pairs": len(gaps),
        "overlap_pairs": len(overlaps),
        "overlap_detail": overlaps[:50],
        "big_gap_pairs_gt_1.5s": len(big),
        "big_gap_detail": big[:50],
        "normal_pairs": normal,
        "mean_gap_s": round(statistics.mean(gaps), 3),
        "median_gap_s": round(statistics.median(gaps), 3),
        "min_gap_s": round(min(gaps), 3),
        "max_gap_s": round(max(gaps), 3),
        "gap_distribution_gt": {
            str(k): sum(1 for g in gaps if g > k)
            for k in (0.0, 0.05, 0.1, 0.2, 0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0)
        },
        "exact_zero_gaps": sum(1 for g in gaps if abs(g) < 1e-6),
        "duration_stats_s": {
            "min": round(min(s.end - s.start for s in sents), 3),
            "median": round(statistics.median(s.end - s.start for s in sents), 3),
            "max": round(max(s.end - s.start for s in sents), 3),
            "ge_15s": sum(1 for s in sents if s.end - s.start >= 15),
            "le_2.5s": sum(1 for s in sents if s.end - s.start <= 2.5),
        },
        "char_len_stats": {
            "min": min(len(s.text) for s in sents),
            "median": statistics.median(len(s.text) for s in sents),
            "max": max(len(s.text) for s in sents),
            "total": sum(len(s.text) for s in sents),
        },
    }


def select_samples(sents, terms: list[str]) -> list[dict]:
    distinct = [t for t in terms if t not in GENERIC_TERMS]
    pools: dict[str, list[int]] = {
        "long": [i for i, s in enumerate(sents) if s.end - s.start >= 15],
        "short": [
            i for i, s in enumerate(sents)
            if 0.8 <= s.end - s.start <= 2.8 and len(s.text) >= 3
        ],
        "proper_noun": [
            i for i, s in enumerate(sents) if any(t in s.text for t in distinct)
        ],
        "boundary_digit_or_noun": [
            i for i, s in enumerate(sents)
            if (
                DIGIT_RE.search(s.text[:1])
                or DIGIT_RE.search(s.text.rstrip(PUNCT)[-1:])
                or any(
                    s.text.startswith(t) or s.text.rstrip(PUNCT).endswith(t)
                    for t in terms
                )
            )
        ],
    }
    quotas = [("long", 5), ("short", 4), ("proper_noun", 6), ("boundary_digit_or_noun", 5)]
    chosen: list[dict] = []
    used: set[int] = set()
    for tag, k in quotas:
        remaining = [i for i in pools[tag] if i not in used]
        for i in _evenly(remaining, k):
            used.add(i)
            chosen.append({"index": i, "primary_tag": tag})
    # 若仍不足 20，从全体句补充（均匀）
    if len(chosen) < 20:
        rest = [i for i in range(len(sents)) if i not in used]
        for i in _evenly(rest, 20 - len(chosen)):
            used.add(i)
            chosen.append({"index": i, "primary_tag": "fill"})

    out = []
    for item in sorted(chosen, key=lambda x: x["index"]):
        i = item["index"]
        s = sents[i]
        tags = [t for t in pools if i in pools[t]]
        out.append({
            "index": i,
            "primary_tag": item["primary_tag"],
            "coverage_tags": tags,
            "start": s.start,
            "end": s.end,
            "duration": round(s.end - s.start, 3),
            "text": s.text,
        })
    return out


FULL_WAV = Path("/tmp/spike_diag/full.wav")


def _ensure_full_wav() -> "np.ndarray":
    """从 raw.mp4 整段抽 16k 单声道 wav（一次性）。

    ⚠️ 实测发现：对这份拼接 mp4 用 ``ffmpeg -ss X -to Y -i raw.mp4`` 输入侧 seek
    定位不准（越往后越偏，2280s 处偏 ~12s）⇒ 必须整段解码后按样本数切片才精确。
    """
    import numpy as np

    if not FULL_WAV.exists():
        FULL_WAV.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [ffmpeg_binary(), "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
             "-i", str(RAW_VIDEO), "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", str(FULL_WAV)],
            check=True,
        )
    with wave.open(str(FULL_WAV), "rb") as w:
        sr = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return data, sr


def _cut_all(items: list[dict]) -> None:
    """样本精确切片：写 16k wav + 转 mp3（含 ±PAD_SECONDS 版本）。"""
    audio, sr = _ensure_full_wav()
    CLIPS.mkdir(parents=True, exist_ok=True)
    WAVS.mkdir(parents=True, exist_ok=True)
    total_s = len(audio) / sr

    def _write(start: float, end: float, stem: str) -> None:
        a = max(0, int(round(start * sr)))
        b = min(len(audio), int(round(end * sr)))
        seg = audio[a:b]
        wav_p = WAVS / f"{stem}.wav"
        with wave.open(str(wav_p), "wb") as ww:
            ww.setnchannels(1)
            ww.setsampwidth(2)
            ww.setframerate(sr)
            ww.writeframes(seg.tobytes())
        subprocess.run(
            [ffmpeg_binary(), "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
             "-i", str(wav_p), "-c:a", "libmp3lame", "-q:a", "3", str(CLIPS / f"{stem}.mp3")],
            check=True,
        )

    for it in items:
        i = it["index"]
        _write(it["start"], it["end"], f"sent{i:03d}")
        _write(max(0.0, it["start"] - PAD_SECONDS), min(total_s, it["end"] + PAD_SECONDS), f"sent{i:03d}_pad")


def _rms_frames(path: Path, frame_s: float = 0.025) -> list[float]:
    import numpy as np

    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        data = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    step = max(1, int(sr * frame_s))
    out = []
    for j in range(0, len(data) - step + 1, step):
        seg = data[j:j + step]
        out.append(float(np.sqrt(np.mean(seg * seg))))
    return out


def _boundary_energy(path: Path) -> dict:
    frames = _rms_frames(path)
    if not frames:
        return {}
    speech = [f for f in frames if f > 0.005] or frames
    med = statistics.median(speech) or 1e-9
    return {
        "first_50ms_rms_ratio": round(statistics.mean(frames[:2]) / med, 2),
        "last_50ms_rms_ratio": round(statistics.mean(frames[-2:]) / med, 2),
        "median_speech_rms": round(med, 5),
    }


def _lcp(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _lcs(a: str, b: str) -> int:
    n = 0
    for x, y in zip(reversed(a), reversed(b)):
        if x != y:
            break
        n += 1
    return n


def _common_substrings(a: str, b: str, min_len: int = 4) -> list[str]:
    """a/b 间所有长度 >= min_len 的公共连续子串（取最长几段）。"""
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    blocks = [a[i:i + n] for i, j, n in sm.get_matching_blocks() if n >= min_len]
    return sorted(set(blocks), key=len, reverse=True)[:3]


def _compare(orig_text: str, clip_text: str, prev_text: str, next_text: str) -> dict:
    o = _norm(orig_text)
    c = _norm(clip_text)
    sim = difflib.SequenceMatcher(None, o, c, autojunk=False).ratio()
    lcp = _lcp(o, c)
    lcs = _lcs(o, c)
    p = _norm(prev_text)
    nx = _norm(next_text)
    # 邻句混入：clip 与邻句有 >=2 字连续公共段，且原句里没有该段
    leaks_prev = [x for x in _common_substrings(c, p, 2) if x not in o]
    leaks_next = [x for x in _common_substrings(c, nx, 2) if x not in o]
    missing_head = o[: lcp]
    missing_tail = o[len(o) - lcs:] if lcs else o
    return {
        "clip_text": clip_text,
        "norm_orig_len": len(o),
        "norm_clip_len": len(c),
        "similarity": round(sim, 3),
        "common_prefix_chars": lcp,
        "common_suffix_chars": lcs,
        "missing_head_chars": max(0, 3 - lcp),
        "missing_tail_chars": max(0, 3 - lcs),
        "leaks_prev_substrings": leaks_prev[:3],
        "leaks_next_substrings": leaks_next[:3],
        "clip_coverage": round(len(c) / max(1, len(o)), 3),
        "orig_head": o[:6],
        "orig_tail": o[-6:],
        "clip_head": c[:6],
        "clip_tail": c[-6:],
        "missing_head_snippet": missing_head[:8] if lcp < 4 else "",
        "missing_tail_snippet": missing_tail[-8:] if lcs < 4 else "",
    }


def _verdict(cmp: dict, energy: dict) -> str:
    """粗分类（结果只作数据记录，最终判定交人工核对）。"""
    if not cmp["clip_text"] or cmp["norm_clip_len"] == 0:
        return "异常-空转写"
    head_bad = cmp["common_prefix_chars"] < 2 and cmp["norm_orig_len"] >= 4
    tail_bad = cmp["common_suffix_chars"] < 2 and cmp["norm_orig_len"] >= 4
    leak = bool(cmp["leaks_prev_substrings"] or cmp["leaks_next_substrings"])
    if head_bad or tail_bad:
        return "疑似吃字" + ("+混入邻句" if leak else "")
    if leak:
        return "疑似混入邻句"
    if cmp["clip_coverage"] < 0.6 and cmp["norm_orig_len"] > 20:
        return "疑似截断(内容不全)"
    return "正常"


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    OUT.mkdir(parents=True, exist_ok=True)
    payload = json.loads((SEG / "transcript.json").read_text(encoding="utf-8"))
    sents = parse_transcript_sentences(payload)
    terms = [t for t in default_glossary().terms if len(t) >= 2]

    if mode in ("all", "stats"):
        stats = boundary_stats(sents)
        (OUT / "01_boundary_stats.json").write_text(
            json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        sel = select_samples(sents, terms)
        (OUT / "01_sample_selection.json").write_text(
            json.dumps(sel, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(stats, ensure_ascii=False, indent=2)[:1500])
        for it in sel:
            print(it["index"], it["primary_tag"], it["duration"], it["text"][:40])

    if mode in ("all", "cut", "asr"):
        sel = json.loads((OUT / "01_sample_selection.json").read_text(encoding="utf-8"))
        if mode in ("all", "cut"):
            _cut_all(sel)
            print("cuts done:", len(sel))

        if mode in ("all", "asr"):
            from liveclip.asr import transcribe_many

            wavs = [WAVS / f"sent{it['index']:03d}.wav" for it in sel]
            res = transcribe_many(wavs)
            pad_wavs = [WAVS / f"sent{it['index']:03d}_pad.wav" for it in sel]
            res_pad = transcribe_many(pad_wavs)
            rows = []
            for it, r, rp in zip(sel, res, res_pad):
                i = it["index"]
                prev_t = sents[i - 1].text if i > 0 else ""
                next_t = sents[i + 1].text if i + 1 < len(sents) else ""
                cmp = _compare(it["text"], r.text, prev_t, next_t)
                cmp_pad = _compare(it["text"], rp.text, prev_t, next_t)
                energy = _boundary_energy(WAVS / f"sent{i:03d}.wav")
                row = {
                    **it,
                    "prev_text": prev_t[-40:],
                    "next_text": next_t[:40],
                    "orig_cut": {**cmp, "energy": energy, "verdict": _verdict(cmp, energy)},
                    "padded_cut": {"pad": PAD_SECONDS, **cmp_pad, "verdict": _verdict(cmp_pad, {})},
                    "asr_elapsed_s": round(r.elapsed_s, 2),
                }
                rows.append(row)
                print(
                    f"[{i:03d}] {row['orig_cut']['verdict']:12s} sim={cmp['similarity']:.2f} "
                    f"lcp={cmp['common_prefix_chars']} lcs={cmp['common_suffix_chars']} "
                    f"pad={cmp_pad['similarity']:.2f}/{row['padded_cut']['verdict']} "
                    f"| clip={r.text[:35]!r} | orig={it['text'][:35]!r}"
                )
            (OUT / "01_verify.json").write_text(
                json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
