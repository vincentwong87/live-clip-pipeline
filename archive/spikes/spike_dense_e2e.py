"""prompt-03-dense-e2e-run 一次性探针：dense 成片抽样（package + ASR 卖点保留）。

用法：
  uv run python archive/spikes/spike_dense_e2e.py submit <group>
  uv run python archive/spikes/spike_dense_e2e.py analyze <group>
  uv run python archive/spikes/spike_dense_e2e.py report
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ROOT = REPO / "data/spike/dense/e2e/root"
OUT = REPO / "data/spike/dense/e2e"
SID = "7719888801599179541"
SKUS = {
    4: "101-25C10",
    8: "DENSE-SPIKE-G8",
    5: "101-CMC26001/CMC26002",
    26: "101-CMC26063",
}


def _copy_rows() -> list[dict]:
    p = ROOT / f"sessions/{SID}/segments/copy.json"
    return json.loads(p.read_text(encoding="utf-8"))


def _start_for(group: int) -> float:
    for row in _copy_rows():
        if int(row.get("style_index", 0) or 0) == group:
            return float(row.get("start", 0.0) or 0.0)
    raise SystemExit(f"copy.json 无 group{group}")


def _trim_row(group: int) -> dict:
    rep = json.loads(
        (ROOT / f"recut/{SID}/trimmed/trim_report.json").read_text(encoding="utf-8")
    )
    for row in rep["rows"]:
        if int(row["group"]) == group:
            return row
    raise SystemExit(f"trim_report.json 无 group{group}")


def cmd_submit(group: int) -> int:
    runs = OUT / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    sku = SKUS[group]
    argv = [
        sys.executable,
        "scripts/run_package.py",
        "--root",
        str(ROOT),
        "--config",
        "config.toml",
        "--session",
        SID,
        "--recut-session",
        SID,
        "--style-index",
        str(group),
        "--sku",
        sku,
        "--max-items",
        "1",
        "--submit",
    ]
    t0 = time.monotonic()
    proc = subprocess.run(argv, cwd=REPO, capture_output=True, text=True, timeout=900)
    payload = {
        "group": group,
        "sku": sku,
        "argv": argv,
        "returncode": proc.returncode,
        "elapsed_s": round(time.monotonic() - t0, 1),
        "stdout_tail": proc.stdout[-4000:],
        "stderr_tail": proc.stderr[-2000:],
        "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (runs / f"g{group:02d}_submit.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"group{group} rc={proc.returncode} elapsed={payload['elapsed_s']}s")
    print(proc.stdout[-1000:])
    if proc.stderr.strip():
        print("STDERR:", proc.stderr[-500:])
    return proc.returncode


def cmd_analyze(group: int) -> int:
    from liveclip.asr import extract_audio, transcribe
    from liveclip.core.probe import probe
    from liveclip.trim15 import match_level

    runs = OUT / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    row = _trim_row(group)
    hits = list(row.get("selling_points_hit", []))
    picked_seconds = float(row.get("picked_seconds", 0.0))
    start = _start_for(group)
    pkg = ROOT / f"sessions/{SID}/clips/_packaged"
    mp4 = pkg / f"{SID}@{start:.3f}.mp4"
    meta = pkg / f"{SID}@{start:.3f}.json"
    result: dict = {
        "group": group,
        "ledger_key": f"{SID}@{start:.3f}",
        "picked_seconds": picked_seconds,
        "picked_sentences": row.get("picked_sentences"),
        "short_of_target": row.get("short_of_target"),
        "selling_points_hit": hits,
        "mp4_exists": mp4.exists(),
        "meta_exists": meta.exists(),
    }
    if not mp4.exists():
        result["status"] = "dropped_or_missing"
        # 找 submit 日志里的 dropped 证据
        sub = runs / f"g{group:02d}_submit.json"
        if sub.exists():
            result["submit_stdout_tail"] = json.loads(sub.read_text(encoding="utf-8"))[
                "stdout_tail"
            ][-1500:]
        (runs / f"g{group:02d}_analysis.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    info = probe(mp4)
    final_s = float(info.duration_seconds)
    wav = Path(f"/tmp/dense_e2e_g{group:02d}.wav")
    extract_audio(mp4, wav)
    tr = transcribe(wav)
    asr_text = tr.text
    kept = [w for w in hits if match_level(w, asr_text) > 0]
    dropped_hits = [w for w in hits if w not in kept]
    result.update(
        {
            "status": "packaged",
            "final_seconds": round(final_s, 3),
            "shrink_ratio": round(final_s / picked_seconds, 4) if picked_seconds else None,
            "shrink_pct": round((1 - final_s / picked_seconds) * 100, 1)
            if picked_seconds
            else None,
            "width": info.width,
            "height": info.height,
            "fps": round(info.fps, 2) if info.fps else None,
            "dropped_threshold_15s": final_s < 15.0,
            "asr_text": asr_text,
            "asr_sentences": [
                {"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text}
                for s in tr.sentences
            ],
            "hits_kept": kept,
            "hits_missing": dropped_hits,
            "retention": f"{len(kept)}/{len(hits)}",
            "retention_ratio": round(len(kept) / len(hits), 3) if hits else None,
        }
    )
    if meta.exists():
        m = json.loads(meta.read_text(encoding="utf-8"))
        result["meta_style_code"] = m.get("style_code")
        result["meta_title"] = m.get("title")
    (runs / f"g{group:02d}_analysis.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"g{group}: picked={picked_seconds:.3f}s final={final_s:.3f}s "
        f"shrink={result['shrink_pct']}% retention={result['retention']} "
        f"missing={dropped_hits}"
    )
    print("ASR:", asr_text[:300])
    return 0


def cmd_report() -> int:
    runs = OUT / "runs"
    rows = []
    for group in sorted(SKUS):
        p = runs / f"g{group:02d}_analysis.json"
        if p.exists():
            rows.append(json.loads(p.read_text(encoding="utf-8")))
        else:
            rows.append({"group": group, "status": "not_run"})
    for r in rows:
        print(json.dumps({k: r.get(k) for k in (
            "group", "status", "picked_seconds", "final_seconds", "shrink_pct",
            "retention", "hits_kept", "hits_missing", "short_of_target",
        )}, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    ps = sub.add_parser("submit")
    ps.add_argument("group", type=int)
    pa = sub.add_parser("analyze")
    pa.add_argument("group", type=int)
    sub.add_parser("report")
    args = parser.parse_args(argv)
    if args.cmd == "submit":
        return cmd_submit(args.group)
    if args.cmd == "analyze":
        return cmd_analyze(args.group)
    return cmd_report()


if __name__ == "__main__":
    raise SystemExit(main())
