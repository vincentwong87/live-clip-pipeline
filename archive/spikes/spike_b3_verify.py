"""spike-b3-verify：B-3 时间轴漂移修复真跑验证（ADR-050 验证方式 1 + 3）。

产物（data/spike/b3-verify/）：
  verify.json   全部数字
  FINDINGS.md   验证事实
  clips/        验证 1 的旧切法/新切法 clips
  burn/         验证 2 的烧帧成片

用法：uv run python archive/spikes/spike_b3_verify.py [--skip-burn]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
import wave
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SESSION = "7719888801599179541"
RAW = ROOT / f"data/sessions/{SESSION}/raw/{SESSION}.mp4"
PARTS = RAW.parent / (RAW.name + ".parts")
OUT_DIR = ROOT / "data/spike/b3-verify"
FULL_WAV = Path("/tmp/spike_diag/full.wav")
SR = 16000


def _ensure_full_wav() -> "Any":
    import numpy as np

    from liveclip.core.ffmpeg import ffmpeg_binary

    if not FULL_WAV.exists():
        FULL_WAV.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                ffmpeg_binary(),
                "-hide_banner",
                "-nostdin",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(RAW),
                "-vn",
                "-ac",
                "1",
                "-ar",
                str(SR),
                "-c:a",
                "pcm_s16le",
                str(FULL_WAV),
            ],
            check=True,
        )
    with wave.open(str(FULL_WAV), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def _read_wav(path: Path) -> "Any":
    import numpy as np

    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def verify_timeline() -> dict[str, Any]:
    from liveclip.timeline import (
        convert_sentences,
        load_timeline,
        timeline_path_for,
        build_timeline,
    )

    t0 = time.time()
    tl = build_timeline(RAW, PARTS, timeline_path_for(RAW))
    elapsed = round(time.time() - t0, 2)
    loaded = load_timeline(RAW)
    assert loaded is not None, "load_timeline 读不回刚生成的表"

    parts = tl.parts
    steps_ms = [
        round((b.pts_start_s - a.pts_end_s) * 1000.0, 2) for a, b in zip(parts, parts[1:])
    ]
    nz = [s for s in steps_ms if s != 0]
    # 片内时长 vs 容器时长（每片）
    intra_ratio = []
    for p in parts:
        d = p.decoded_end_s - p.decoded_start_s
        c = p.pts_end_s - p.pts_start_s
        if d > 0:
            intra_ratio.append(c / d)

    # 往返误差（抽 2000 个点）
    first, last = parts[0], parts[-1]
    n_probe = 2000
    max_roundtrip_err = 0.0
    prev_pts = -1e18
    monotonic = True
    for i in range(n_probe):
        d = first.decoded_start_s + (last.decoded_end_s - first.decoded_start_s) * i / (n_probe - 1)
        p = tl.to_container_pts(d)
        if p < prev_pts - 1e-9:
            monotonic = False
        prev_pts = p
        back = tl.to_decoded_s(p)
        err = abs(back - d)
        if err > max_roundtrip_err:
            max_roundtrip_err = err

    # 边界 clamp
    clamp_lo = tl.to_container_pts(-5.0)
    clamp_hi = tl.to_container_pts(last.decoded_end_s + 100.0)
    dec_lo = tl.to_decoded_s(-1.0)
    dec_hi = tl.to_decoded_s(last.pts_end_s + 100.0)

    # 降级契约：缺失 / 损坏 → None
    missing = load_timeline(ROOT / "data/sessions/__nonexistent__/raw/x.mp4")
    bad_path = OUT_DIR / "_bad.timeline.json"
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_raw = OUT_DIR / "_bad.mp4"
    bad_raw.write_bytes(b"")
    bad_path.write_text("{not json", encoding="utf-8")
    corrupt = load_timeline(bad_raw)
    bad_path.unlink(missing_ok=True)
    bad_raw.unlink(missing_ok=True)

    # convert_sentences 恒等（None）与类型保持
    from liveclip.analyze import TranscriptSentence

    s = TranscriptSentence(start=10.0, end=11.0, text="x")
    same = convert_sentences([s], None)[0]
    moved = convert_sentences([s], tl)[0]
    identity_ok = same == s
    moved_type_ok = isinstance(moved, TranscriptSentence)

    return {
        "timeline_path": str(timeline_path_for(RAW)),
        "build_elapsed_s": elapsed,
        "session_id": tl.session_id,
        "sample_rate": tl.sample_rate,
        "samples_per_frame": tl.samples_per_frame,
        "parts_count": len(parts),
        "decoded_total_s": round(last.decoded_end_s, 4),
        "pts_first_s": round(first.pts_start_s, 4),
        "pts_last_end_s": round(last.pts_end_s, 4),
        "container_minus_decoded_s": round(last.pts_end_s - last.decoded_end_s, 4),
        "boundary_steps_ms": {
            "n": len(steps_ms),
            "nonzero": len(nz),
            "mean": round(sum(steps_ms) / len(steps_ms), 2),
            "min": min(steps_ms),
            "max": max(steps_ms),
            "sum_s": round(sum(steps_ms) / 1000.0, 3),
            "positive": sum(1 for x in steps_ms if x > 0),
        },
        "intra_part_ratio": {
            "min": round(min(intra_ratio), 6),
            "max": round(max(intra_ratio), 6),
            "mean": round(sum(intra_ratio) / len(intra_ratio), 6),
        },
        "roundtrip_max_abs_err_s": round(max_roundtrip_err, 6),
        "to_container_monotonic": monotonic,
        "clamp": {
            "to_container_pts(-5)": round(clamp_lo, 6),
            "pts_start_first": round(first.pts_start_s, 6),
            "to_container_pts(after_end+100)": round(clamp_hi, 6),
            "pts_end_last": round(last.pts_end_s, 6),
            "to_decoded_s(-1)": round(dec_lo, 6),
            "to_decoded_s(after_end+100)": round(dec_hi, 6),
            "decoded_end_last": round(last.decoded_end_s, 6),
        },
        "degradation": {
            "missing_file_returns_none": missing is None,
            "corrupt_json_returns_none": corrupt is None,
            "convert_sentences_none_identity": identity_ok,
            "convert_sentences_preserves_type": moved_type_ok,
        },
        "loaded_matches_built": loaded == tl,
    }


def _find_offset(full: "Any", clip: "Any", center_s: float, sr: int = SR, use_s: float = 4.0) -> dict:
    """在 full.wav 的 center±15s 窗口里做归一化互相关，返回 clip 内容在 decoded 轴上的起点。"""
    import numpy as np

    n_use = min(len(clip), int(use_s * sr))
    c = clip[:n_use].astype(np.float64)
    c = c - c.mean()
    c_energy = float(np.sum(c * c))
    s0 = max(0, int((center_s - 15.0) * sr))
    s1 = min(len(full), int((center_s + 15.0) * sr) + n_use)
    search = full[s0:s1].astype(np.float64)
    m = len(search) + n_use - 1
    nfft = 1
    while nfft < m:
        nfft <<= 1
    corr = np.fft.irfft(
        np.fft.rfft(search, nfft) * np.conj(np.fft.rfft(c, nfft)), nfft
    )[: len(search) - n_use + 1]
    cs = np.concatenate([[0.0], np.cumsum(search)])
    cs2 = np.concatenate([[0.0], np.cumsum(search * search)])
    wsum = cs[n_use:] - cs[:-n_use]
    wsum2 = cs2[n_use:] - cs2[:-n_use]
    var = np.maximum(wsum2 - wsum * wsum / n_use, 1e-9)
    ncc = corr / np.sqrt(var * c_energy)
    k = int(np.argmax(ncc))
    return {
        "decoded_start_s": round((s0 + k) / sr, 4),
        "ncc_peak": round(float(ncc[k]), 4),
    }


def verify_group24(tl: Any) -> dict[str, Any]:
    from liveclip.asr import extract_audio, transcribe
    from liveclip.cut import cut_range

    full = _ensure_full_wav()
    clips_dir = OUT_DIR / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)

    # group24 素材 = dense unit 吸附句边界后的区间（句 198 start → 句 200 end）
    transcript = json.loads((ROOT / f"data/sessions/{SESSION}/segments/transcript.json").read_text())
    sents = transcript["sentences"]
    # 找 1741.05 那句（句 index 198 1-based? 实为数组第 198 个）
    sent_start = None
    sent_end = None
    for row in sents:
        if abs(float(row["start"]) - 1741.05) < 0.02:
            sent_start = float(row["start"])
            sent_idx = int(row.get("index", 0))
        if abs(float(row["end"]) - 1771.77) < 0.02:
            sent_end = float(row["end"])
    assert sent_start is not None and sent_end is not None, "找不到 group24 句边界"

    old_start, old_end = sent_start, sent_end  # 音频轴（旧代码直接传给 cut_range 的混轴值）
    new_start = tl.to_container_pts(old_start)
    new_end = tl.to_container_pts(old_end)
    inverse_back = tl.to_decoded_s(new_start)

    rows = []
    for label, start in (("old_audio_axis_cut", old_start), ("new_container_axis_cut", new_start)):
        dest = clips_dir / f"group24_{label}.mp4"
        cut_range(RAW, dest, start=start, end=start + 8.0)
        wav = clips_dir / f"group24_{label}.wav"
        extract_audio(dest, wav)
        clip = _read_wav(wav)
        expected_decoded = tl.to_decoded_s(start)
        # 相关搜索中心用换算后的 decoded 值（新旧两种都搜各自预期位置）
        match = _find_offset(full, clip, expected_decoded)
        r = transcribe(wav)
        first_texts = [(round(s.start, 2), round(s.end, 2), s.text) for s in r.sentences[:3]]
        rows.append(
            {
                "label": label,
                "cut_start_s": round(start, 4),
                "cut_end_s": round((new_end if label.startswith("new") else old_end), 4),
                "expected_decoded_start_s": round(expected_decoded, 4),
                "measured_decoded_content_start_s": match["decoded_start_s"],
                "ncc_peak": match["ncc_peak"],
                "deviation_vs_transcript_s": round(match["decoded_start_s"] - old_start, 4),
                "abs_deviation_vs_transcript_s": round(
                    abs(match["decoded_start_s"] - old_start), 4
                ),
                "asr_first3": first_texts,
                "asr_text_head": r.text[:80],
            }
        )

    # 预期旧错位量（纯换算预测）：old_start 作为容器秒实际指向的解码时间
    predicted_old_decoded = tl.to_decoded_s(old_start)
    return {
        "group": 24,
        "group_range_audio_axis_s": [1741.0, 1771.8],
        "snapped_sentence_bounds_audio_axis_s": {
            "start": old_start,
            "end": old_end,
            "start_sentence_index": sent_idx,
        },
        "old_cut_s": round(old_start, 4),
        "new_cut_container_s": round(new_start, 4),
        "new_cut_end_container_s": round(new_end, 4),
        "to_decoded_s(new_start)_s": round(inverse_back, 4),
        "inverse_roundtrip_err_s": round(abs(inverse_back - old_start), 6),
        "shift_s": round(new_start - old_start, 4),
        "predicted_old_content_decoded_s": round(predicted_old_decoded, 4),
        "predicted_old_shift_s": round(predicted_old_decoded - old_start, 4),
        "rows": rows,
    }


def _measure_media(path: Path, cover: Path | None = None) -> dict[str, Any]:
    import av
    import numpy as np

    out: dict[str, Any] = {"path": str(path)}
    with av.open(str(path)) as c:
        out["container_dur_s"] = round(float(c.duration / 1_000_000), 4) if c.duration else None
        a = c.streams.audio[0]
        audio_samples = 0
        audio_preroll = 0
        for frame in c.decode(a):
            audio_samples += frame.samples
        out["audio_sample_rate"] = int(a.codec_context.sample_rate)
        out["audio_decoded_s"] = round(audio_samples / a.codec_context.sample_rate, 4)
        out["audio_stream_dur_s"] = (
            round(float(a.duration * a.time_base), 4) if a.duration else None
        )
        c.close()

    v_first_last = None
    frame_count = 0
    cover_mae: list[float] = []
    cover_small = None
    if cover is not None:
        cv = av.open(str(cover))
        cf = next(cv.decode(video=0))
        arr = cf.to_ndarray(format="rgb24").astype(np.float32)
        h, w, _ = arr.shape
        bh, bw = h // 56, w // 32
        cover_small = arr[: bh * 56, : bw * 32].reshape(56, bh, 32, bw, 3).mean(axis=(1, 3))
        cv.close()

    with av.open(str(path)) as c:
        v = c.streams.video[0]
        tb = float(v.time_base)
        pts_list: list[float] = []
        for i, frame in enumerate(c.decode(v)):
            frame_count += 1
            if frame.pts is not None:
                pts_list.append(float(frame.pts) * tb)
            if cover_small is not None and i < 40:
                arr = frame.to_ndarray(format="rgb24").astype(np.float32)
                h, w, _ = arr.shape
                bh, bw = h // 56, w // 32
                small = arr[: bh * 56, : bw * 32].reshape(56, bh, 32, bw, 3).mean(axis=(1, 3))
                cover_mae.append(round(float(np.abs(small - cover_small).mean()), 2))
        c.close()
    if pts_list:
        intervals = [round(b - a, 4) for a, b in zip(pts_list, pts_list[1:])]
        v_first_last = {
            "first_pts_s": round(pts_list[0], 4),
            "last_pts_s": round(pts_list[-1], 4),
            "video_end_s": round(pts_list[-1] + (intervals[-1] if intervals else 1 / 30), 4),
            "frame_count": frame_count,
            "frame_interval_min": min(intervals) if intervals else None,
            "frame_interval_max": max(intervals) if intervals else None,
        }
    out["video"] = v_first_last
    if v_first_last:
        out["video_minus_audio_end_s"] = round(
            v_first_last["video_end_s"] - out["audio_decoded_s"], 4
        )
    if cover_mae:
        # 封面卡帧 = 与封面图 MAE < 5 的连续前缀帧
        n_cover = 0
        for m in cover_mae:
            if m < 5.0:
                n_cover += 1
            else:
                break
        out["cover_card"] = {
            "mae_head_first8": cover_mae[:8],
            "cover_frames": n_cover,
            "cover_duration_s": round(n_cover / 30.0, 4),
        }
    return out


def verify_burn() -> dict[str, Any]:
    from liveclip.burn import burn_cover, verify_burn

    pkg = ROOT / f"data/sessions/{SESSION}/clips/_packaged"
    raw_clip = pkg / f"{SESSION}@1164.900.mp4"
    cover = pkg / f"{SESSION}@1164.900.cover.jpg"
    out_dir = OUT_DIR / "burn"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{SESSION}@1164.900.cover_loop1.mp4"

    before = _measure_media(raw_clip, cover=None)
    burn_cover(raw_clip, cover, out)
    after = _measure_media(out, cover=cover)
    vr = verify_burn(raw_clip, out)
    return {
        "source_clip": str(raw_clip),
        "cover": str(cover),
        "output": str(out),
        "before_burn": before,
        "after_burn": after,
        "verify_burn": vr.to_dict(),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-burn", action="store_true")
    args = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    from liveclip.timeline import load_timeline

    result: dict[str, Any] = {"verification_1_timeline": verify_timeline()}
    tl = load_timeline(RAW)
    assert tl is not None
    result["verification_1_group24"] = verify_group24(tl)
    if not args.skip_burn:
        result["verification_2_burn"] = verify_burn()
    out_json = OUT_DIR / "verify.json"
    out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
