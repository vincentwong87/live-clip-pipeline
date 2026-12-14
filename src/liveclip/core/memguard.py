"""内存分级（tier）+ 预检护栏。

**背景**：低配机器（8GB 云主机 / 笔记本）跑 ASR 会被中途杀掉 ⇒ 应该在
**开跑前**就拒绝，而不是跑到一半才发现扛不住（README 台账 T56）。

⚠️ **本模块与「退出码 137」是两件事**（2026-12-15 实测澄清）：

- 历史 ASR 的 137 = **内核 OOM killer 杀的**（真 SIGKILL，见
  :class:`~liveclip.core.config.AsrConfig` 的 ``chunk_seconds`` docstring：
  「67 分钟音频被 SIGKILL（退出码 137）」）。
- 2026-12-15 那次 ``run_chat_analysis`` 的 137 = **工具层墙钟超时杀的**
  （沙箱 ``timeoutMs=600000`` 到点 → ``ProcessKill signal=term`` 失败 →
  waitpid 得 137），**跟内存无关**。

⇒ 本模块解决的是**前者**（真 OOM），但**两者都表现为 137**，所以
「低配机预检拒绝」这件事独立成立、值得做。

**纯函数、零外部依赖** —— 便于单测（单测交 04）。
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = [
    "ASR_MIN_GB",
    "MemTier",
    "MemoryGuardError",
    "TierSettings",
    "check_asr_memory",
    "classify_tier",
    "detect_total_memory_gb",
    "resolve_tier",
    "tier_settings",
]

#: ASR 的**最低**物理内存门槛（GB）。低于此值直接拒绝跑 ASR。
#:
#: ⚠️ 依据：``AsrConfig.chunk_seconds`` docstring 记录「180s = 内存 × 输出质量
#: 的平衡点（实测峰值 4.3GB）」⇒ 加上模型本身 + 音频缓冲 ⇒ 4GB 是能跑起来的
#: 下限，不是舒适值。
ASR_MIN_GB: Final[float] = 4.0

#: 环境变量名 —— **手动锁 tier**（覆盖自动探测）。
ENV_TIER: Final[str] = "LIVE_CLIP_MEM_TIER"

#: tier 阈值（GB，物理内存总量）。
_LOW_MAX_GB: Final[float] = 8.0
_MID_MAX_GB: Final[float] = 16.0


class MemoryGuardError(RuntimeError):
    """内存预检拒绝 —— 物理内存不够跑 ASR。"""


class MemTier(str):
    """内存档位（``low`` / ``mid`` / ``high``）。"""

    LOW: Final = "low"
    MID: Final = "mid"
    HIGH: Final = "high"

    ALL: Final = ("low", "mid", "high")


@dataclass(frozen=True, slots=True)
class TierSettings:
    """某个 tier 下的**全部**旋钮取值。

    ⚠️ **只覆盖 3 个真正敏感的旋钮**（2026-12-15 定）—— 不做凑数优化：
    download 并发 6 × 8MB = 48MB，调它收益 ≈ 0；真正吃内存的是
    **ASR 分片长度**和 **ffmpeg 编码预设**。

    :param download_concurrency: HLS 分片并发下载数
    :param asr_chunk_seconds: ASR 分片长度（秒）
    :param ffmpeg_preset: ffmpeg 编码预设（cut / subclip / trim 共用）
    """

    download_concurrency: int
    asr_chunk_seconds: float
    ffmpeg_preset: str


#: tier → 旋钮取值。**mid / high 完全一致** —— 差异只在 low 档。
#:
#: ⚠️ mid/high 同值是刻意的：ASR 的 180s 是 RES-013 定的「质量 × 内存」
#: 平衡点，ffmpeg 的 veryfast 也是现有基线 ⇒ **不因 tier 动它们**。
#: 只有 low 档（<8GB）才降 ASR 片长到 90s、换 ultrafast 预设。
_TIER_TABLE: Final[dict[str, TierSettings]] = {
    MemTier.LOW: TierSettings(
        download_concurrency=2,
        asr_chunk_seconds=90.0,
        ffmpeg_preset="ultrafast",
    ),
    MemTier.MID: TierSettings(
        download_concurrency=4,
        asr_chunk_seconds=180.0,
        ffmpeg_preset="veryfast",
    ),
    MemTier.HIGH: TierSettings(
        download_concurrency=6,
        asr_chunk_seconds=180.0,
        ffmpeg_preset="veryfast",
    ),
}


def detect_total_memory_gb() -> float:
    """探测**物理内存总量**（GB）。

    - macOS：``sysctl -n hw.memsize``
    - Linux：``/proc/meminfo`` 的 ``MemTotal``

    :return: GB（浮点）；探测失败抛 :class:`RuntimeError`（**不猜默认值** ——
        猜一个「看起来安全」的值会让护栏形同虚设）
    """
    if sys_platform() == "darwin":
        try:
            out = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"探测物理内存失败（sysctl 调不起来）：{exc}") from exc
        raw = out.stdout.strip()
        if out.returncode != 0 or not raw.isdigit():
            raise RuntimeError(f"探测物理内存失败（sysctl 返回 {out.returncode}，输出 {raw!r}）")
        return int(raw) / (1024**3)

    # Linux
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        raise RuntimeError("探测物理内存失败（/proc/meminfo 不存在）")
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                # "MemTotal:  16316596 kB"
                kb = int(line.split()[1])
                return kb / (1024**2)
    except (OSError, ValueError, IndexError) as exc:
        raise RuntimeError(f"探测物理内存失败（/proc/meminfo 解析出错）：{exc}") from exc
    raise RuntimeError("探测物理内存失败（/proc/meminfo 里没有 MemTotal）")


def sys_platform() -> str:
    """当前平台（抽成函数便于单测打桩）。"""
    import sys

    return sys.platform


def classify_tier(total_gb: float) -> str:
    """按物理内存总量映射 tier。

    - ``< 8G`` → ``low``
    - ``8 ~ 16G`` → ``mid``
    - ``> 16G`` → ``high``

    :param total_gb: 物理内存总量（GB）
    :return: ``"low"`` / ``"mid"`` / ``"high"``
    :raises ValueError: 传入非正数
    """
    if total_gb <= 0:
        raise ValueError(f"物理内存必须是正数（实际 {total_gb}）")
    if total_gb < _LOW_MAX_GB:
        return MemTier.LOW
    if total_gb <= _MID_MAX_GB:
        return MemTier.MID
    return MemTier.HIGH


def resolve_tier(
    *,
    cli_tier: str | None = None,
    env: dict[str, str] | None = None,
    total_gb: float | None = None,
) -> str:
    """解析最终生效的 tier。

    **覆盖优先级（从高到低）**：
    1. CLI 显式传参（``cli_tier``）
    2. 环境变量 ``LIVE_CLIP_MEM_TIER``（手动锁）
    3. 自动探测（物理内存）
    4. —— config.toml **不参与** tier 决策（config 现有值作为 mid/high 基线，
       由 tier 映射表覆盖，见 :data:`_TIER_TABLE`）

    :param cli_tier: CLI 显式指定的 tier
    :param env: 环境变量字典（默认读 :data:`os.environ`）
    :param total_gb: 已探测的物理内存（默认自动探测）
    :return: tier 字符串
    :raises ValueError: 指定的 tier 非法
    """
    environ = os.environ if env is None else env

    for source, value in (("CLI", cli_tier), ("环境变量", environ.get(ENV_TIER))):
        if value is None or not str(value).strip():
            continue
        tier = str(value).strip().lower()
        if tier not in MemTier.ALL:
            raise ValueError(
                f"内存档位非法（{source}）：{value!r}（只支持 {'/'.join(MemTier.ALL)}）"
            )
        return tier

    if total_gb is None:
        total_gb = detect_total_memory_gb()
    return classify_tier(total_gb)


def tier_settings(tier: str) -> TierSettings:
    """取某个 tier 的旋钮取值。

    :param tier: ``"low"`` / ``"mid"`` / ``"high"``
    :raises ValueError: tier 非法
    """
    key = str(tier).strip().lower()
    if key not in _TIER_TABLE:
        raise ValueError(f"内存档位非法：{tier!r}（只支持 {'/'.join(MemTier.ALL)}）")
    return _TIER_TABLE[key]


def check_asr_memory(
    *,
    cli_tier: str | None = None,
    total_gb: float | None = None,
    tier: str | None = None,
) -> tuple[str, float]:
    """ASR 前的**内存预检** —— 不够就**直接拒绝**。

    :param cli_tier: CLI 显式指定的 tier（``None`` ⇒ 按 tier 覆盖优先级解析）
    :param total_gb: 物理内存总量（GB）；``None`` ⇒ 自动探测
    :param tier: 已解析的 tier（优先级高于 ``cli_tier``，供内部调用）
    :return: ``(tier, total_gb)``
    :raises MemoryGuardError: 物理内存 < :data:`ASR_MIN_GB`
    """
    if tier is None:
        tier = resolve_tier(cli_tier=cli_tier, total_gb=total_gb)
    if total_gb is None:
        total_gb = detect_total_memory_gb()

    if total_gb < ASR_MIN_GB:
        raise MemoryGuardError(
            f"内存不足（{total_gb:.1f} GB），ASR 需 ≥{ASR_MIN_GB:.0f}GB，"
            f"请换机或跳过 analyze（tier={tier}）"
        )
    return tier, total_gb
