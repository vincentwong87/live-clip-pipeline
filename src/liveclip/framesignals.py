"""帧级信号：低信息帧的**逐帧**原值 + 「某秒是不是废帧」的判定。

**为什么要有这个模块**（ADR-035 决策 4，T34）：

A-1 的 ``prescreen.json`` 只落了**段级** ratio（``dark_ratio`` / ``flat_ratio`` /
``dead_ratio``），定位不到「某一句的起始帧是不是废帧」。
⇒ A-3 只能**自己再扫一遍全场**（实测 67 分钟视频 **1 分 44 秒**），
每场都付一次这个固定成本。

**本模块的解法**：A-1 扫帧时把**逐帧原值**顺手落盘（**零额外扫描** —— 只是序列化
已有的采样结果），A-3 读这个文件替代自扫帧。

⚠️ **落的是原值不是判定结果** —— 阈值是业务判据（STD-004 §2），
判定留给消费方按 ``config.toml`` 的阈值算。
这样**改阈值不需要重新扫帧**（这正是「空间换时间」买到的东西）。

⚠️ **口径提醒**：本模块的「废帧」是**逐帧**判定（单帧黑闪即废），
与 A-1 的**连续时长**口径**刻意不同**：

- A-1 判「整段废掉」⇒ 1 帧黑闪与 40s 黑屏意义天不同 ⇒ 用连续区间
- A-3 判「**这一帧**能不能当开头」⇒ 开头黑一下就是硬伤 ⇒ 用逐帧

纯计算模块：只收裸对象与数值，不 import 其他 liveclip 模块（plan §3.1）。
"""

from __future__ import annotations

import json
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "FRAME_SIGNALS_NAME",
    "FrameSignals",
    "read_frame_signals",
    "write_frame_signals",
]

#: 帧级信号文件名（场次内 ``segments/`` 下）
FRAME_SIGNALS_NAME = "frame_signals.json"

#: 落盘文件的列定义（紧凑数组，一行一帧）
_COLUMNS = ("time", "y_avg", "contrast")


@dataclass(frozen=True, slots=True)
class FrameSignals:
    """全场逐帧亮度原值。

    :param times: 各采样帧的时间（秒，升序）
    :param y_avgs: 各帧平均亮度（``YAVG``）
    :param contrasts: 各帧明暗层次（``YMAX - YMIN``）
    :param sample_fps: 采样帧率
    """

    times: tuple[float, ...] = ()
    y_avgs: tuple[float, ...] = ()
    contrasts: tuple[float, ...] = ()
    sample_fps: float = 1.0

    def __bool__(self) -> bool:
        return bool(self.times)

    @property
    def frame_count(self) -> int:
        return len(self.times)

    @property
    def step(self) -> float:
        """采样步长（相邻点间隔的中位数，容忍个别抖动）。"""
        if len(self.times) < 2:
            return 1.0 / max(self.sample_fps, 0.01)
        gaps = sorted(b - a for a, b in zip(self.times, self.times[1:], strict=False))
        return gaps[len(gaps) // 2] or 1.0

    def is_dead_at(
        self,
        t: float,
        *,
        dark_threshold: float,
        flat_threshold: float,
        tolerance: float | None = None,
    ) -> bool:
        """``t`` 那一秒的帧是不是**废帧**（逐帧口径）。

        废帧 = **暗帧**（``YAVG < dark_threshold``）**或** **纯色帧**
        （``YMAX - YMIN < flat_threshold``）。

        ⚠️ **逐帧口径** —— 单帧黑闪即废（与 A-1 的连续时长口径刻意不同，
        见模块 docstring）。

        :param t: 绝对秒
        :param dark_threshold: 暗帧阈值（``YAVG``）
        :param flat_threshold: 纯色帧阈值（明暗层次）
        :param tolerance: 采样点匹配容差（默认 = 半个采样步长）
        """
        if not self.times:
            return False
        tol = self.step / 2 if tolerance is None else tolerance

        # 找离 t 最近的采样点（二分定位）
        index = bisect_left(self.times, t)
        candidates = []
        if index < len(self.times):
            candidates.append(index)
        if index > 0:
            candidates.append(index - 1)
        if not candidates:
            return False
        nearest = min(candidates, key=lambda i: abs(self.times[i] - t))
        if abs(self.times[nearest] - t) > tol:
            # 附近没有采样点 ⇒ 该秒没有观测到低信息 ⇒ 不算废帧
            return False
        return (
            self.y_avgs[nearest] < dark_threshold
            or self.contrasts[nearest] < flat_threshold
        )


def write_frame_signals(
    path: Path,
    *,
    times: Sequence[float],
    y_avgs: Sequence[float],
    contrasts: Sequence[float],
    sample_fps: float,
) -> Path:
    """落盘帧级信号（**零额外扫描** —— 只序列化已有的采样结果）。

    文件结构：表头 + 每帧一行紧凑数组（``[time, y_avg, contrast]``）。

    ⚠️ **落原值不落判定** —— 阈值是业务判据（STD-004 §2），
    判定留给消费方按 ``config.toml`` 的阈值算 ⇒ 改阈值不用重扫。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "{",
        '  "source": "prescreen-lowinfo",',
        '  "note": "逐帧低信息原值（YAVG / YMAX-YMIN）——阈值不在此判定，由消费方按 config.toml 算",',
        f'  "sample_fps": {sample_fps},',
        f'  "frame_count": {len(times)},',
        f'  "columns": {json.dumps(list(_COLUMNS))},',
        '  "frames": [',
    ]
    rows = []
    for t, y, c in zip(times, y_avgs, contrasts, strict=True):
        rows.append(f"    [{t:.3f}, {y:.2f}, {c:.2f}]")
    lines.append(",\n".join(rows))
    lines.append("  ]")
    lines.append("}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def read_frame_signals(path: Path) -> FrameSignals:
    """读帧级信号文件。

    :raises ValueError: 文件结构不对（列数不匹配 / 缺字段）
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} 根节点必须是对象")
    columns = payload.get("columns")
    if columns is not None and list(columns) != list(_COLUMNS):
        raise ValueError(f"{path} 的 columns 必须是 {list(_COLUMNS)}，实际 {columns}")
    rows = payload.get("frames")
    if not isinstance(rows, list):
        raise ValueError(f"{path} 缺 frames 数组")
    times: list[float] = []
    y_avgs: list[float] = []
    contrasts: list[float] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            raise ValueError(f"{path} 的 frames 行必须是 [time, y_avg, contrast]")
        times.append(float(row[0]))
        y_avgs.append(float(row[1]))
        contrasts.append(float(row[2]))
    return FrameSignals(
        times=tuple(times),
        y_avgs=tuple(y_avgs),
        contrasts=tuple(contrasts),
        sample_fps=float(payload.get("sample_fps", 1.0) or 1.0),
    )
