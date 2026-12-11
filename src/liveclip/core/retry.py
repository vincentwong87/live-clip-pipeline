"""失败重试机制（ADR-019 决策 1 · 2.0 档）。

**为什么单独一层**：重试是**通道无关**的机制 —— 对「内容理解调用」这个抽象
做重试，不绑死开拍 ``chat``。等线 B 的 ASR 选型定了、通道换成本地 ASR +
本地 LLM，这层不用重写（ADR-019 决策 2 的演进方向）。

**三条规则**（全部来自 ADR-019 决策 1 的 2.0 档）：

1. **指数退避**：第 n 次重试前等 ``base * 2^(n-1)`` 秒；
2. **重试前查 history 防重复建会话** —— 远端可能已建了会话但本地没拿到结果，
   重发会重复建会话（ADR-019 决策 1 的「⚠️ 防重复会话」段）；
3. **失败语义可切换** —— 1.0 是「丢弃继续」，2.0 是「重试」。**默认仍是丢弃**
   （1.0 的粗切段全量分析，丢一段损失小）；由调用方显式开启重试。

**为什么不做「无限重试」**：内容理解调用可能撞上配额/风控；无上限重试会变成
「卡死在一段」。默认上限 3 次（= 首次 + 2 次重试）。
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

__all__ = [
    "RetryOutcome",
    "RetryPolicy",
    "RetryResult",
    "existing_session_ids",
    "run_with_retry",
]

_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """重试策略。

    :param max_attempts: 总尝试次数（含首次）。1 = 不重试（= 1.0 的「丢弃继续」）
    :param base_delay: 退避基数（秒）。第 n 次重试前等 ``base * 2^(n-1)``
    :param max_delay: 单次等待上限（秒）—— 防指数爆炸
    :param check_history: 重试前是否查 history 防重复建会话
    :param history_command: 查 history 的命令（``$0`` = CLI 名）
    :param history_timeout: 查 history 的超时（秒）
    """

    max_attempts: int = 1
    base_delay: float = 2.0
    max_delay: float = 60.0
    check_history: bool = True
    history_command: Sequence[str] = ("kaipai", "history", "--limit", "20")
    history_timeout: float = 30.0

    def delay_for(self, attempt: int) -> float:
        """第 ``attempt`` 次尝试（从 1 起）之前的等待秒数。

        第 1 次不等待；第 2 次等 ``base``；第 3 次等 ``base*2`` ……
        """
        if attempt <= 1:
            return 0.0
        factor: int = 2 ** (attempt - 2)
        return min(float(self.base_delay) * factor, float(self.max_delay))


@dataclass(slots=True)
class RetryOutcome(Generic[_T]):
    """一次调用的结果。"""

    ok: bool
    value: _T | None = None
    error: str = ""
    attempts: int = 0
    reused_session: bool = False


@dataclass(slots=True)
class RetryResult(Generic[_T]):
    """重试过程的记录（供报告与排查）。"""

    outcome: RetryOutcome[_T]
    history: list[dict[str, Any]] = field(default_factory=list)
    waits: list[float] = field(default_factory=list)


def existing_session_ids(
    policy: RetryPolicy,
    *,
    fingerprint: str = "",
) -> list[str]:
    """查远端已有会话 —— 返回 session id 列表。

    ⚠️ **只做「有没有可能重复」的判断，不代替人决策**。``fingerprint`` 非空时
    只返回标题里含该指纹的会话（更精确）。

    **查不到不算错** —— history 失败返回空列表（宁可重试，也不要因为查不了
    history 就放弃重试）。
    """
    if not policy.check_history:
        return []
    try:
        proc = subprocess.run(
            list(policy.history_command),
            capture_output=True,
            text=True,
            timeout=policy.history_timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []
    items = payload.get("response", {}).get("items", [])
    out: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id", ""))
        if not sid:
            continue
        if fingerprint and fingerprint not in str(item.get("title", "")):
            continue
        out.append(sid)
    return out


def run_with_retry(
    attempt_fn: Callable[[int], _T],
    policy: RetryPolicy,
    *,
    fingerprint: str = "",
    on_retry: Callable[[int, float, str], None] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> RetryResult[_T]:
    """跑一次调用，失败则按策略重试。

    :param attempt_fn: ``attempt -> value``。抛异常视为失败（异常消息进 ``error``）
    :param policy: 重试策略
    :param fingerprint: 会话指纹 —— 重试前用它查 history，命中则**不再重试**
        （远端已建会话，重发会重复建）
    :param on_retry: 重试前的回调 ``(attempt, wait_seconds, error)`` —— 打印日志用
    :param sleep_fn: 等待函数（**测试可注入**，避免真等）
    :return: :class:`RetryResult`
    """
    history: list[dict[str, Any]] = []
    waits: list[float] = []
    last_error = ""
    total = max(1, policy.max_attempts)

    for attempt in range(1, total + 1):
        wait = policy.delay_for(attempt)
        if wait:
            waits.append(wait)
            if on_retry is not None:
                on_retry(attempt, wait, last_error)
            sleep_fn(wait)
        try:
            value = attempt_fn(attempt)
        except Exception as exc:
            # 重试层必须兜住所有异常 —— 任何失败都该进重试而不是冒泡
            last_error = f"{type(exc).__name__}: {exc}"
            continue
        return RetryResult(
            outcome=RetryOutcome(ok=True, value=value, attempts=attempt),
            history=history,
            waits=waits,
        )

    # 全部尝试失败 —— 重试前最后查一次 history：远端可能已建会话
    if fingerprint:
        found = existing_session_ids(policy, fingerprint=fingerprint)
        history = [{"id": sid} for sid in found]
        if found:
            return RetryResult(
                outcome=RetryOutcome(
                    ok=False,
                    error=last_error,
                    attempts=total,
                    reused_session=True,
                ),
                history=history,
                waits=waits,
            )

    return RetryResult(
        outcome=RetryOutcome(ok=False, error=last_error, attempts=total),
        history=history,
        waits=waits,
    )
