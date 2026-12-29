#!/usr/bin/env python
"""把 **dense 权威源**回填到 2.0 的**场次内聚**落盘目录（prompt §31 / RES-034）。

**为什么需要这个脚本**（一次真实踩坑）：

- `subcopy.run()` 读 ``ws.segments`` = ``data/work/<unit_id>/segments/``
  （ADR-018 决策 9 方案 B，**2.0 已改成场次内聚**）；
- 但本场 **102 dense 的权威源**在 ``docs/research/evidence/028-s25-full-recut/``
  （取证副本），**不在** ``data/segments/<id>/``（那是 1.0 旧布局、21-style 旧数据）。
- ⇒ 不回填 ⇒ ``subcopy.run()`` 直接 **HardFailure**（缺 analysis_llm.json）。

**脚本职责（只做回填，不做业务逻辑）**：

1. ``analysis_llm.json`` / ``transcript.json`` —— 从 evidence 源**直接复制**；
2. ``plan.json`` —— **先 diff**：
   - 两边**只有** ``replay_id`` 不同（脱敏 vs 真实）⇒ **保留目标侧**（不覆盖）
     ⇒ **不静默覆盖**，把差异写进报告交人判断；
   - 有**其它**字段不同 ⇒ **报错停**（不猜哪边对）。

⚠️ **不读旧版文件**（``dense.json`` / ``analysis.json`` / ``analysis_seg*.json`` /
``copy.json``）—— 那是 21-style 旧数据，**不是** 102 dense。

用法::

    # 先看要做什么（不写文件）
    uv run python scripts/backfill_session_segments.py --dry-run

    # 真回填
    uv run python scripts/backfill_session_segments.py
"""

from __future__ import annotations

import argparse
import filecmp
import json
import shutil
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent

#: 默认权威源（102 dense）
DEFAULT_SOURCE = REPO / "docs/research/evidence/028-s25-full-recut"

#: 默认目标场次
DEFAULT_SESSION = "7716544547778398996"

#: 直接复制的两个文件（analysis_llm.json 是 102 dense 权威源）
COPY_FILES = ("analysis_llm.json", "transcript.json")

#: 需要 diff 判断的文件
PLAN_FILE = "plan.json"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _diff_keys(left: Any, right: Any, prefix: str = "") -> list[str]:
    """返回两个 JSON 结构里**取值不同**的键路径（列表按整体比）。

    :param left: 左值
    :param right: 右值
    :param prefix: 当前路径前缀（递归用）
    :return: 差异路径列表（如 ``ledger.replay_id``）
    """
    out: list[str] = []
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(set(left) | set(right)):
            path = f"{prefix}.{key}" if prefix else key
            if key not in left or key not in right:
                out.append(path)
                continue
            out.extend(_diff_keys(left[key], right[key], path))
        return out
    if left != right:
        out.append(prefix or "<root>")
    return out


def _plan_conflict(source_plan: Path, target_plan: Path) -> tuple[str, list[str]]:
    """比较两边 plan.json ⇒ 判定处置方式。

    :return: ``(处置方式, 差异键路径列表)``。处置方式 ∈
        ``"identical"`` / ``"replay_id_only"`` / ``"real_conflict"``
    """
    if not target_plan.exists():
        return "missing_target", []
    diffs = _diff_keys(_read_json(source_plan), _read_json(target_plan))
    if not diffs:
        return "identical", []
    if diffs == ["ledger.replay_id"]:
        return "replay_id_only", diffs
    return "real_conflict", diffs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="回填场次 segments 的 dense 权威源")
    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_SOURCE,
        help=f"权威源目录（默认 {DEFAULT_SOURCE}）",
    )
    parser.add_argument(
        "--session",
        default=DEFAULT_SESSION,
        help=f"场次 ID（默认 {DEFAULT_SESSION}）",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO / "data",
        help="数据根（默认 data）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只报告要做什么，不写文件",
    )
    args = parser.parse_args(argv)

    from liveclip.core.workspace import resolve_unit_id

    source = args.source
    target = args.root / "work" / resolve_unit_id(args.session) / "segments"

    if not source.exists():
        print(f"权威源不存在：{source}", file=sys.stderr)
        return 1

    print(f"权威源：{source}")
    print(f"目标　：{target}")
    print("")

    # ── 1. 直接复制的两个文件 ────────────────────────────────────────────
    for name in COPY_FILES:
        src = source / name
        if not src.exists():
            print(f"❌ 源目录缺 {name}：{src}", file=sys.stderr)
            return 1
        dst = target / name
        if dst.exists() and filecmp.cmp(src, dst, shallow=False):
            print(f"✅ {name}：已存在且一致（跳过）")
            continue
        if args.dry_run:
            print(f"↩️  {name}：将复制（{src.stat().st_size:,} B）")
            continue
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        print(f"✅ {name}：已复制（{dst.stat().st_size:,} B）")

    # ── 2. plan.json —— diff 后再决定 ────────────────────────────────────
    src_plan = source / PLAN_FILE
    dst_plan = target / PLAN_FILE
    if not src_plan.exists():
        print(f"⚠️  源目录无 {PLAN_FILE} —— 跳过（目标侧已有的不动）")
        return 0

    mode, diffs = _plan_conflict(src_plan, dst_plan)
    if mode == "identical":
        print(f"✅ {PLAN_FILE}：两边一致（跳过）")
    elif mode == "missing_target":
        if args.dry_run:
            print(f"↩️  {PLAN_FILE}：目标不存在，将复制")
        else:
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_plan, dst_plan)
            print(f"✅ {PLAN_FILE}：已复制")
    elif mode == "replay_id_only":
        # ⚠️ **不静默覆盖** —— 只差 replay_id（脱敏 vs 真实）⇒ 保留目标侧，
        # 把差异报出来交人判断。
        print(
            f"⚠️  {PLAN_FILE}：两边**只差 replay_id**（源脱敏 / 目标真实）⇒ **保留目标侧，不覆盖**"
        )
        for key in diffs:
            print(f"     差异：{key}")
    else:
        print(
            f"❌ {PLAN_FILE}：两边有**实质差异**（不只是 replay_id）⇒ **报错停，不静默覆盖**",
            file=sys.stderr,
        )
        for key in diffs:
            print(f"     差异：{key}", file=sys.stderr)
        return 1

    # ── 3. 回填后验证：dense 数 ─────────────────────────────────────────
    analysis = target / "analysis_llm.json"
    if analysis.exists():
        payload = _read_json(analysis)
        dense = sum(len(seg.get("dense_ranges") or []) for seg in payload.get("segments", []))
        print("")
        print(f"📊 回填后校验：{analysis} 解析出 **{dense} 个 dense_ranges**")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
