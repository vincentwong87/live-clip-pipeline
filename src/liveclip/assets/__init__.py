"""规则资产迭代闭环底座（ADR-046 / ADR-047 / ADR-049）。

- :mod:`liveclip.assets.ledger` —— 资产台账 JSONL append-only（审计层，不复制资产本体）
- :mod:`liveclip.assets.collector` —— 候选收集器（纯本地零 LLM，聚合 + 指纹去重）

资产的「唯一写入口」是 ``scripts/apply.py``（apply CLI，STD-010 执行载体无关）。
"""

from __future__ import annotations

__all__: list[str] = []
