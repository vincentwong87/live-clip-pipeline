"""spike-dense 取证 3 补测：smartedit 缩水触发条件对照（一次性取证脚本）。

复用 ``spike_dense_smartedit.py`` 的切法（容器因子 / cut_range / concat_videos /
package_clip / probe），把句号列表与目录参数化，跑两个控制变量样本（最多 + 样本 C）：

- A（组 4，换句跳接）：55 + 57 + 65 —— 55→57 跳 2.46s、57→65 跳 41.52s（大跳接）
- B（组 31，连续句对照）：229 + 230 + 231 —— gap 0.48s / 0.24s，无跳接
- C（条件追加，仅当 A、B 都缩水时跑）：组 31 连续句 228+229+230+231+233 ≈ 41.3s

用法：
  uv run python archive/spikes/spike_dense_shrink_retest.py build A
  uv run python archive/spikes/spike_dense_shrink_retest.py submit A     # 扣 8 豆，每样本仅一次
  uv run python archive/spikes/spike_dense_shrink_retest.py report A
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
RETEST = SPIKE / "retest"

from liveclip.concat import concat_videos  # noqa: E402
from liveclip.cut import cut_range  # noqa: E402
from liveclip.core.probe import probe  # noqa: E402
from liveclip.copy import parse_transcript_sentences  # noqa: E402

SAMPLES: dict[str, dict] = {
    "A": {"group": 4, "sentences": [55, 57, 65], "note": "换句跳接（55→57 跳 2.46s、57→65 跳 41.52s）"},
    "B": {"group": 31, "sentences": [229, 230, 231], "note": "连续句对照（gap 0.48s/0.24s）"},
    "C": {"group": 31, "sentences": [228, 229, 230, 231, 233], "note": "条件追加：连续句更长素材"},
}


def _factor() -> float:
    transcript = json.loads(
        (ROOT / f"data/sessions/{SESSION}/segments/transcript.json").read_text(encoding="utf-8")
    )
    duration = probe(RAW).duration_seconds
    return duration / float(transcript["audio_duration_s"])


def _meta_path(label: str) -> Path:
    return RETEST / f"{label}.json"


def _material(label: str) -> Path:
    return RETEST / f"{label}_素材.mp4"


def _package_dir(label: str) -> Path:
    return RETEST / f"{label}_package"


def build(label: str) -> None:
    label = label.upper()
    cfg = SAMPLES[label]
    payload = json.loads(
        (ROOT / f"data/sessions/{SESSION}/segments/transcript.json").read_text(encoding="utf-8")
    )
    sents = parse_transcript_sentences(payload)
    fac = _factor()
    work = RETEST / f"{label}_parts"
    work.mkdir(parents=True, exist_ok=True)
    material = _material(label)
    parts = []
    seg_meta = []
    for idx in cfg["sentences"]:
        s = sents[idx]
        part = work / f"sent{idx:03d}.mp4"
        if not part.exists():
            cut_range(
                RAW,
                part,
                start=s.start * fac,
                end=s.end * fac,
                preset="veryfast",
                crf=20,
            )
        parts.append(part)
        seg_meta.append(
            {
                "index": idx,
                "transcript_start": round(s.start, 3),
                "transcript_end": round(s.end, 3),
                "container_start": round(s.start * fac, 3),
                "container_end": round(s.end * fac, 3),
                "duration_s": round(s.end - s.start, 3),
                "text": s.text,
            }
        )
        print(f"cut sent{idx:03d}: {s.start:.2f}-{s.end:.2f} -> container {s.start * fac:.2f}-{s.end * fac:.2f}")
    res = concat_videos(parts, material, reencode=True, preset="veryfast", crf=20)
    info = probe(material)
    gaps = []
    for a, b in zip(seg_meta, seg_meta[1:]):
        gaps.append(round(b["transcript_start"] - a["transcript_end"], 3))
    meta = {
        "stage": "built",
        "label": label,
        "group": cfg["group"],
        "note": cfg["note"],
        "factor_raw_container_over_transcript": round(fac, 6),
        "sentences": seg_meta,
        "inter_sentence_gaps_s": gaps,
        "input_duration_s": round(info.duration_seconds, 3),
        "material": str(material),
        "concat_result": {
            k: getattr(res, k)
            for k in dir(res)
            if not k.startswith("_") and not callable(getattr(res, k))
        },
    }
    _meta_path(label).write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("material duration:", info.duration_seconds, "gaps:", gaps)


def submit(label: str) -> None:
    from liveclip.package import package_clip

    label = label.upper()
    meta_path = _meta_path(label)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("stage") in ("submitted", "done", "submitted_pending", "submitting"):
        raise SystemExit("已经提交过 smartedit（止损：不重复扣豆）")
    material = Path(meta["material"])
    if not material.exists():
        raise SystemExit(f"素材不存在：{material}（先 build）")
    pkg = _package_dir(label)
    pkg.mkdir(parents=True, exist_ok=True)
    meta["stage"] = "submitting"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    try:
        res = package_clip(
            material,
            pkg,
            ledger_key=f"spike-dense-retest-{label}",
            title="dense素材补测",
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
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        raise
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(meta.get("result"), ensure_ascii=False, indent=2))


def _asr_clip(path: Path) -> dict:
    from liveclip.asr import extract_audio, transcribe

    wav = Path("/tmp/spike_diag") / f"retest_{path.stem}.wav"
    if not wav.parent.exists():
        wav.parent.mkdir(parents=True, exist_ok=True)
    extract_audio(path, wav)
    r = transcribe(wav)
    return {
        "duration_s": round(r.audio_duration_s, 2),
        "text": r.text,
        "sentences": [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text} for s in r.sentences],
    }


def report(label: str) -> None:
    label = label.upper()
    meta_path = _meta_path(label)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    inp = meta["input_duration_s"]
    pkg = _package_dir(label)
    candidates = []
    for p in sorted(pkg.rglob("*.mp4")):
        if "_work" in p.parts:
            continue
        try:
            d = probe(p).duration_seconds
        except Exception as exc:  # noqa: BLE001
            d = None
            print("probe fail", p, exc)
        candidates.append({"path": str(p), "duration_s": round(d, 3) if d else None})
    finals = [c for c in candidates if c["duration_s"]]
    out_clips = [c for c in finals if "_raw" not in Path(c["path"]).parts]
    raw_clips = [c for c in finals if "_raw" in Path(c["path"]).parts]
    final = out_clips[0] if out_clips else (raw_clips[0] if raw_clips else (finals[0] if finals else None))
    final_path = Path(final["path"]) if final else None
    asr = None
    if final_path is not None:
        try:
            asr = _asr_clip(final_path)
        except Exception as exc:  # noqa: BLE001
            asr = {"error": f"{type(exc).__name__}: {exc}"}
            print("asr fail", exc)
    summary = {
        "label": label,
        "input_duration_s": inp,
        "candidates": candidates,
        "final_pick": final,
        "shrink_ratio": round(final["duration_s"] / inp, 4) if final else None,
        "shrink_pct": round((1 - final["duration_s"] / inp) * 100, 1) if final else None,
        "abnormal_shrink_lt_50pct": (bool(final and final["duration_s"] < 0.5 * inp)),
        "output_asr": asr,
    }
    meta["report"] = summary
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("candidates", "output_asr")}, ensure_ascii=False, indent=2))
    if asr and "text" in asr:
        print("ASR:", asr["text"])


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "build"
    if action not in ("build", "submit", "report"):
        raise SystemExit(f"未知动作：{action}")
    if len(sys.argv) < 3 or sys.argv[2].upper() not in SAMPLES:
        raise SystemExit("用法：script.py <build|submit|report> <A|B|C>")
    {"build": build, "submit": submit, "report": report}[action](sys.argv[2].upper())
