"""prompt-03-dense-e2e-followup 任务 2：卖点句保留率口径验证（一次性探针，零豆纯计算）。

目的：验证「char n-gram 最大重叠率」能否替代 ``match_level`` 字面匹配，
不把 ASR 同音/漏字/转述误判成「卖点句被删」。

口径（prompt 写死）：
1. 归一化：短语与 ASR 两侧都去掉空白 + 标点（``[\\W_]+``）。
2. char n-gram 取**集合**（去重），n = 2 / 3 各算一版；``len(sp) < n`` ⇒ 标 N/A。
3. 在归一化 ASR 全文上滑窗，窗长 = 短语归一化字数 L、步长 1 字（末尾不足取剩余子串）。
4. 最大重叠率 = max_窗口 |sp_ngrams ∩ win_ngrams| / |sp_ngrams|。
5. 命中：最大重叠率 >= 阈值（0.3 / 0.4 / 0.5 / 0.6，主看 0.5）。

数据：``data/spike/dense/e2e/runs/g{04,08,26}_analysis.json``（成片 ASR + 卖点短语）。
产出：``data/spike/dense/e2e/retention/retention.json``（逐短语明细 + 汇总）。

用法：
  uv run python archive/spikes/spike_dense_retention.py
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from liveclip.trim15 import match_level

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data/spike/dense/e2e"
RUNS = OUT / "runs"
DEST = OUT / "retention"
GROUPS: tuple[int, ...] = (4, 8, 26)
THRESHOLDS: tuple[float, ...] = (0.3, 0.4, 0.5, 0.6)
N_GRAMS: tuple[int, ...] = (2, 3)

# 去掉空白与标点（中文全角标点、英文标点在 Python 里都是 \W）
_NON_WORD = re.compile(r"[\W_]+")


def normalize(text: str) -> str:
    """去空白 + 去标点。"""
    return _NON_WORD.sub("", text)


def ngrams(text: str, n: int) -> set[str]:
    """字符 n-gram 集合（去重）；``len(text) < n`` 返回空集。"""
    if len(text) < n:
        return set()
    return {text[i : i + n] for i in range(len(text) - n + 1)}


def max_overlap(phrase: str, asr: str, n: int) -> tuple[float | None, str]:
    """短语与 ASR 的最大 char n-gram 重叠率 + 命中窗口。

    :param phrase: 已归一化的卖点短语
    :param asr: 已归一化的成片 ASR 全文
    :param n: n-gram 的 n
    :return: ``(最大重叠率, 命中窗口)``；``len(phrase) < n`` ⇒ ``(None, "")``
    """
    if len(phrase) < n:
        return None, ""
    p_grams = ngrams(phrase, n)
    if not p_grams:
        return None, ""
    length = len(phrase)
    if not asr:
        return 0.0, ""
    best = 0.0
    best_win = ""
    for i in range(max(0, len(asr) - length) + 1):
        win = asr[i : i + length]
        w_grams = ngrams(win, n)
        ratio = len(p_grams & w_grams) / len(p_grams)
        if ratio > best:
            best = ratio
            best_win = win
    return best, best_win


def build_rows() -> list[dict[str, Any]]:
    """逐组逐短语计算明细。"""
    rows: list[dict[str, Any]] = []
    for group in GROUPS:
        path = RUNS / f"g{group:02d}_analysis.json"
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        asr_raw = str(data.get("asr_text", "") or "")
        asr = normalize(asr_raw)
        phrases = data.get("selling_points_hit", [])
        if not isinstance(phrases, list):
            raise SystemExit(f"g{group:02d}_analysis.json 的 selling_points_hit 不是数组")
        for phrase_obj in phrases:
            phrase = str(phrase_obj)
            lit = match_level(phrase, asr_raw)
            norm = normalize(phrase)
            per_n: dict[str, dict[str, Any]] = {}
            for n in N_GRAMS:
                ratio, win = max_overlap(norm, asr, n)
                hits = {
                    f"{t:.1f}": (ratio is not None and ratio >= t) for t in THRESHOLDS
                }
                per_n[str(n)] = {
                    "max_ratio": None if ratio is None else round(ratio, 4),
                    "window": win,
                    "hits": hits,
                }
            rows.append(
                {
                    "group": group,
                    "phrase": phrase,
                    "normalized_phrase": norm,
                    "length": len(norm),
                    "literal_match_level": lit,
                    "literal_kept": lit > 0,
                    "human_kept": True,  # 上轮 FINDINGS §1 人工核对：三组卖点内容全在
                    "ngram": per_n,
                }
            )
    return rows


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """按 n / 阈值汇总保留率 + 字面基线。"""
    literal: dict[str, Any] = {}
    total_lit = 0
    total_all = 0
    for group in GROUPS:
        g_rows = [r for r in rows if r["group"] == group]
        kept = sum(1 for r in g_rows if r["literal_kept"])
        literal[str(group)] = {"kept": kept, "total": len(g_rows)}
        total_lit += kept
        total_all += len(g_rows)
    literal["total"] = {"kept": total_lit, "total": total_all}

    summary: dict[str, Any] = {"literal": literal}
    for n in N_GRAMS:
        key = str(n)
        per_t: dict[str, Any] = {}
        for t in THRESHOLDS:
            tkey = f"{t:.1f}"
            per_group: dict[str, Any] = {}
            hit_total = 0
            app_total = 0
            for group in GROUPS:
                g_rows = [r for r in rows if r["group"] == group]
                applicable = [
                    r for r in g_rows if r["ngram"][key]["max_ratio"] is not None
                ]
                hit = sum(1 for r in applicable if r["ngram"][key]["hits"][tkey])
                per_group[str(group)] = {
                    "hit": hit,
                    "applicable": len(applicable),
                    "na": len(g_rows) - len(applicable),
                }
                hit_total += hit
                app_total += len(applicable)
            per_t[tkey] = {
                "groups": per_group,
                "total": {"hit": hit_total, "applicable": app_total},
            }
        summary[f"ngram_{key}"] = per_t
    return summary


def print_tables(rows: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    """把明细表 / 阈值扫描表打到 stdout（供人核对与抄进 FINDINGS）。"""
    print("== 逐短语明细 ==")
    print("| 组 | 卖点短语 | L | 字面 match_level | 2-gram max | 2-gram 窗口 | 3-gram max | 3-gram 窗口 |")
    print("|---|---|---|---|---|---|---|---|")
    for r in rows:
        n2 = r["ngram"]["2"]
        n3 = r["ngram"]["3"]
        r2 = "N/A" if n2["max_ratio"] is None else f"{n2['max_ratio']:.3f}"
        r3 = "N/A" if n3["max_ratio"] is None else f"{n3['max_ratio']:.3f}"
        print(
            f"| g{r['group']} | {r['phrase']} | {r['length']} | {r['literal_match_level']} "
            f"| {r2} | {n2['window'] or '—'} | {r3} | {n3['window'] or '—'} |"
        )

    print("\n== 阈值扫描（按 n / 阈值：每组 命中/适用）==")
    for key in ("ngram_2", "ngram_3"):
        print(f"\n### {key}")
        print("| 阈值 | g4 | g8 | g26 | 合计 |")
        print("|---|---|---|---|---|")
        for t in THRESHOLDS:
            tkey = f"{t:.1f}"
            pt = summary[key][tkey]
            cells = []
            for group in GROUPS:
                g = pt["groups"][str(group)]
                na = f"（N/A {g['na']}）" if g["na"] else ""
                cells.append(f"{g['hit']}/{g['applicable']}{na}")
            tot = pt["total"]
            print(f"| {tkey} | " + " | ".join(cells) + f" | {tot['hit']}/{tot['applicable']} |")

    print("\n== 字面基线 ==")
    lit = summary["literal"]
    for group in GROUPS:
        g = lit[str(group)]
        print(f"g{group}: {g['kept']}/{g['total']}")
    print(f"合计: {lit['total']['kept']}/{lit['total']['total']}")

    # 0.5 阈值下「救不回」（判缺失）的短语清单
    print("\n== 阈值 0.5 判缺失的短语（按 n）==")
    for n in N_GRAMS:
        key = str(n)
        missing = [
            r
            for r in rows
            if r["ngram"][key]["max_ratio"] is None or not r["ngram"][key]["hits"]["0.5"]
        ]
        print(f"n={n}:")
        for r in missing:
            ratio = r["ngram"][key]["max_ratio"]
            ratio_s = "N/A" if ratio is None else f"{ratio:.3f}"
            print(f"  g{r['group']} L={r['length']} [{ratio_s}] {r['phrase']}")


def main() -> int:
    rows = build_rows()
    summary = summarize(rows)
    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": [f"runs/g{g:02d}_analysis.json" for g in GROUPS],
        "thresholds": list(THRESHOLDS),
        "n_grams": list(N_GRAMS),
        "rows": rows,
        "summary": summary,
    }
    DEST.mkdir(parents=True, exist_ok=True)
    (DEST / "retention.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print_tables(rows, summary)
    print(f"\nwrote {DEST / 'retention.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
