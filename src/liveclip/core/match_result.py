"""``match_result.json`` 的公共读取助手。

**为什么单独一个模块**：match 的「同款去重后置」（ADR-038 §4 决策 2）产出的
``dedup.dropped`` 是**下游三处**（trim15concat / package / cover）共同的剔除依据。
此前三处都只读 ``groups[].assignment``、**没人消费 ``dedup``** ⇒ 被去重丢弃的组
照样拿款号、出精剪、出封面（2026-12-15 真跑实测：group19 与 group17 同为
``101-25C10``，group19 已被去重 dropping，却仍生成了封面）⇒ 口径集中在
本模块，三处调用同一函数。

**``dedup`` 两块结构不同、方向互补**（T69，2026-12-27）：

- ``dedup.kept`` 是 ``list[int]``（**直接存组号**）—— **正向保留依据**（最终出片
  候选集）；trim15 的保留组 = 聚类组 ∩ kept（:func:`kept_group_ids`）。
- ``dedup.dropped`` 是 ``list[dict]``（``{group_id, sku, reason, kept_group_id}``）
  —— **反向剔除依据**（同款去重/超上限被剔除的组）；match 未跑时 trim15 的容错
  兜底仍读它（:func:`dedup_dropped_group_ids`）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from liveclip.core.visual_description import MATCH_RESULT_REL

__all__ = [
    "MATCH_RESULT_REL",
    "dedup_dropped_group_ids",
    "kept_group_ids",
    "load_match_result",
]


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
    - 只读 ``dropped[].group_id``（**反向剔除依据**）；正向保留依据是
      ``dedup.kept``，由 :func:`kept_group_ids` 读取（T69）。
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


def kept_group_ids(recut_dir: Path) -> set[int] | None:
    """``dedup.kept`` 里的组号集合（**正向保留依据**，最终出片候选）。

    三态语义（T69，trim15 据此区分「无依据 / 无候选 / 候选集合」）：

    - 返回 ``None``：match 没跑 / 产物缺失 / 无 ``dedup`` 块 / 无 ``kept`` 字段
      ⇒ 下游保持旧行为（无 kept 依据，容错走 dropped 反向过滤）。
    - 返回空集：``dedup.kept`` 存在但为空列表 ⇒ 无候选，下游应「不剪」（不猜）。
    - 非空集合：候选组号集合。

    ``kept`` 是 ``list[int]``（直接存组号，如 ``[7, 4, ...]``），与 ``dropped``
    的 ``list[dict]`` 结构不同；非法元素（字符串/None 等）跳过不抛。
    """
    payload = load_match_result(recut_dir)
    if payload is None:
        return None
    dedup = payload.get("dedup")
    if not isinstance(dedup, dict):
        return None
    kept = dedup.get("kept")
    if not isinstance(kept, list):
        return None
    out: set[int] = set()
    for v in kept:
        # kept 是 list[int]（直接存组号）；非 int（字符串/None/bool 等）跳过
        if isinstance(v, bool) or not isinstance(v, int):
            continue
        out.add(v)
    return out
