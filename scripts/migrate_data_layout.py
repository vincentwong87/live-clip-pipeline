#!/usr/bin/env python3
"""3.0 数据目录生命周期分层迁移（ADR-060）—— 幂等、可回滚、不删数据。

把旧布局（`data/sessions/<sid>/...` + `data/recut/<sid>/`）迁到分层布局：

    data/raw/tt_<sid>/                 ← sessions/<sid>/raw/
    data/work/tt_<sid>/segments/       ← sessions/<sid>/segments/
    data/work/tt_<sid>/audio/          ← sessions/<sid>/audio/
    data/work/tt_<sid>/unmatched/      ← sessions/<sid>/unmatched/
    data/work/tt_<sid>/clips/          ← sessions/<sid>/clips/{_pending,_rejected,...}
    data/work/tt_<sid>/recut/          ← recut/<sid>/
    data/output/tt_<sid>/              ← sessions/<sid>/clips/_packaged/

边缘项归位：`data/spike/` → `data/work/_spike/`；`data/live_list.json` → `data/ledger/live_list.json`。

raw 目录里的文件名随 unit_id 走（`<sid>.mp4` → `tt_<sid>.mp4`，含 `.parts/`、
`.parts.json`、`.timeline.json`），并重写 `.parts/concat.txt` 里的绝对路径。

用法::

    python3 scripts/migrate_data_layout.py            # dry-run（只打印计划）
    python3 scripts/migrate_data_layout.py --apply    # 真跑（先 mv 后校验 sha256）
    python3 scripts/migrate_data_layout.py --rollback # 按 journal 逆序回滚

只做 `mkdir` / `rename` / `rmdir(空目录)`，**不删除任何文件**。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = REPO / "data"
JOURNAL_DIR = "reports/data-layout-migration"


def _unit_id(sid: str) -> str:
    return sid if sid.startswith(("tt_", "ks_")) else f"tt_{sid}"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(root: Path, p: Path) -> str:
    return p.resolve().relative_to(root.resolve()).as_posix()


def plan_moves(root: Path) -> list[dict[str, str]]:
    """扫描旧布局 → 返回待执行动作列表（`{"kind","src","dst"}`，rel 路径）。

    `kind`: `move`（目录/文件移动） | `rename`（raw 文件名换前缀）。
    """
    actions: list[dict[str, str]] = []

    def add_move(src: Path, dst: Path) -> None:
        if src.exists() and not dst.exists():
            actions.append({"kind": "move", "src": _rel(root, src), "dst": _rel(root, dst)})
        elif src.exists() and dst.exists():
            raise SystemExit(f"冲突：源和目标同时存在 {src} → {dst}")

    sessions = root / "sessions"
    if sessions.is_dir():
        for sdir in sorted(p for p in sessions.iterdir() if p.is_dir()):
            sid = sdir.name
            unit = _unit_id(sid)
            raw_dst = root / "raw" / unit
            raw_src = sdir / "raw"
            raw_will_move = raw_src.exists() and not raw_dst.exists()
            if raw_src.exists() and raw_dst.exists():
                raise SystemExit(f"冲突：源和目标同时存在 {raw_src} → {raw_dst}")
            add_move(raw_src, raw_dst)
            # raw 内文件名换前缀（move 后路径按目标目录算）
            if raw_will_move:
                check_base, emit_base = raw_src, raw_dst
            elif raw_dst.exists():
                check_base, emit_base = raw_dst, raw_dst
            else:
                check_base, emit_base = raw_src, raw_src
            for suffix in (".mp4", ".mp4.parts", ".mp4.parts.json", ".mp4.timeline.json"):
                old_name = f"{sid}{suffix}"
                new_name = f"{unit}{suffix}"
                check_src = check_base / old_name
                emitted_src = emit_base / old_name
                emitted_dst = emit_base / new_name
                if check_src.exists() and not emitted_dst.exists():
                    actions.append(
                        {
                            "kind": "rename",
                            "src": _rel(root, emitted_src),
                            "dst": _rel(root, emitted_dst),
                        }
                    )
                elif check_src.exists() and emitted_dst.exists():
                    raise SystemExit(f"冲突：源和目标同时存在 {check_src} → {emitted_dst}")
            for sub in ("segments", "audio", "unmatched"):
                add_move(sdir / sub, root / "work" / unit / sub)
            clips = sdir / "clips"
            if clips.is_dir():
                for child in sorted(clips.iterdir()):
                    if child.name == "_packaged":
                        add_move(child, root / "output" / unit)
                    else:
                        add_move(child, root / "work" / unit / "clips" / child.name)

    recut = root / "recut"
    if recut.is_dir():
        for rdir in sorted(p for p in recut.iterdir() if p.is_dir()):
            sid = rdir.name
            unit = _unit_id(sid)
            add_move(rdir, root / "work" / unit / "recut")

    # 边缘项归位
    add_move(root / "spike", root / "work" / "_spike")
    add_move(root / "live_list.json", root / "ledger" / "live_list.json")
    return actions


def _rewrite_concat_paths(parts_dir: Path, old_abs_prefix: str, new_abs_prefix: str) -> int:
    """重写 `.mp4.parts/concat.txt` 里的绝对路径前缀。返回改写文件数。"""
    concat = parts_dir / "concat.txt"
    if not concat.is_file():
        return 0
    text = concat.read_text(encoding="utf-8")
    text = text.replace(old_abs_prefix, new_abs_prefix)
    concat.write_text(text, encoding="utf-8")
    return 1


def apply_actions(root: Path, actions: list[dict[str, str]], journal_path: Path) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    journal = json.loads(journal_path.read_text(encoding="utf-8")) if journal_path.is_file() else []
    for act in actions:
        src = root / act["src"]
        dst = root / act["dst"]
        if act["kind"] == "move":
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        elif act["kind"] == "rename":
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            if act["dst"].endswith(".mp4.parts"):
                # .parts 换前缀 → concat.txt 里绝对路径同步（旧绝对路径 → 新绝对路径）
                parts = act["dst"].split("/")
                unit = parts[1]
                sid = unit[3:] if unit.startswith("tt_") else unit
                old_abs = str(root.resolve() / "sessions" / sid / "raw" / f"{sid}.mp4.parts")
                _rewrite_concat_paths(dst, old_abs, str(dst.resolve()))
        else:
            raise SystemExit(f"未知动作 {act}")
        journal.append({**act, "done": True})
        print(f"{act['kind']}: {act['src']} → {act['dst']}")
    journal_path.write_text(
        json.dumps(journal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def rollback(root: Path, journal_path: Path) -> int:
    if not journal_path.is_file():
        print(f"无 journal：{journal_path}", file=sys.stderr)
        return 1
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    undone = 0
    for act in reversed(journal):
        if not act.get("done"):
            continue
        src = root / act["src"]
        dst = root / act["dst"]
        if not dst.exists():
            print(f"⚠️ 回滚跳过（目标不存在）：{dst}")
            continue
        if src.exists():
            print(f"⚠️ 回滚跳过（源已存在）：{src}")
            continue
        src.parent.mkdir(parents=True, exist_ok=True)
        if act["kind"] == "rename" and act["dst"].endswith(".mp4.parts"):
            parts = act["dst"].split("/")
            unit = parts[1]
            sid = unit[3:] if unit.startswith("tt_") else unit
            old_abs = str(root.resolve() / "sessions" / sid / "raw" / f"{sid}.mp4.parts")
            _rewrite_concat_paths(dst, str(dst.resolve()), old_abs)
        shutil.move(str(dst), str(src))
        act["done"] = False
        undone += 1
        print(f"回滚: {act['dst']} → {act['src']}")
    journal_path.write_text(
        json.dumps(journal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return 0 if undone >= 0 else 1


def _prune_empty_dirs(root: Path) -> list[str]:
    pruned: list[str] = []
    for top in ("sessions", "recut"):
        base = root / top
        if not base.is_dir():
            continue
        for d in sorted(base.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if d.is_dir():
                try:
                    d.rmdir()
                    pruned.append(_rel(root, d))
                except OSError:
                    pass
        try:
            base.rmdir()
            pruned.append(top)
        except OSError:
            pass
    return pruned


def _write_tree(root: Path, out: Path) -> None:
    lines: list[str] = []
    for dp, dns, fns in sorted(__import__("os").walk(root)):
        rel = _rel(root, Path(dp))
        skip = {"benchmark", "cache"} if rel.split("/")[0] in ("benchmark", "cache") else set()
        dns[:] = sorted(d for d in dns if d not in skip)
        lines.append(f"D {rel}")
        for f in sorted(fns):
            lines.append(f"F {rel}/{f}" if rel != "." else f"F {f}")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="3.0 数据目录生命周期分层迁移（ADR-060）")
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    ap.add_argument("--apply", action="store_true", help="真跑（默认只打印计划）")
    ap.add_argument("--rollback", action="store_true", help="按 journal 逆序回滚")
    args = ap.parse_args(argv)
    root: Path = args.root
    jdir = root / JOURNAL_DIR
    journal_path = jdir / "journal.json"

    if args.rollback:
        return rollback(root, journal_path)

    actions = plan_moves(root)
    if not args.apply:
        print(f"[dry-run] 待执行 {len(actions)} 项动作（--apply 才真跑）")
        for a in actions:
            print(f"  {a['kind']}: {a['src']} → {a['dst']}")
        return 0

    # ── 迁移前 sha256（raw mp4）──
    jdir.mkdir(parents=True, exist_ok=True)
    before: dict[str, str] = {}
    sessions = root / "sessions"
    if sessions.is_dir():
        for mp4 in sorted(sessions.glob("*/raw/*.mp4")):
            before[_rel(root, mp4)] = _sha256(mp4)
    (jdir / "sha256_before.json").write_text(
        json.dumps(before, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    _write_tree(root, jdir / "before_tree.txt")

    apply_actions(root, actions, journal_path)
    pruned = _prune_empty_dirs(root)

    # ── 迁移后校验 sha256（按 rename 映射后的新路径）──
    after: dict[str, str] = {}
    new_paths: dict[str, str] = {}
    for old_rel in before:
        cur = old_rel
        for a in actions:
            if a["kind"] == "move" and cur.startswith(a["src"] + "/"):
                cur = a["dst"] + cur[len(a["src"]) :]
            elif a["kind"] == "rename" and cur == a["src"]:
                cur = a["dst"]
        new_paths[old_rel] = cur
        p = root / cur
        if p.exists():
            after[cur] = _sha256(p)
    check = {old: (digest, after.get(new_paths[old])) for old, digest in before.items()}
    ok = all(v[0] == v[1] for v in check.values())
    (jdir / "sha256_after.json").write_text(
        json.dumps(after, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (jdir / "sha256_check.json").write_text(
        json.dumps(
            {
                old: {"before": v[0], "after": v[1], "match": v[0] == v[1]}
                for old, v in check.items()
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    _write_tree(root, jdir / "after_tree.txt")
    print(f"完成：{len(actions)} 项动作，清空旧目录 {len(pruned)} 个")
    print(f"raw sha256 核对：{len(check)} 个文件 {'全部一致' if ok else '有不一致'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
