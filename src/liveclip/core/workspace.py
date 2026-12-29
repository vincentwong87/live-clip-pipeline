"""落盘路径派生。

STD-004 §1 的三条硬规定：

1. **只到目录层，不到文件名** —— 文件名规则（``<replay_id>.mp4`` / ``f_%04d.jpg`` /
   ``<起>-<止>``）属各步骤的业务语义，由步骤自己拼。
2. **不派生当前用不到的目录** —— 需要时再加一行属性。
3. **无行为、无校验、不建目录** —— 目录创建由写入方 ``mkdir(parents=True, exist_ok=True)``
   负责。若 ``Workspace`` 顺手建目录，会让只读步骤产生副作用。

ADR-003 决策 3 挂载点 1：路径由 ``Workspace`` 对象派生，将来加租户前缀只改一处。

**2.0 场次隔离**（ADR-018 决策 9 方案 B / plan §6.1）：``Workspace`` 显式携带
``session_id``，场次内的中间态与交付态**全部内聚到** ``data/sessions/<id>/``。
好处：多场并行互不覆盖、归档/删除 = 挪一个目录（原子）、身份显式（不再靠
「目录里唯一的候选」推断 replay_id）。

**账本不内聚**（plan §6.1 修正了 spec §2.2.1 的原文）：``data/ledger/`` 保持全局 ——
查重（N-9）/ 上传幂等 / 删除回填（D-3）三个下游全是**跨场**的，按场次内聚会查不全。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

__all__ = ["Workspace"]


@dataclass(frozen=True, slots=True)
class Workspace:
    """一次运行的落盘根。

    :param root: 数据根目录，如 ``data/``
    :param session_id: 场次 ID（如 ``20261207``）。**必填** —— 场次内的落点全部
        内聚在 ``data/sessions/<session_id>/`` 下，不显式给出就没法定位路径。
    :param tenant_id: 租户标识。V1 只有一个使用者，恒为 ``default``；
        字段存在的意义是**将来加租户前缀时不必逐处改路径**（ADR-003 决策 3）。
    """

    root: Path
    session_id: str
    tenant_id: str = "default"

    # ── 场次内聚部分（ADR-018 决策 9 方案 B）────────────────────────────
    @property
    def session_dir(self) -> Path:
        """本场次的根目录 —— 归档/删除就是挪这一个目录（原子）。"""
        return self.root / "sessions" / self.session_id

    @property
    def raw(self) -> Path:
        """原始回放目录。"""
        return self.session_dir / "raw"

    @property
    def segments(self) -> Path:
        """切分计划目录（本场的 plan / analysis / dense / preselect）。"""
        return self.session_dir / "segments"

    @property
    def recut(self) -> Path:
        """**选片产物**目录（组素材 + 打分 + 匹配结果）。

        选片（打分选组）产出的东西**不内聚到 ``sessions/<id>/``** ——
        它是「重切候选池」，跨场次可复用（同一批组素材可以被不同场次引用）。
        目录布局：``data/recut/<session_id>/``。

        - ``group<NN>_素材.mp4`` —— 精剪后的组素材（match 的视频输入）
        - ``scoring/quality_score.json`` —— 打分产物（match 的选组输入）
        - ``match/match_result.json`` —— 款号 + 封面帧匹配结果
        """
        return self.root / "recut" / self.session_id

    @property
    def clips(self) -> Path:
        """切片落盘目录。"""
        return self.session_dir / "clips"

    @property
    def unmatched(self) -> Path:
        """缺口目录 —— 空档期与匹配不上的片段。"""
        return self.session_dir / "unmatched"

    @property
    def audio(self) -> Path:
        """中间音频目录（A-2a 抽出的 16k 单声道 wav）。"""
        return self.session_dir / "audio"

    # ── 全局部分（不内聚 —— 跨场共享）────────────────────────────────────
    @property
    def ledger(self) -> Path:
        """账本目录（append-only）。**全局**，不按场次拆。"""
        return self.root / "ledger"

    @property
    def reports(self) -> Path:
        """运行报告目录。"""
        return self.root / "reports"

    @property
    def cache(self) -> Path:
        """本地缓存目录（款图缓存等）。"""
        return self.root / "cache"

    @property
    def assets(self) -> Path:
        """资产目录（全局）—— 资产台账 + 候选清单（ADR-049 资产清单与分层，2.1 新增）。

        现状由 ``assets/ledger.py::ledger_path(root)`` 与
        ``assets/collector.py::candidates_path(root, session)`` 直接 ``root / "assets"``
        硬编码；此处补权威入口，将来加租户前缀只改 Workspace 一处（ADR-003 决策 3）。
        """
        return self.root / "assets"

    @property
    def archive(self) -> Path:
        """归档目录（全局）—— ``archive_session.py`` 归档中间态的目标（ADR-020）。"""
        return self.root / "archive"

    # ── 常用子路径的便捷派生（仍只到目录层，不含文件名） ────────────────────
    @property
    def feishu_img(self) -> Path:
        """款图本地缓存目录（ADR-007 决策 4）。"""
        return self.cache / "feishu_img"

    @property
    def frames_cache(self) -> Path:
        """抽帧缓存目录。"""
        return self.cache / "frames"
