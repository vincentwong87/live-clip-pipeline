"""画面描述的**唯一权威来源** —— match 的 ``video_description``（ADR-043）。

**为什么要有这个模块**（ADR-043 背景）：

``color_and_style``（chat 分析给的「画面可见的颜色与轮廓」）在 **段级（300–400s）**
尺度上估款时间窗 ⇒ 一段里多件衣服混进一个 style 记录 ⇒ **描述的是另一个时刻的衣服**
（RES-046 §4.8 实测 3/5 张冠李戴）。而 match 的 ``video_description``
是**看帧**产出的，与画面严格对齐。

⇒ 本模块是 ADR-043 决策 1 的**唯一落地入口**：三处消费方
（copy / cover / subtitle）都从这里取，**不再各读各的**。

**关键口径**（组号）::

    match 的 group_id == 打分 quality_score.json 的 group_id == subcopy 的 style_index

三处消费方拿到的都是**同一个组号**，所以按组号对齐即可。

**兜底**（ADR-043 决策 3）：``video_description`` 为空（manual 档 / 无匹配 /
match 根本没跑）⇒ **不退回 ``color_and_style``** —— 只写 ASR 可证实的
（``fabric_term`` + 卖点词），颜色款式**不强写**。宁可缺位，不可张冠李戴。
"""

from __future__ import annotations

import json
from pathlib import Path

__all__ = [
    "MATCH_RESULT_REL",
    "SCORING_REL",
    "VisualDescription",
    "load_group_ranges",
    "load_visual_descriptions",
    "resolve_by_index",
    "resolve_by_time",
]


#: match 的匹配结果在**选片目录**里的相对路径（与 ``liveclip.steps.match`` 同口径）。
MATCH_RESULT_REL = "match/match_result.json"

#: 打分产物在选片目录里的相对路径（**组号 + 组区间**的权威来源）。
SCORING_REL = "scoring/quality_score.json"


class VisualDescription:
    """一款的画面描述（取自 match 的 ``video_description``）。

    :param style_index: 款序号（= match 的 ``group_id``）
    :param video_description: match 的画面语义描述（**可能为空**）
    :param no_match: match 判「库外无匹配」
    :param sku: 匹配到的款号（``confirmed`` 时非空）
    """

    __slots__ = ("no_match", "sku", "style_index", "video_description")

    def __init__(
        self,
        style_index: int,
        video_description: str = "",
        no_match: bool = False,
        sku: str = "",
    ) -> None:
        self.style_index = style_index
        self.video_description = video_description
        self.no_match = no_match
        self.sku = sku

    @property
    def usable(self) -> bool:
        """画面描述**是否可用**（非空 ⇒ 可用）。"""
        return bool(self.video_description.strip())

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return (
            f"VisualDescription(style_index={self.style_index}, "
            f"usable={self.usable}, no_match={self.no_match})"
        )


def load_visual_descriptions(match_result_path: Path) -> dict[int, VisualDescription]:
    """读 match 的匹配结果 → ``{组号: 画面描述}``。

    ⚠️ **文件不存在 ⇒ 返回空 dict（不是错误）** —— match 压根没跑（主链路
    就没有 match 步）时，三处消费方**自动落到 ADR-043 决策 3 的兜底**。

    ⚠️ **``no_match`` 的组照样保留** —— match 判「库外」时模型**可能**仍给了
    画面语义（两个字段是独立解析的，见 ``liveclip.match``），有就用。

    :param match_result_path: ``match_result.json`` 的路径
    :return: ``{group_id: VisualDescription}``；读不到 ⇒ 空 dict
    """
    if not match_result_path.exists():
        return {}
    try:
        payload = json.loads(match_result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}

    out: dict[int, VisualDescription] = {}
    rows = payload.get("groups")
    if not isinstance(rows, list):
        return {}

    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_index = row.get("group_id")
        if raw_index is None:
            continue
        try:
            group_id = int(raw_index)
        except (TypeError, ValueError):
            continue

        assignment = row.get("assignment")
        sku = ""
        if isinstance(assignment, dict) and assignment.get("status") == "confirmed":
            sku = str(assignment.get("sku", "") or "").strip()

        description = str(row.get("video_description", "") or "").strip()
        out[group_id] = VisualDescription(
            style_index=group_id,
            video_description=description,
            no_match=bool(row.get("no_match", False)),
            sku=sku,
        )
    return out


def resolve_visual_description(
    descriptions: dict[int, VisualDescription],
    style_index: int,
) -> str:
    """取某款的画面描述 —— **空就是空，不退回别处**。

    ⚠️ **绝不退回 ``color_and_style``**（ADR-043 红线 3）—— 那是「另一个
    时刻的衣服」的描述，比没有更糟。

    :param descriptions: :func:`load_visual_descriptions` 的结果
    :param style_index: 款序号（= match 的 ``group_id``）
    :return: 画面描述文本；**取不到或为空 ⇒ 空串**
    """
    item = descriptions.get(style_index)
    if item is None:
        return ""
    return item.video_description


def load_group_ranges(recut_dir: Path) -> dict[int, tuple[float, float]]:
    """读打分产物 → ``{组号: (组区间起, 组区间止)}``。

    ⚠️ **这是「组号 ↔ 时间区间」的唯一权威来源** —— 打分产物
    ``quality_score.json`` 的 ``group_range`` 是 match 的选组输入，
    也就是**组号的定义处**。

    :param recut_dir: 选片目录（``data/work/<unit_id>/recut/``）
    :return: ``{group_id: (start, end)}``；读不到 ⇒ 空 dict
    """
    path = recut_dir / SCORING_REL
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}

    out: dict[int, tuple[float, float]] = {}
    for row in payload.get("scores", []) or []:
        if not isinstance(row, dict):
            continue
        span = row.get("group_range")
        if not isinstance(span, (list, tuple)) or len(span) < 2:
            continue
        try:
            group_id = int(row["group_id"])
            start = float(span[0])
            end = float(span[1])
        except (KeyError, TypeError, ValueError):
            continue
        out[group_id] = (start, end)
    return out


def resolve_by_index(
    descriptions: dict[int, VisualDescription],
    style_index: int,
) -> str:
    """**按组号**取画面描述（2.0 链路：``style_index`` == match 的 ``group_id``）。

    ⚠️ **口径依据**：``liveclip.steps.subcopy`` 的组号注释 —— 「``style_index``
    **==** 打分 ``quality_score.json`` 的 ``group_id``（``probe_scoring.py``
    已确认）⇒ 直接匹配，**不重排、不转 0-based**」。

    :param descriptions: :func:`load_visual_descriptions` 的结果
    :param style_index: 款序号（= match 的 ``group_id``）
    :return: 画面描述文本；**取不到或为空 ⇒ 空串**
    """
    return resolve_visual_description(descriptions, style_index)


def resolve_by_time(
    descriptions: dict[int, VisualDescription],
    group_ranges: dict[int, tuple[float, float]],
    start: float,
    end: float,
    *,
    tolerance: float = 0.5,
) -> str:
    """**按时间区间**取画面描述（1.0 链路：款序号与组号**不同源**）。

    ⚠️ **为什么 1.0 必须按时间** —— 1.0 的 ``style_index`` 来自
    ``analysis.json`` 的款序号（chat 分析产出），而 match 的 ``group_id``
    来自选片打分产物的组号。**两套编号不是同一套** ⇒ 按序号对齐 =
    张冠李戴（正是本 ADR 要根治的病）。⇒ 改用**时间区间**对齐：
    款区间与组区间重叠 ⇒ 判定为同一款。

    ⚠️ **重叠判据**：两个区间有**实际重叠**（不是仅端点相接）。
    ⚠️ **多个组重叠** ⇒ 取**区间重叠最长**的那个（确定性，不猜）。

    :param descriptions: :func:`load_visual_descriptions` 的结果
    :param group_ranges: :func:`load_group_ranges` 的结果
    :param start: 款区间起始秒
    :param end: 款区间止秒
    :param tolerance: 边界容差（秒）
    :return: 画面描述文本；**无匹配组 ⇒ 空串**
    """
    best: tuple[float, int] | None = None
    for group_id, (g_start, g_end) in group_ranges.items():
        overlap = min(end, g_end) - max(start, g_start)
        if overlap <= tolerance:
            continue
        if best is None or overlap > best[0]:
            best = (overlap, group_id)
    if best is None:
        return ""
    return resolve_visual_description(descriptions, best[1])
