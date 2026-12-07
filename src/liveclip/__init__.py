"""liveclip — 直播切片流水线（spec 001）核心工具库。

本包只包含「纯计算 + 本地文件 IO」的确定性逻辑，不含任何模型调用。
模型相关环节（成片文案生成等，spec §5 Q8）在 V1b 实现，且仅在本地运行，
不进入 CI —— CI 跑在 GitHub Actions，零模型额度消耗。
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]
