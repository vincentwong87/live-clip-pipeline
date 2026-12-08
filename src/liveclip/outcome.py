"""步骤返回值契约。

STD-004 §3 的四条硬规定：

1. **不含业务数据，只含路径。** ADR-006「step 之间只传路径不传业务数据」
   在返回值上同样成立 —— 下游要业务数据自己去读文件（文件即接口，ADR-008）。
2. **``artifacts`` / ``skipped`` 分开两个字段。** 幂等命中是"没产出但也没失败"，
   与"产出了"必须可区分（STD-002：幂等命中不是失败）。
3. **"部分成功"不新增状态。** 一批 10 条成功 7 条 → ``status="warn"``、
   ``artifacts`` 装 7 条路径、``message`` 写"3 条失败"，失败明细在 ``ReportWriter`` 里。
   新增 ``partial`` 状态会让退出码映射变成两套，而 STD-002 要求退出码语义全局统一。
4. **``message`` 只放一句话人类可读摘要**，不塞结构化失败列表。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

__all__ = ["StepOutcome", "StepStatus"]

#: 步骤状态三态。刻意**没有** ``partial``（STD-004 §3 硬规定 3）。
StepStatus = Literal["ok", "warn", "failed"]


@dataclass(frozen=True, slots=True)
class StepOutcome:
    """一个步骤的整体结论。

    :param status: 三态之一
    :param exit_code: 0 或 1（参数错误不进 step，由 CLI 层拦，返回 2）
    :param artifacts: 本步骤产出的路径
    :param skipped: 幂等命中而跳过的路径
    :param message: 一句话人类可读摘要
    """

    status: StepStatus
    exit_code: Literal[0, 1]
    artifacts: tuple[Path, ...] = field(default_factory=tuple)
    skipped: tuple[Path, ...] = field(default_factory=tuple)
    message: str = ""

    @property
    def ok(self) -> bool:
        """是否未硬失败。``warn`` 也算成功（退出码 0）。"""
        return self.exit_code == 0

    def to_dict(self) -> dict[str, object]:
        """可 JSON 序列化的字典。"""
        return {
            "status": self.status,
            "exit_code": self.exit_code,
            "artifacts": [str(p) for p in self.artifacts],
            "skipped": [str(p) for p in self.skipped],
            "message": self.message,
        }
