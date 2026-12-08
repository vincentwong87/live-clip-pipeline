"""落盘路径派生。

STD-004 §1 的三条硬规定：

1. **只到目录层，不到文件名** —— 文件名规则（``<replay_id>.mp4`` / ``f_%04d.jpg`` /
   ``<起>-<止>``）属各步骤的业务语义，由步骤自己拼。
2. **不派生当前用不到的目录** —— 需要时再加一行属性。
3. **无行为、无校验、不建目录** —— 目录创建由写入方 ``mkdir(parents=True, exist_ok=True)``
   负责。若 ``Workspace`` 顺手建目录，会让只读步骤产生副作用。

ADR-003 决策 3 挂载点 1：路径由 ``Workspace`` 对象派生，将来加租户前缀只改一处。

属性名与 plan §5.1 的目录树一一对应。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

__all__ = ["Workspace"]


@dataclass(frozen=True, slots=True)
class Workspace:
    """一次运行的落盘根。

    :param root: 数据根目录，如 ``data/``
    :param tenant_id: 租户标识。V1 只有一个使用者，恒为 ``default``；
        字段存在的意义是**将来加租户前缀时不必逐处改路径**（ADR-003 决策 3）。
    """

    root: Path
    tenant_id: str = "default"

    # ── plan §5.1 目录树，逐项对应 ──────────────────────────────────────────
    @property
    def raw(self) -> Path:
        """原始回放目录。"""
        return self.root / "raw"

    @property
    def frames(self) -> Path:
        """抽帧目录。"""
        return self.root / "frames"

    @property
    def segments(self) -> Path:
        """切分计划目录（每场回放一个子目录）。"""
        return self.root / "segments"

    @property
    def clips(self) -> Path:
        """切片落盘目录。"""
        return self.root / "clips"

    @property
    def unmatched(self) -> Path:
        """缺口目录 —— 空档期与匹配不上的片段。"""
        return self.root / "unmatched"

    @property
    def deferred(self) -> Path:
        """低分款目录（Step 2 闸门用，Step 1 不写）。"""
        return self.root / "deferred"

    @property
    def ledger(self) -> Path:
        """账本目录（append-only）。"""
        return self.root / "ledger"

    @property
    def reports(self) -> Path:
        """运行报告目录。"""
        return self.root / "reports"

    @property
    def cache(self) -> Path:
        """本地缓存目录（款图缓存等）。"""
        return self.root / "cache"

    # ── 常用子路径的便捷派生（仍只到目录层，不含文件名） ────────────────────
    @property
    def feishu_img(self) -> Path:
        """款图本地缓存目录（ADR-007 决策 4）。"""
        return self.cache / "feishu_img"

    @property
    def frames_cache(self) -> Path:
        """抽帧缓存目录。"""
        return self.cache / "frames"
