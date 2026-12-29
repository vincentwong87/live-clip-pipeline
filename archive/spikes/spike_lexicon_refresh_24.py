"""2.4 S-2.4-2：词库补齐后刷新快照「词库层输入」—— 一次性验证脚本（STD-011）。

用法::

    uv run python archive/spikes/spike_lexicon_refresh_24.py            # dry-run（只打印）
    uv run python archive/spikes/spike_lexicon_refresh_24.py --apply   # 写回快照（先备份原件）

背景：benchmark v1 的快照（ADR-055）冻结了 ``snapshot/<sid>/scoring/unmatched_words.json``
（改词库前的 212 个未命中词）。eval 的词库层直接读该文件，不重新匹配 —— 所以改了
STD-005 术语表后跑 ``benchmark run`` 仍读旧词表结果（恒持平 212）。

本脚本按 scoring 的**同一套匹配逻辑**（先 ``correct_text`` 纠错、再
``match_selling_points`` 子串匹配，对当前 STD-005）对冻结快照的候选词做**离线重匹配**：
仍不命中的词保留（原 ``count`` 不变），新命中的词移出 ⇒ 得到「当前词表下」的
unmatched_words.json。逐场条数须与 03 报告口径一致（212 → 163：988 52→44 / 654 160→119）。

⚠️ 只刷「词库层评测输入」这一个文件（eval 读的那份）；不动 gold、不动 baseline、
不动 snapshot 下其他文件（quality_score.json 的行级 unmatched_words 是 scoring 当刻留痕，保留）。
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

from liveclip_benchmark.eval import load_manifest
from liveclip.glossary import correct_text, match_selling_points

DATA_ROOT = Path("data")
VERSION = "v1"
OUT_DIR = Path("data/spike/dense/v24-acceptance-20261229")
BACKUP_DIR = OUT_DIR / "snapshot_unmatched_backup"


def _refresh_one(rows: list[Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    kept: list[dict[str, Any]] = []
    matched: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, dict):
            word = str(row.get("word", ""))
            count = int(row.get("count", 1) or 1)
        else:
            word, count = str(row), 1
        fixed = correct_text(word)
        result = match_selling_points([fixed])
        if result["unmatched"]:
            kept.append({"word": word, "count": count})
        else:
            matched.append(
                {
                    "word": word,
                    "fixed": fixed,
                    "strong": list(result["strong_hits"]),
                    "carrier": list(result["carrier_hits"]),
                    "weak": list(result["weak_hits"]),
                }
            )
    return kept, matched


def main() -> None:
    apply = "--apply" in sys.argv[1:]
    manifest = load_manifest(DATA_ROOT)
    entry = manifest.get(VERSION)
    if entry is None:
        raise SystemExit(f"manifest 无版本 {VERSION}")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if apply:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {"version": VERSION, "apply": apply, "sessions": {}}
    total_before = 0
    total_after = 0
    for sess in entry.sessions:
        sid = sess.session_id
        snap = (
            DATA_ROOT
            / "benchmark"
            / VERSION
            / "snapshot"
            / sid
            / "scoring"
            / "unmatched_words.json"
        )
        rows = json.loads(snap.read_text(encoding="utf-8"))
        kept, matched = _refresh_one(rows)
        total_before += len(rows)
        total_after += len(kept)
        summary["sessions"][sid] = {
            "before": len(rows),
            "after": len(kept),
            "matched_by_glossary": len(matched),
            "matched_sample": matched[:5],
        }
        (OUT_DIR / f"unmatched_words.refreshed.{sid}.json").write_text(
            json.dumps(kept, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (OUT_DIR / f"unmatched_words.newly_matched.{sid}.json").write_text(
            json.dumps(matched, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if apply:
            backup = BACKUP_DIR / f"{sid}.unmatched_words.orig.json"
            if not backup.exists():
                shutil.copy2(snap, backup)
            snap.write_text(json.dumps(kept, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{sid}: {len(rows)} -> {len(kept)}（新命中 {len(matched)}）")
    summary["total"] = {"before": total_before, "after": total_after}
    (OUT_DIR / "lexicon_refresh_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"TOTAL: {total_before} -> {total_after} | apply={apply}")


if __name__ == "__main__":
    main()
