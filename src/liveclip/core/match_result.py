"""``match_result.json`` 的公共读取助手。

**为什么单独一个模块**：match 的「同款去重后置」（ADR-038 §4 决策 2）产出的
``dedup.dropped`` 是**下游三处**（trim15concat / package / cover）共同的剔除依据。
此前三处都只读 ``groups[].assignment``、**没人消费 ``dedup``** ⇒ 被去重丢弃的组
照样拿款号、出精剪、出封面（2026-12-15 真跑实测：group19 与 group17 同为
``101-25C10``，group19 已被去重 dropping，却仍生成了封面）⇒ 口径集中在
本模块，三处调用同一函数。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from liveclip.core.visual_description import MATCH_RESULT_REL

__all__ = ["MATCH_RESULT_REL", "dedup_dropped_group_ids", "load_match_result"]


def load_match_result(recut_dir: Path) -> dict[str, Any] | None:
    """读 ``<recut>/match/match_result.json``；缺失/损坏返回 ``None``。"""
    path = recut_dir / MATCH_RESULT_REL
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def dedup_dropped_group_ids(recut_dir: Path) -> set[int]:
    """``dedup.dropped`` 里的组号集合（**同款重复、已从候选剔除**）。

    - 文件缺失/结构异常/没有 dedup 块 ⇒ 空集合（不阻断，兼容旧产物）。
    - 只读 ``dropped[].group_id``；``kept`` 不需要单独读 —— 下游过滤的是
      「被剔除的」，保留组照旧按原逻辑处理。
    """
    payload = load_match_result(recut_dir)
    if payload is None:
        return set()
    dedup = payload.get("dedup")
    if not isinstance(dedup, dict):
        return set()
    dropped = dedup.get("dropped")
    if not isinstance(dropped, list):
        return set()
    out: set[int] = set()
    for row in dropped:
        if not isinstance(row, dict):
            continue
        try:
            out.add(int(row["group_id"]))
        except (KeyError, TypeError, ValueError):
            continue
    return out
