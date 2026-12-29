"""2.4 S-2.4-2：「对外文本 0 错字不退化」离线核对 —— 一次性验证脚本（STD-011）。

用法::

    uv run python archive/spikes/spike_lexicon_typo_guard_24.py

对照两版 STD-005 术语表：

- **改前**：``git show 4c803a4^:docs/standards/005-fabric-glossary.md``（2.4 词库补词前）
- **改后**：工作区 ``docs/standards/005-fabric-glossary.md``（含包 B 补词 + 正绢/法袖映射 + 缠枝花）

对「对外文本」语料（v1 快照 copy.json 22 组 + 生产最新 copy.json 22 组）逐字段跑
``correct_text``（scoring/subcopy 用的同一套词表纠错），核对：

1. 改后词表**没有删除/改写**任何旧映射（旧纠错不会退回）——旧映射在语料上命中的
   错词，在改后纠错结果里必须仍被消掉；
2. 新表相对旧表的全部改动（delta）列出来供人复核，且每一处都能由**新增映射**解释
   （原文本含该错词、改后变正词），否则判为误伤回归；
3. 纠错后残留新增错词 = 0。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, "src")

from liveclip.glossary import Glossary, correct_text, load_glossary, normalize_text

REPO = Path()
OLD_REF = "4c803a4^"
GLOSSARY_REL = "docs/standards/005-fabric-glossary.md"
CORPORA = {
    "snapshot_old_copy": Path("data/benchmark/v1/snapshot/7719888801599179541/copy.json"),
    "prod_new_copy": Path("data/sessions/7719888801599179541/segments/copy.json"),
}
OUT_DIR = Path("data/spike/dense/v24-acceptance-20261229")


def _load_git_glossary(ref: str) -> Glossary:
    raw = subprocess.run(
        ["git", "show", f"{ref}:{GLOSSARY_REL}"],
        capture_output=True,
        check=True,
        cwd=REPO,
    ).stdout
    tmp = OUT_DIR / "glossary_before_24.md"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(raw)
    return load_glossary(tmp)


def _fields(payload: Any) -> list[tuple[Any, str, str]]:
    rows = payload if isinstance(payload, list) else [payload]
    out: list[tuple[Any, str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        gid = row.get("style_index")
        for key in ("title", "description"):
            val = row.get(key)
            if isinstance(val, str) and val.strip():
                out.append((gid, key, val))
        tag = row.get("specific_tag")
        if isinstance(tag, str) and tag.strip():
            out.append((gid, "specific_tag", tag))
        tags = row.get("hashtags")
        if isinstance(tags, list):
            for i, tag in enumerate(tags):
                if isinstance(tag, str) and tag.strip():
                    out.append((gid, f"hashtags[{i}]", tag))
        basis = row.get("basis")
        if isinstance(basis, list):
            for i, item in enumerate(basis):
                if (
                    isinstance(item, dict)
                    and isinstance(item.get("claim"), str)
                    and item["claim"].strip()
                ):
                    out.append((gid, f"basis[{i}].claim", item["claim"]))
    return out


def main() -> int:
    old = _load_git_glossary(OLD_REF)
    new = load_glossary()
    old_pairs = {w: r for w, r in old.wrong_to_right() if w != r}
    new_pairs = {w: r for w, r in new.wrong_to_right() if w != r}
    removed = sorted(set(old_pairs) - set(new_pairs))
    changed = sorted(w for w in old_pairs if w in new_pairs and old_pairs[w] != new_pairs[w])
    added = {w: new_pairs[w] for w in sorted(set(new_pairs) - set(old_pairs))}

    report: dict[str, Any] = {
        "old_ref": OLD_REF,
        "old_terms": len(old.terms),
        "new_terms": len(new.terms),
        "old_mappings": len(old_pairs),
        "new_mappings": len(new_pairs),
        "removed_mappings": removed,
        "changed_mappings": changed,
        "added_mappings": added,
        "corpora": {},
    }
    failures: list[str] = []
    if removed or changed:
        failures.append(f"旧映射被删/被改：removed={removed} changed={changed}")

    for name, path in CORPORA.items():
        payload = json.loads(path.read_text(encoding="utf-8"))
        fields = _fields(payload)
        deltas: list[dict[str, Any]] = []
        old_fix_lost: list[dict[str, Any]] = []
        unexplained: list[dict[str, Any]] = []
        residual: list[dict[str, Any]] = []
        for gid, fname, text in fields:
            norm = normalize_text(text)
            before = correct_text(text, old)
            after = correct_text(text, new)
            # 1) 旧映射纠错不退回：旧表在原文里命中的错词，改后结果不得残留
            for wrong in old_pairs:
                if wrong in norm and wrong in after and old_pairs[wrong] not in norm:
                    old_fix_lost.append(
                        {"group": gid, "field": fname, "wrong": wrong, "after": after[:80]}
                    )
            # 2) 新表相对旧表的改动必须由新增映射解释
            if after != before:
                explained = any(
                    wrong in norm and wrong not in after and right in after
                    for wrong, right in added.items()
                )
                entry = {
                    "group": gid,
                    "field": fname,
                    "before_snippet": before[:100],
                    "after_snippet": after[:100],
                    "explained_by_added_mapping": explained,
                }
                deltas.append(entry)
                if not explained:
                    unexplained.append(entry)
            # 3) 纠错后残留新增错词 = 0
            for wrong in added:
                if wrong in after:
                    residual.append({"group": gid, "field": fname, "wrong": wrong})
        report["corpora"][name] = {
            "fields": len(fields),
            "changed_by_new_mappings": len(deltas),
            "deltas": deltas,
            "old_fix_lost": old_fix_lost,
            "unexplained_changes": unexplained,
            "residual_new_wrong_words": residual,
        }
        if old_fix_lost:
            failures.append(f"{name}: 旧纠错退回 {len(old_fix_lost)} 处")
        if unexplained:
            failures.append(f"{name}: 新映射改动无法解释（疑似误伤）{len(unexplained)} 处")
        if residual:
            failures.append(f"{name}: 纠错后残留新增错词 {residual[:3]}")

    report["ok"] = not failures
    report["failures"] = failures
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "typo_guard.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {k: report[k] for k in ("old_terms", "new_terms", "old_mappings", "new_mappings")},
            ensure_ascii=False,
        )
    )
    print(
        json.dumps(
            {"added_mappings": added, "removed": removed, "changed": changed},
            ensure_ascii=False,
        )
    )
    for name, info in report["corpora"].items():
        print(
            f"{name}: fields={info['fields']} changed={info['changed_by_new_mappings']} "
            f"old_fix_lost={len(info['old_fix_lost'])} unexplained={len(info['unexplained_changes'])} "
            f"residual={len(info['residual_new_wrong_words'])}"
        )
    print("OK" if report["ok"] else f"FAIL: {failures}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
