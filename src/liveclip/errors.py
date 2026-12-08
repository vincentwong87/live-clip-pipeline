"""错误类型与退出码映射。

STD-002 §2：退出码语义**全局统一**，不同 CLI 对同一个码不得给不同含义。

| 码 | 含义 |
|---|---|
| 0 | 成功（含"幂等命中已跳过"） |
| 1 | 有硬失败 / 业务失败 |
| 2 | 参数错误 |

**幂等命中不是失败** —— 这条写死在代码里，不靠每个 CLI 自己记。

各模块自有异常归位到下面两个基类（STD-002 §1）：
- :class:`HardFailure` —— 这一步没产出可用结果，阻断本环节（spec §3.2）
- :class:`LocalFailure` —— 个别款失败，其他正常，**不阻断全局**（spec §3.2）

「不可解释失败」（页面结构变更 / 未知错误）也归 :class:`HardFailure`，
但语义上它与「已知失败」不同：**立即停，不猜、不重试**（spec §3.2 / §3.4）。
用 :class:`UnexplainedFailure` 子类区分，便于报告里标出来。
"""

from __future__ import annotations

__all__ = [
    "EXIT_FAILED",
    "EXIT_OK",
    "EXIT_USAGE",
    "HardFailure",
    "LocalFailure",
    "UnexplainedFailure",
    "exit_code_for",
]

#: 成功（含"幂等命中已跳过"）
EXIT_OK = 0
#: 有硬失败 / 业务失败
EXIT_FAILED = 1
#: 参数错误
EXIT_USAGE = 2


class LiveClipError(RuntimeError):
    """本项目所有业务异常的基类。"""


class HardFailure(LiveClipError):
    """这一步没产出可用结果 —— 阻断本环节。

    对应 spec §3.2 的「硬失败」。调用方须停止后续步骤，不得猜测或重试刷。
    """


class LocalFailure(LiveClipError):
    """个别条目失败，其他条目正常 —— **不阻断全局**。

    对应 spec §3.2 的「局部失败」。失败条目进 ``unmatched/`` 或 ``failed/``，
    且**必须显式出现在运行报告里** —— 不能只报"完成"。
    """


class UnexplainedFailure(HardFailure):
    """页面结构变更 / 未知错误 —— 立即停，不猜、不重试。

    spec §3.4：「猜错会做出错误成片」。与普通 :class:`HardFailure` 分开，
    是为了让运行报告能显式标出"不可解释失败"，提醒人去查是不是平台改版了。
    """


def exit_code_for(exc: BaseException) -> int:
    """把异常映射到全局统一的退出码。

    - :class:`HardFailure`（含 :class:`UnexplainedFailure`）→ 1
    - :class:`LocalFailure` → 1（局部失败也是失败，但调用方通常已继续跑完其余条目）
    - 其余异常 → 1（未预期异常按失败处理，不吞掉）

    参数错误不归这里 —— 那由 CLI 层在进 step 之前拦下，返回 2（STD-002 §2）。
    """
    if isinstance(exc, (HardFailure, LocalFailure)):
        return EXIT_FAILED
    return EXIT_FAILED
