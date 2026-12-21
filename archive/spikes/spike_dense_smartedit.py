"""spike-dense 取证 3：开拍 smartedit 对 dense 高频跳接素材的兼容性（一次性脚本）。

步骤：
1. 用取证 2 标 ✅ 的组 4 的 4 个真卖点句（57/58/64/65）切出视频片段（按 raw 容器时间轴校准）
2. 按原序 concat 成 ~26.7s dense 素材
3. 调 ``package_clip``（smartedit 8 豆，只跑 1 次）→ 记输入/成片时长 + 缩水率

用法：
  uv run python archive/spikes/spike_dense_smartedit.py build
  uv run python archive/spikes/spike_dense_smartedit.py submit     # 扣 8 豆，只跑一次
  uv run python archive/spikes/spike_dense_smartedit.py report
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSION = "7719888801599179541"
RAW = ROOT / f"data/sessions/{SESSION}/raw/{SESSION}.mp4"
SPIKE = ROOT / "data/spike/dense"
DENSE_DIR = SPIKE / "g04_dense"
MATERIAL = DENSE_DIR / "group04_dense_素材.mp4"
PACKAGE_DIR = SPIKE / "g04_dense_package"
META_PATH = SPIKE / "03_smartedit.json"

from liveclip.concat import concat_videos  # noqa: E402
from liveclip.cut import cut_range  # noqa: E402
from liveclip.core.probe import probe  # noqa: E402
from liveclip.copy import parse_transcript_sentences  # noqa: E402

# 组 4 的 ✅ 真卖点句（取证 2 标注 TP）
SENT_INDICES = [57, 58, 64, 65]


def _factor() -> float:
    """raw 容器时间轴 / 解码音频(transcript)时间轴 的缩放因子。

    实测：raw.mp4 容器标称 3462.07s，解码音频 3444.44s（HE-AAC 包 PTS 间距
    比实际样本长 0.512%）⇒ 在 raw 上用 ffmpeg -ss 按 transcript 秒数切会
    系统性提前（末尾累计 ~17.6s）。切 raw 必须乘此因子。
    """
    transcript = json.loads(
        (ROOT / f"data/sessions/{SESSION}/segments/transcript.json").read_text(encoding="utf-8")
    )
    duration = probe(RAW).duration_seconds
    return duration / float(transcript["audio_duration_s"])


def build() -> None:
    payload = json.loads(
        (ROOT / f"data/sessions/{SESSION}/segments/transcript.json").read_text(encoding="utf-8")
    )
    sents = parse_transcript_sentences(payload)
    fac = _factor()
    DENSE_DIR.mkdir(parents=True, exist_ok=True)
    parts = []
    seg_meta = []
    for idx in SENT_INDICES:
        s = sents[idx]
        part = DENSE_DIR / f"sent{idx:03d}.mp4"
        cut_range(
            RAW, part,
            start=s.start * fac, end=s.end * fac,
            preset="veryfast", crf=20,
        )
        parts.append(part)
        seg_meta.append({
            "index": idx, "transcript_start": s.start, "transcript_end": s.end,
            "container_start": round(s.start * fac, 3), "container_end": round(s.end * fac, 3),
            "duration_s": round(s.end - s.start, 3), "text": s.text,
        })
        print(f"cut sent{idx:03d}: {s.start:.2f}-{s.end:.2f} -> container {s.start*fac:.2f}-{s.end*fac:.2f}")
    res = concat_videos(parts, MATERIAL, reencode=True, preset="veryfast", crf=20)
    info = probe(MATERIAL)
    meta = {
        "stage": "built",
        "factor_raw_container_over_transcript": round(fac, 6),
        "sentences": seg_meta,
        "input_duration_s": round(info.duration_seconds, 3),
        "material": str(MATERIAL),
        "concat_result": {k: getattr(res, k) for k in dir(res) if not k.startswith("_") and not callable(getattr(res, k))},
    }
    META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("material duration:", info.duration_seconds)


def submit() -> None:
    from liveclip.package import package_clip

    meta = json.loads(META_PATH.read_text(encoding="utf-8"))
    if meta.get("stage") in ("submitted", "done", "submitted_pending"):
        raise SystemExit("已经提交过 smartedit（止损：不重复扣豆）")
    PACKAGE_DIR.mkdir(parents=True, exist_ok=True)
    meta["stage"] = "submitting"
    META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    try:
        res = package_clip(
            MATERIAL,
            PACKAGE_DIR,
            ledger_key=f"spike-dense-g04",
            title="dense素材测试",
            sku="",
            apply_overlay=False,
            ledger_writer=None,
            min_final_duration=15.0,
            wait_timeout=600.0,
        )
        meta["result"] = {
            "status": res.status,
            "message": res.message,
            "session_id": getattr(res, "session_id", None),
            "task_ids": list(getattr(res, "task_ids", ()) or ()),
            "clip_path": str(getattr(res, "clip_path", "")),
            "final_duration": getattr(res, "final_duration", None),
        }
        meta["stage"] = "done" if res.status in ("packaged", "dropped", "dry_run") else "submitted_pending"
    except Exception as exc:  # noqa: BLE001
        meta["stage"] = "error"
        meta["error"] = f"{type(exc).__name__}: {exc}"
        META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        raise
    META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(meta.get("result"), ensure_ascii=False, indent=2))


def report() -> None:
    """扫 package 目录 / _raw，实测成片时长并与输入对比。"""
    meta = json.loads(META_PATH.read_text(encoding="utf-8"))
    inp = meta["input_duration_s"]
    candidates = []
    for p in sorted(PACKAGE_DIR.rglob("*.mp4")):
        if "_work" in p.parts:
            continue
        try:
            d = probe(p).duration_seconds
        except Exception as exc:  # noqa: BLE001
            d = None
            print("probe fail", p, exc)
        candidates.append({"path": str(p), "duration_s": round(d, 3) if d else None})
    finals = [c for c in candidates if c["duration_s"]]
    # 最终成片 = 不在 _raw 下的那个（若有）
    out_clips = [c for c in finals if "_raw" not in Path(c["path"]).parts]
    raw_clips = [c for c in finals if "_raw" in Path(c["path"]).parts]
    final = out_clips[0] if out_clips else (raw_clips[0] if raw_clips else (finals[0] if finals else None))
    summary = {
        "input_duration_s": inp,
        "candidates": candidates,
        "final_pick": final,
        "shrink_ratio": round(final["duration_s"] / inp, 4) if final else None,
        "shrink_pct": round((1 - final["duration_s"] / inp) * 100, 1) if final else None,
        "abnormal_shrink_lt_50pct": (bool(final and final["duration_s"] < 0.5 * inp)),
    }
    meta["report"] = summary
    META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "build"
    {"build": build, "submit": submit, "report": report}[action]()
