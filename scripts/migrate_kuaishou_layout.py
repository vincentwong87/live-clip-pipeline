#!/usr/bin/env python3
"""快手 unit_id 两段 + 目录两层迁移（ADR-058 决策 2 / ADR-060 决策 1）。

把初版「单段 unit_id `ks_<videoId>` + 单层目录」迁到定案布局::

    data/raw/ks_<video>/...        → data/raw/ks_<itemId>/<video>/...
    data/work/ks_<video>/...       → data/work/ks_<itemId>/<video>/...
    data/output/ks_<video>/...     → data/output/ks_<itemId>/<video>/...

同时：

- 文件/台账 key 从 `ks_<video>` 改为 `ks_<itemId>_<video>`（raw mp4 文件名、
  output 成片/封面/元数据、台账 `edited.json` 的 key 与路径）；
- 文本产物（json / txt 等）里的旧路径与旧 unit_id 一并改写（含 ffmpeg concat 绝对路径）；
- 成片同名元数据补 `product_id = itemId`（返工项：出片 json 的 product_id）；
- 只有 `meta.json` 的 `item_id` 等来源可作为 itemId 依据 —— 读不到就不迁并报缺失，
  绝不猜。

**幂等**：已迁过的单位（新路径存在、无旧目录）不再处理；重跑不重复、不覆盖已有目标。

用法::

    python3 scripts/migrate_kuaishou_layout.py              # dry-run（只打印计划）
    python3 scripts/migrate_kuaishou_layout.py --apply      # 真跑（写 journal + 备份）
    python3 scripts/migrate_kuaishou_layout.py --rollback   # 按 journal 逆序回滚

只做 `mkdir` / `rename` / 文本改写 / 元数据补字段，**不删除任何文件**。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = REPO / "data"
JOURNAL_DIR = "reports/kuaishou-layout-migration"

#: 允许做文本改写（旧 id / 旧路径替换）的扩展名
_TEXT_SUFFIXES = (".json", ".jsonl", ".txt", ".md", ".srt", ".ass")


def _rel(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _is_digits(text: str) -> bool:
    return bool(text) and text.isdigit()


def _collect_units(root: Path) -> dict[str, str]:
    """``{video_id: item_id}`` —— 从 raw 元数据（旧/新布局）及 work 反查产物收集。"""
    mapping: dict[str, str] = {}
    raw = root / "raw"
    if raw.is_dir():
        for child in sorted(raw.iterdir()):
            if not child.is_dir() or not child.name.startswith("ks_"):
                continue
            meta_path = child / "meta.json"
            if meta_path.is_file():
                # 旧布局：raw/ks_<video>/meta.json
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                video = str(meta.get("video_id") or meta.get("source_id") or "").strip()
                if not video:
                    video = child.name[len("ks_") :]
                item = str(meta.get("item_id", "") or "").strip()
                if _is_digits(video) and _is_digits(item):
                    mapping[video] = item
                continue
            # 新布局：raw/ks_<item>/<video>/meta.json
            for sub in sorted(p for p in child.iterdir() if p.is_dir()):
                smeta = sub / "meta.json"
                if not smeta.is_file():
                    continue
                try:
                    meta = json.loads(smeta.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                video = str(meta.get("video_id") or sub.name).strip()
                item = str(meta.get("item_id") or child.name[len("ks_") :]).strip()
                if _is_digits(video) and _is_digits(item):
                    mapping.setdefault(video, item)
    # work 里 product_resolve.json 作为补充（raw 已迁走时也能找到映射）
    work = root / "work"
    if work.is_dir():
        for child in sorted(work.iterdir()):
            if not child.is_dir() or not child.name.startswith("ks_"):
                continue
            candidates: list[Path]
            if (child / "recut").is_dir():
                candidates = [child]
            else:
                candidates = [p for p in sorted(child.iterdir()) if p.is_dir()]
            for base in candidates:
                rp = base / "recut" / "product" / "product_resolve.json"
                if not rp.is_file():
                    continue
                try:
                    payload = json.loads(rp.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                video = str(payload.get("unit_id", "")).split("_")[-1]
                product_id = str(payload.get("product_id", "") or "").strip()
                if _is_digits(video) and _is_digits(product_id):
                    mapping.setdefault(video, product_id)
    return mapping


def _text_files(base: Path) -> list[Path]:
    return sorted(p for p in base.rglob("*") if p.is_file() and p.suffix.lower() in _TEXT_SUFFIXES)


def _pairs_for(root: Path, video: str, item: str) -> list[tuple[str, str]]:
    """旧字符串 → 新字符串（路径 + unit_id token）。长的先换，避免子串误替换。"""
    old_unit = f"ks_{video}"
    new_unit = f"ks_{item}_{video}"
    old_dir_tail = f"ks_{video}"
    new_dir_tail = f"ks_{item}/{video}"
    pairs: list[tuple[str, str]] = []
    for layer in ("raw", "work", "output"):
        pairs.append((f"{layer}/{old_dir_tail}/", f"{layer}/{new_dir_tail}/"))
    pairs.append((f"{old_unit}@", f"{new_unit}@"))
    pairs.append((old_unit, new_unit))
    return pairs


def _is_legacy_unit_dir(child: Path, layer: str) -> bool:
    """该 ``ks_<digits>`` 目录是「旧单层单位目录」还是「新布局第一层 ks_<itemId>」。

    - raw：旧单位目录直接含 ``meta.json``；新第一层只含 ``<video>/meta.json``；
    - work：旧单位目录直接含 ``segments`` / ``recut`` 等；新第一层只含 ``<video>/...``；
    - output：旧单位目录含 ``_raw`` 或成片文件；新第一层只含 ``<video>/...``。
    """
    if layer == "raw":
        return (child / "meta.json").is_file()
    if layer == "work":
        return any(
            (child / name).is_dir() for name in ("segments", "recut", "audio", "clips", "unmatched")
        )
    return (child / "_raw").is_dir() or any(p.is_file() for p in child.iterdir())


def plan_units(root: Path) -> list[dict[str, object]]:
    """扫描旧布局 → 每单位一个计划块（含待执行动作）。"""
    mapping = _collect_units(root)
    plans: list[dict[str, object]] = []
    for layer in ("raw", "work", "output"):
        base = root / layer
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir() or not child.name.startswith("ks_"):
                continue
            suffix = child.name[len("ks_") :]
            if not _is_digits(suffix):
                continue  # 非单位目录（如其它）
            if not _is_legacy_unit_dir(child, layer):
                continue  # 新布局第一层 ks_<itemId>
            video = suffix
            item = mapping.get(video, "")
            old_rel = _rel(root, child)
            if not item:
                plans.append(
                    {
                        "video": video,
                        "item": "",
                        "layer": layer,
                        "status": "missing_item_id",
                        "old": old_rel,
                        "new": None,
                    }
                )
                continue
            new_unit = f"ks_{item}_{video}"
            new_path = base / f"ks_{item}" / video
            new_rel = _rel(root, new_path)
            if new_path.exists():
                plans.append(
                    {
                        "video": video,
                        "item": item,
                        "layer": layer,
                        "status": "conflict_target_exists",
                        "old": old_rel,
                        "new": new_rel,
                        "unit": new_unit,
                    }
                )
                continue
            plans.append(
                {
                    "video": video,
                    "item": item,
                    "layer": layer,
                    "status": "todo",
                    "old": old_rel,
                    "new": new_rel,
                    "unit": new_unit,
                }
            )
    return plans


def _rewrite_text_files(
    root: Path,
    base: Path,
    pairs: list[tuple[str, str]],
    backups_dir: Path,
    ops: list[dict[str, object]],
    backup_seq: list[int],
) -> list[str]:
    changed: list[str] = []
    for path in _text_files(base):
        try:
            old_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        new_text = old_text
        used: list[tuple[str, str]] = []
        for old, new in pairs:
            if old in new_text:
                new_text = new_text.replace(old, new)
                used.append((old, new))
        if new_text == old_text:
            continue
        backup_seq[0] += 1
        backup_name = f"{backup_seq[0]:03d}_{path.name}.bak"
        backups_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, backups_dir / backup_name)
        path.write_text(new_text, encoding="utf-8")
        ops.append(
            {
                "op": "rewrite_text",
                "path": _rel(root, path),
                "backup": str((backups_dir / backup_name).relative_to(root)),
                "pairs": used,
            }
        )
        changed.append(_rel(root, path))
    return changed


def _apply(root: Path, plans: list[dict[str, object]], journal_path: Path) -> dict[str, int]:
    backups_dir = journal_path.parent / "backup"
    backups_dir.mkdir(parents=True, exist_ok=True)
    ops: list[dict[str, object]] = []
    backup_seq = [0]
    counts = {"moved": 0, "renamed": 0, "rewritten": 0, "meta_patched": 0, "skipped": 0}

    for plan in plans:
        status = str(plan["status"])
        if status != "todo":
            counts["skipped"] += 1
            print(f"  跳过 {plan['layer']}: {plan['old']}（{status}）")
            continue
        video = str(plan["video"])
        item = str(plan["item"])
        layer = str(plan["layer"])
        old_dir = root / str(plan["old"])
        new_dir = root / str(plan["new"])
        old_unit = f"ks_{video}"
        new_unit = f"ks_{item}_{video}"

        new_dir.parent.mkdir(parents=True, exist_ok=True)
        old_dir.rename(new_dir)
        ops.append(
            {
                "op": "move",
                "src": _rel(root, old_dir),
                "dst": _rel(root, new_dir),
            }
        )
        counts["moved"] += 1

        # 1) 文件改名：raw 的 <旧unit>.mp4*、output 的 <旧unit>@*
        renames: list[tuple[Path, Path]] = []
        if layer == "raw":
            for suffix in (".mp4", ".mp4.parts", ".mp4.parts.json", ".mp4.timeline.json"):
                src = new_dir / f"{old_unit}{suffix}"
                dst = new_dir / f"{new_unit}{suffix}"
                if src.exists() and not dst.exists():
                    renames.append((src, dst))
        elif layer == "output":
            for child in sorted(new_dir.iterdir()):
                if child.is_file() and child.name.startswith(f"{old_unit}@"):
                    dst = child.with_name(new_unit + child.name[len(old_unit) :])
                    if not dst.exists():
                        renames.append((child, dst))
        for src, dst in renames:
            src.rename(dst)
            ops.append(
                {
                    "op": "rename",
                    "src": _rel(root, src),
                    "dst": _rel(root, dst),
                }
            )
            counts["renamed"] += 1

        # 2) 文本产物里旧路径 / 旧 unit_id 改写
        pairs = _pairs_for(root, video, item)
        changed = _rewrite_text_files(root, new_dir, pairs, backups_dir, ops, backup_seq)
        counts["rewritten"] += len(changed)

        # 3) 成片同名元数据补 product_id = itemId（返工项，仅 output 元数据 json）
        if layer == "output":
            for meta_path in sorted(new_dir.glob(f"{new_unit}@*.json")):
                try:
                    payload = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                changed_meta = False
                if not str(payload.get("product_id", "") or ""):
                    payload["product_id"] = item
                    changed_meta = True
                if str(payload.get("platform", "") or "") != "kuaishou":
                    payload["platform"] = "kuaishou"
                    changed_meta = True
                if str(payload.get("source_id", "") or "") != video:
                    payload["source_id"] = video
                    changed_meta = True
                if changed_meta:
                    backup_seq[0] += 1
                    backup_name = f"{backup_seq[0]:03d}_{meta_path.name}.bak"
                    shutil.copyfile(meta_path, backups_dir / backup_name)
                    meta_path.write_text(
                        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    ops.append(
                        {
                            "op": "rewrite_text",
                            "path": _rel(root, meta_path),
                            "backup": str((backups_dir / backup_name).relative_to(root)),
                            "pairs": [],
                        }
                    )
                    counts["meta_patched"] += 1

    # 4) 台账（ledger/*.json）：key / 路径里的旧 unit_id 改写（带备份）
    ledger_dir = root / "ledger"
    if ledger_dir.is_dir():
        pairs = []
        for plan in plans:
            if plan.get("status") != "todo":
                continue
            pairs.extend(_pairs_for(root, str(plan["video"]), str(plan["item"])))
        if pairs:
            changed = _rewrite_text_files(root, ledger_dir, pairs, backups_dir, ops, backup_seq)
            counts["rewritten"] += len(changed)

    journal = {
        "root": str(root.resolve()),
        "counts": counts,
        "actions": ops,
    }
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    journal_path.write_text(
        json.dumps(journal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return counts


def _rollback(root: Path, journal_path: Path) -> int:
    if not journal_path.is_file():
        print(f"没有 journal：{journal_path}", file=sys.stderr)
        return 1
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    actions = list(journal.get("actions", []))
    restored = 0
    for op in reversed(actions):
        kind = op.get("op")
        if kind == "rewrite_text":
            path = root / str(op["path"])
            backup = op.get("backup")
            if backup and (root / str(backup)).is_file():
                shutil.copyfile(root / str(backup), path)
                restored += 1
            elif op.get("pairs"):
                text = path.read_text(encoding="utf-8")
                for old, new in reversed(list(op["pairs"])):
                    text = text.replace(new, old)
                path.write_text(text, encoding="utf-8")
                restored += 1
        elif kind in ("rename", "move"):
            src = root / str(op["src"])
            dst = root / str(op["dst"])
            if dst.exists() and not src.exists():
                src.parent.mkdir(parents=True, exist_ok=True)
                dst.rename(src)
                restored += 1
        # 回滚后清理空的 ks_<itemId> 中间层
    for layer in ("raw", "work", "output"):
        base = root / layer
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if child.is_dir() and child.name.startswith("ks_"):
                with contextlib.suppress(OSError):
                    child.rmdir()
    print(f"回滚完成：{restored} 个动作已逆序还原（journal: {journal_path}）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="快手 unit_id 两段 + 目录两层迁移")
    parser.add_argument("--root", default=DEFAULT_ROOT, type=Path, help="data 根目录")
    parser.add_argument("--apply", action="store_true", help="真跑（默认 dry-run）")
    parser.add_argument("--rollback", action="store_true", help="按 journal 逆序回滚")
    parser.add_argument(
        "--journal",
        default=None,
        type=Path,
        help=f"journal 路径（默认 <root>/{JOURNAL_DIR}/journal.json）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root: Path = args.root
    journal_path = args.journal or (root / JOURNAL_DIR / "journal.json")
    if args.rollback:
        return _rollback(root, journal_path)

    plans = plan_units(root)
    if not plans:
        print("没有发现需要迁移的快手旧目录（幂等：已是新布局）")
        return 0
    print(f"快手旧布局迁移计划（{len(plans)} 项）：")
    for plan in plans:
        new = plan.get("new") or "（无 itemId，跳过）"
        print(f"  [{plan['layer']}] {plan['old']}  →  {new}  （{plan['status']}）")
    if not args.apply:
        print("dry-run：未改动任何文件（加 --apply 执行）")
        return 0
    counts = _apply(root, plans, journal_path)
    print(f"迁移完成：{counts}｜journal: {journal_path}")
    conflicts = [p for p in plans if p["status"] != "todo"]
    return 1 if conflicts else 0


if __name__ == "__main__":
    raise SystemExit(main())
