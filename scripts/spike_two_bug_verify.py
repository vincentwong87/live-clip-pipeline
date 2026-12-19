"""spike-two-bug-verify：两个时间轴 bug 的实证验证（一次性取证脚本，纯只读+临时产物）。

验证 1（bug ① 下载合并漂移）：用同一批 .parts ts，跑 4 种 ffmpeg 合并变体：
    base        原命令（-c copy，无 bsf）
    adtstoasc   + -bsf:a aac_adtstoasc
    genpts      + -fflags +genpts（-i 前）
    both        两者都加
对每个产物用 PyAV 自测：
    容器时长 = container.duration / 1e6
    解码音频时长 = Σ frame.samples / frame.sample_rate
    因子 = 容器 / 解码音频；|因子-1| < 0.0005 判归零

验证 2（bug ② burn 448ms）：对 @1164.900.mp4（burn 前）→ @1164.900.published.mp4（burn 后）
测视频流帧数/末帧 pts/视频末点、音频总样本时长、错位量，并拆解来源。

产出：data/spike/two-bug-verify/{base,adtstoasc,genpts,both}.mp4、
      data/spike/two-bug-verify/verify.json、FINDINGS.md（人工/脚本写）
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSION1 = "7719888801599179541"
PARTS_DIR = ROOT / f"data/sessions/{SESSION1}/raw/{SESSION1}.mp4.parts"
OUT_DIR = ROOT / "data/spike/two-bug-verify"
CONCAT_TXT = OUT_DIR / "concat.txt"

BEFORE = ROOT / f"data/sessions/{SESSION1}/clips/_packaged/{SESSION1}@1164.900.mp4"
AFTER = ROOT / f"data/sessions/{SESSION1}/clips/_packaged/{SESSION1}@1164.900.published.mp4"
META_JSON = ROOT / f"data/sessions/{SESSION1}/clips/_packaged/{SESSION1}@1164.900.json"

from liveclip.core.ffmpeg import ffmpeg_binary  # noqa: E402


def _parts() -> list[Path]:
    files = sorted(PARTS_DIR.glob("seg_*.ts"))
    if not files:
        raise SystemExit(f"没有分片：{PARTS_DIR}")
    return files


def build_concat_txt() -> Path:
    parts = _parts()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    CONCAT_TXT.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in parts) + "\n", encoding="utf-8"
    )
    return CONCAT_TXT


VARIANTS: list[tuple[str, list[str]]] = [
    ("base", []),
    ("adtstoasc", ["-bsf:a", "aac_adtstoasc"]),
    ("genpts", ["GENPTS"]),
    ("both", ["GENPTS", "-bsf:a", "aac_adtstoasc"]),
]


def merge_variants(force: bool = False) -> None:
    build_concat_txt()
    ff = ffmpeg_binary()
    for name, extra in VARIANTS:
        out = OUT_DIR / f"{name}.mp4"
        if out.exists() and not force:
            print(f"[skip] {name}.mp4 已存在（--force 重跑）")
            continue
        pre: list[str] = []
        post: list[str] = []
        for item in extra:
            if item == "GENPTS":
                pre += ["-fflags", "+genpts"]
            else:
                post.append(item)
        cmd = [ff, "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
        cmd += pre + ["-f", "concat", "-safe", "0", "-i", str(CONCAT_TXT), "-c", "copy"] + post
        cmd += ["-f", "mp4", str(out)]
        t0 = time.time()
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            print(f"[FAIL] {name}: rc={proc.returncode}\n{proc.stderr[-800:]}")
            continue
        print(f"[ok] {name}.mp4 {out.stat().st_size/1e6:.0f}MB in {time.time()-t0:.1f}s"
              + (f" stderr={proc.stderr.strip()[-300:]}" if proc.stderr.strip() else ""))


def measure_av(path: Path, need_video: bool = True) -> dict:
    """PyAV 自测：容器时长 / 解码音频样本时长 / 视频轨信息（need_video=False 跳过视频解码）。"""
    import av

    with av.open(str(path)) as c:
        container_dur = float(c.duration) / 1e6 if c.duration is not None else None
        a = c.streams.audio[0]
        samples = 0
        rate = None
        audio_frames = 0
        first_audio_pts = last_audio_end = None
        for frame in c.decode(a):
            fr = frame.sample_rate or a.rate or 48000
            rate = fr
            samples += frame.samples
            audio_frames += 1
            t = frame.time
            if t is not None:
                if first_audio_pts is None:
                    first_audio_pts = t
                last_audio_end = t + frame.samples / fr
        decoded_audio_s = samples / float(rate) if rate else None
        a_info = {
            "stream_duration_meta_s": (
                float(a.duration * a.time_base) if a.duration is not None else None
            ),
            "stream_start_time_s": float(a.start_time * a.time_base) if a.start_time is not None else None,
            "codec": a.codec_context.name,
            "sample_rate": rate,
            "channels": a.codec_context.channels,
            "decoded_audio_frames": audio_frames,
            "decoded_samples": samples,
            "decoded_audio_s": round(decoded_audio_s, 4) if decoded_audio_s else None,
            "first_audio_pts_s": round(first_audio_pts, 4) if first_audio_pts is not None else None,
            "last_audio_end_s": round(last_audio_end, 4) if last_audio_end is not None else None,
        }
    v_info = {}
    if not need_video:
        return {"path": str(path), "container_dur_s": round(container_dur, 4) if container_dur else None,
                "audio": a_info, "video": v_info}
    try:
        with av.open(str(path)) as c:
            v = c.streams.video[0]
            n = 0
            first_pts = last_pts = last_end = None
            tb = v.time_base
            for frame in c.decode(v):
                if frame.pts is None:
                    n += 1
                    continue
                pts = float(frame.pts * tb)
                dur = float(frame.duration * tb) if frame.duration else (float(v.average_rate) ** -1 if v.average_rate else 0.0)
                if first_pts is None:
                    first_pts = pts
                last_pts = pts
                last_end = pts + dur
                n += 1
            v_info = {
                "codec": v.codec_context.name,
                "video_frames": n,
                "stream_avg_rate": float(v.average_rate) if v.average_rate else None,
                "stream_duration_meta_s": float(v.duration * tb) if v.duration is not None else None,
                "stream_start_time_s": float(v.start_time * tb) if v.start_time is not None else None,
                "first_frame_pts_s": round(first_pts, 4) if first_pts is not None else None,
                "last_frame_pts_s": round(last_pts, 4) if last_pts is not None else None,
                "last_frame_end_s": round(last_end, 4) if last_end is not None else None,
            }
    except Exception as exc:  # noqa: BLE001
        v_info = {"error": f"{type(exc).__name__}: {exc}"}
    return {"path": str(path), "container_dur_s": round(container_dur, 4) if container_dur else None,
            "audio": a_info, "video": v_info}


def analyze_variants() -> dict:
    rows = []
    for name, _ in VARIANTS:
        p = OUT_DIR / f"{name}.mp4"
        if not p.exists():
            rows.append({"variant": name, "error": "missing"})
            continue
        m = measure_av(p, need_video=False)
        cd = m["container_dur_s"]
        ad = m["audio"].get("decoded_audio_s")
        factor = cd / ad if cd and ad else None
        rows.append({
            "variant": name,
            "container_duration_s": cd,
            "decoded_audio_s": ad,
            "factor": round(factor, 6) if factor else None,
            "drift_pct": round((factor - 1) * 100, 4) if factor else None,
            "normalized": bool(factor and abs(factor - 1) < 0.0005),
            "size_mb": round(p.stat().st_size / 1e6, 1),
            **{k: m[k] for k in ("audio", "video")},
        })
    return {"variants": rows}


def analyze_burn() -> dict:
    meta = json.loads(META_JSON.read_text(encoding="utf-8")) if META_JSON.exists() else None
    before = measure_av(BEFORE)
    after = measure_av(AFTER)

    def skew(m: dict) -> dict:
        v = m["video"]
        a = m["audio"]
        audio_s = a.get("decoded_audio_s")
        v_end = v.get("last_frame_end_s")
        v_last_pts = v.get("last_frame_pts_s")
        return {
            "container_dur_s": m["container_dur_s"],
            "video_frames": v.get("video_frames"),
            "video_stream_avg_rate": v.get("stream_avg_rate"),
            "first_frame_pts_s": v.get("first_frame_pts_s"),
            "last_frame_pts_s": v_last_pts,
            "last_frame_end_s": v_end,
            "video_stream_duration_meta_s": v.get("stream_duration_meta_s"),
            "audio_decoded_s": audio_s,
            "audio_stream_duration_meta_s": a.get("stream_duration_meta_s"),
            "audio_first_pts_s": a.get("first_audio_pts_s"),
            "audio_last_end_s": a.get("last_audio_end_s"),
            "skew_audio_minus_video_end_s": round(audio_s - v_end, 4) if audio_s and v_end else None,
            "skew_audio_minus_last_pts_s": round(audio_s - v_last_pts, 4) if audio_s and v_last_pts else None,
        }

    b = skew(before)
    a = skew(after)
    return {
        "before_path": str(BEFORE),
        "after_path": str(AFTER),
        "meta_json": meta,
        "before": b,
        "after": a,
        "diff_after_minus_before": {
            "video_frames_delta": (a["video_frames"] or 0) - (b["video_frames"] or 0),
            "video_end_delta_s": round((a["last_frame_end_s"] or 0) - (b["last_frame_end_s"] or 0), 4),
            "audio_delta_s": round((a["audio_decoded_s"] or 0) - (b["audio_decoded_s"] or 0), 4),
            "skew_delta_s": round((a["skew_audio_minus_video_end_s"] or 0) - (b["skew_audio_minus_video_end_s"] or 0), 4),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="重跑 merge（默认已存在则跳过）")
    ap.add_argument("--only", choices=["variants", "burn"], default=None)
    args = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    result: dict = {"session": SESSION1}
    if args.only in (None, "variants"):
        merge_variants(force=args.force)
        result["bug1_merge_variants"] = analyze_variants()
    if args.only in (None, "burn"):
        if BEFORE.exists() and AFTER.exists():
            result["bug2_burn"] = analyze_burn()
        else:
            result["bug2_burn"] = {"error": f"missing files: before={BEFORE.exists()} after={AFTER.exists()}"}
    out = OUT_DIR / "verify.json"
    if out.exists():
        old = json.loads(out.read_text(encoding="utf-8"))
        old.update(result)
        result = old
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
