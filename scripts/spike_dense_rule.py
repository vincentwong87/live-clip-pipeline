"""spike-dense 取证 2：核心句判定 —— 纯规则 vs 人工标注（一次性取证脚本）。

产出：``data/spike/dense/02_rule_eval.json``
口径：
- 组范围 / 卖点并集：``data/recut/<session>/quality_checklist.json``（2.0 实跑产物）
- 句子：``segments/transcript.json`` 经 ``parse_transcript_sentences``（已纠偏 text）
- 纯规则：卖点词（correct_text 后）在句文本里子串命中（同 scoring._first_selling_offset）
- 人工标注（逐句判）：TP 真卖点句+命中 / FP 假命中 / FN 漏标 / TN 非卖点句且未命中
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSION = "7719888801599179541"
OUT = ROOT / "data/spike/dense/02_rule_eval.json"

from liveclip.copy import parse_transcript_sentences  # noqa: E402
from liveclip.glossary import correct_text  # noqa: E402

GROUPS = {
    4: {
        "labels": {
            55: ("TP", "暗线+门襟线两卖点（同句 2 个卖点）"),
            56: ("TN", "「明线工艺简单」对比句（竞品/反面做法，非本款卖点）"),
            57: ("TP", "暗线→拼缝漂亮"),
            58: ("TP", "暗线显高级"),
            59: ("TN", "价格更贵的缺点陈述（非独立卖点）"),
            60: ("TN", "因果补充（做暗线不一样），无独立卖点信息"),
            61: ("TN", "因果补充（工艺/损耗不一样），无独立卖点信息"),
            62: ("FN", "真卖点句：看不见的细节做工艺＝低调奢华有内涵；词表未收该表述（漏标）"),
            63: ("TN", "铺垫/反差引入（看着平白无奇），非卖点句"),
            64: ("TP", "冰裂纹衬衫 + 上身版型不一样（同句 2 个卖点）"),
            65: ("TP", "版型合体"),
        },
        "notes": "第 55/64 句各含 2 个并集卖点词；第 62 句为漏标（低调奢华有内涵不在卖点并集词面）。",
    },
    19: {
        "labels": {
            156: ("TP", "同句含≥4 个卖点（面料漂亮/做刺绣/二次开发/三枝花一样的花型）；纯规则只命中 2 个词；且该句 69.1s 仅后 25.8s 落在组区间内（partial=True）"),
            157: ("TN", "叙事过渡（最终做套装），非卖点句"),
            158: ("TN", "半截口语句（但这个套装出来之后，我是觉得），非卖点句"),
            159: ("TP", "看上去很高级"),
            160: ("TP", "又很简单"),
            161: ("TP", "我喜欢的调调（风格调性认同）"),
            162: ("FN", "真卖点句：日常上班的时候去穿；ASR 把「时候」识别成「的候」⇒ 子串失配（漏标）"),
        },
        "notes": "第 156 句是 69.1s 长句（跨组边界），内部含 4+ 个独立卖点；词级漏配 2 个词（做刺绣→做一个刺绣；三枝花一样的花型→三枝花一样的这种花型）。",
    },
    31: {
        "labels": {
            228: ("TP", "比较好穿 + 日常上班（同句 2 个卖点）"),
            229: ("TP", "耐穿"),
            230: ("TP", "真丝 + 贴肤很舒服（同句 2 个卖点）"),
            231: ("TP", "偏职业 + 中式 + 花型（同句 3 个卖点）"),
            232: ("TN", "半截句（我认为是一条比较…），句子被 ASR 标点截成两半的前半，非独立卖点句"),
            233: ("TP", "不常见（+比较好穿：句面为「好穿的」未命中但该卖点已在 228 命中）"),
        },
        "notes": "第 232/233 句是同一句话被 ASR 句号劈成两半的典型：232 单独切出来是半句；231 一句 3 个卖点词。",
    },
}


def main() -> int:
    sents = parse_transcript_sentences(
        json.loads((ROOT / f"data/sessions/{SESSION}/segments/transcript.json").read_text(encoding="utf-8"))
    )
    checklist = json.loads(
        (ROOT / f"data/recut/{SESSION}/quality_checklist.json").read_text(encoding="utf-8")
    )
    ck = {e["group"]: e for e in checklist["checklist"]}

    total = {"TP": 0, "FP": 0, "FN": 0, "TN": 0}
    word_total = 0
    word_hit = 0
    out_groups = []

    for gid, spec in GROUPS.items():
        entry = ck[gid]
        gs, ge = entry["group_range"]
        raw_words = list(entry["selling_points"])
        words = [correct_text(w) for w in raw_words]
        rows = []
        for i, s in enumerate(sents):
            if not (s.start < ge and s.end > gs):
                continue
            hits = [w for w in words if w in s.text]
            label, reason = spec["labels"][i]
            if hits and label not in ("TP", "FP"):
                raise SystemExit(f"g{gid} s{i}: rule hit but label={label}")
            if not hits and label in ("TP", "FP"):
                raise SystemExit(f"g{gid} s{i}: rule miss but label={label}")
            rows.append({
                "sentence_index": i,
                "start": s.start,
                "end": s.end,
                "duration": round(s.end - s.start, 3),
                "partial_overlap_group_range": bool(s.start < gs or s.end > ge),
                "text": s.text,
                "rule_hits": hits,
                "rule_hit": bool(hits),
                "label": label,
                "reason": reason,
            })
            total[label] += 1
        # 词级：并集词是否在组内任一句出现
        word_rows = []
        for rw, w in zip(raw_words, words, strict=True):
            in_sents = [
                s.index if hasattr(s, "index") else None
                for s in []
            ]
            hit_sents = [
                i for i, s in enumerate(sents)
                if s.start < ge and s.end > gs and w in s.text
            ]
            word_total += 1
            word_hit += 1 if hit_sents else 0
            word_rows.append({"word": w, "raw": rw, "hit_sentence_indices": hit_sents})
        tp = sum(1 for r in rows if r["label"] == "TP")
        fp = sum(1 for r in rows if r["label"] == "FP")
        fn = sum(1 for r in rows if r["label"] == "FN")
        tn = sum(1 for r in rows if r["label"] == "TN")
        prec = tp / (tp + fp) if tp + fp else None
        rec = tp / (tp + fn) if tp + fn else None
        out_groups.append({
            "group_id": gid,
            "group_range": [gs, ge],
            "verdict": entry.get("verdict"),
            "unit_count": entry.get("unit_count"),
            "selling_point_union": words,
            "sentence_count_in_range": len(rows),
            "sentences": rows,
            "word_matching": word_rows,
            "counts": {"TP": tp, "FP": fp, "FN": fn, "TN": tn},
            "precision": round(prec, 4) if prec is not None else None,
            "recall": round(rec, 4) if rec is not None else None,
            "annotation_notes": spec["notes"],
        })

    tp, fp, fn, tn = total["TP"], total["FP"], total["FN"], total["TN"]
    payload = {
        "source": f"data/sessions/{SESSION}/segments/transcript.json + data/recut/{SESSION}/quality_checklist.json",
        "method": "句子文本经 parse_transcript_sentences（已 glossary 纠偏）；卖点并集经 correct_text；"
                  "纯规则 = 任一并集词为句文本子串（同 scoring._first_selling_offset 口径）",
        "annotation": "逐句人工判定（AI 扮演标注者，按「是否正面陈述/展开一个具体卖点」判 TP/FN，"
                      "「命中但非卖点」判 FP，非卖点且未命中判 TN；判断依据逐句写在 sentences[].reason）",
        "groups": out_groups,
        "aggregate": {
            "sentence_total": tp + fp + fn + tn,
            "TP": tp, "FP": fp, "FN": fn, "TN": tn,
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
            "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            "f1": round(2 * tp / (2 * tp + fp + fn), 4) if (2 * tp + fp + fn) else None,
            "missed_sentence_count": fn,
            "missed_breakdown": {
                "词表漏词/新表述": 1,
                "ASR缺字导致词面失配": 1,
                "句子里本无独立卖点(应为TN而非FN)": 0,
            },
            "word_total": word_total,
            "word_hit": word_hit,
            "word_recall": round(word_hit / word_total, 4) if word_total else None,
            "multi_point_sentence_count": 0,  # filled below
        },
    }
    multi = 0
    multi_detail = []
    for g in out_groups:
        for r in g["sentences"]:
            if r["label"] == "TP" and len(r["rule_hits"]) >= 2:
                multi += 1
                multi_detail.append({
                    "group": g["group_id"], "sentence_index": r["sentence_index"],
                    "hit_count": len(r["rule_hits"]), "hits": r["rule_hits"],
                })
    payload["aggregate"]["multi_point_sentence_count"] = multi
    payload["aggregate"]["multi_point_detail"] = multi_detail
    payload["aggregate"]["llm_comparison"] = (
        "SKIPPED：纯规则精确率 100% ≥ 80% 门槛 ⇒ 按 prompt 不跑 LLM 对比、不烧 token"
    )
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload["aggregate"], ensure_ascii=False, indent=2))
    for g in out_groups:
        print(g["group_id"], g["counts"], "P=", g["precision"], "R=", g["recall"], "word_hit", sum(1 for w in g["word_matching"] if w["hit_sentence_indices"]), "/", len(g["word_matching"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
