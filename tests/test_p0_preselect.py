"""P0 预选择判据回归（ADR-013 决策 6）。

每个剔除原因（R1–R6）都必须覆盖，且断言**剔除原因编号正确**（用 ``RejectReason``
常量，不靠字符串猜）；配额截断（Step 4）覆盖「score 降序取前 N」与「不足不补」。

合成数据构造 —— 不读真实媒体文件，不碰任何外部依赖。
"""

from __future__ import annotations

from pathlib import Path

from liveclip.preselect import (
    AnalysisResult,
    AnalysisSegment,
    AnalysisStyle,
    EditedLedger,
    MotionSamples,
    RejectReason,
    Segment,
    preselect,
)


def _seg(index: int, start: float, end: float, *, style_code: str = "") -> Segment:
    return Segment(
        session_id="20261207",
        index=index,
        start=start,
        end=end,
        clip_path=Path(f"clips/{index:02d}.mp4"),
        style_code=style_code,
    )


def _analysis(
    *,
    styles: tuple[AnalysisStyle, ...] = (),
    segments: tuple[AnalysisSegment, ...] = (),
) -> AnalysisResult:
    return AnalysisResult(segments=segments, styles=styles)


def _style(start: float, end: float, dense: tuple[float, float] | None) -> AnalysisStyle:
    return AnalysisStyle(
        start=start,
        end=end,
        fabric_term="四经绞罗",
        color_and_style="黑色上衣",
        selling_point_dense_range=dense,
    )


def _motion(pairs: list[tuple[float, float]]) -> MotionSamples:
    return MotionSamples(
        times=tuple(t for t, _ in pairs),
        motions=tuple(m for _, m in pairs),
    )


# ── R1：段内重叠 ≥2 款 ──────────────────────────────────────────────────


def test_r1_multi_style() -> None:
    """R1：段内重叠 ≥2 款（违反单款成片定义）。"""
    seg = _seg(1, 0.0, 100.0)
    analysis = _analysis(
        styles=(
            _style(0.0, 60.0, (5.0, 50.0)),  # 与下一款在 50–60 重叠
            _style(50.0, 100.0, (55.0, 90.0)),
        )
    )
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 0
    assert report.rejected_count == 1
    assert report.rejected[0].reason == RejectReason.MULTI_STYLE == "R1"


# ── R2：空镜/低运动占比 > 30% ───────────────────────────────────────────


def test_r2_empty_frame_ratio() -> None:
    """R2：YAVG<2.0 连续 ≥5s 的累计空镜 > 30% 段时长。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_style(0.0, 40.0, (5.0, 30.0)),))
    # 0–19s 静止（19s ≥ 5s），19–40s 有运动 → 空镜 19/40 = 47.5% > 30%
    pairs = [(float(t), 0.1) for t in range(19)] + [(float(t), 12.0) for t in range(19, 40)]
    report = preselect([seg], analysis, EditedLedger(), _motion(pairs))

    assert report.selected_count == 0
    assert report.rejected[0].reason == RejectReason.EMPTY_FRAME_RATIO == "R2"


# ── R3：闲聊占比 > 50% ──────────────────────────────────────────────────


def test_r3_chat_ratio() -> None:
    """R3：闲聊占比 > 50%。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(
        styles=(_style(0.0, 40.0, (5.0, 30.0)),),
        segments=(
            AnalysisSegment(start=0.0, end=25.0, category="闲聊"),
            AnalysisSegment(start=25.0, end=40.0, category="衣服讲解"),
        ),
    )
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 0
    assert report.rejected[0].reason == RejectReason.CHAT_RATIO == "R3"


# ── R4：无卖点（卖点密集区间缺失或 < 3s）────────────────────────────────


def test_r4_no_selling_point() -> None:
    """R4：卖点密集区间缺失。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_style(0.0, 40.0, None),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 0
    assert report.rejected[0].reason == RejectReason.NO_SELLING_POINT == "R4"


# ── R5：已剪过（edited_count >= 1）──────────────────────────────────────


def test_r5_already_edited() -> None:
    """R5：台账 edited_count >= 1（按 SKU 判，跨场累计）。"""
    seg = _seg(1, 0.0, 40.0, style_code="SKU-1")
    analysis = _analysis(styles=(_style(0.0, 40.0, (5.0, 30.0)),))
    ledger = EditedLedger(entries={"20261207@0.000": {"edited_count": 1, "sku": "SKU-1"}})
    report = preselect([seg], analysis, ledger, MotionSamples())

    assert report.selected_count == 0
    assert report.rejected[0].reason == RejectReason.ALREADY_EDITED == "R5"


# ── R6：卖点密集区间 < 20s（成片时长不足）────────────────────────────────


def test_r6_min_dense_duration() -> None:
    """R6：卖点密集区间 < 20s（13s 通过 R4 的 3s 门槛，但触发 R6）。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_style(0.0, 40.0, (5.0, 18.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 0
    assert report.rejected[0].reason == RejectReason.MIN_DENSE_DURATION == "R6"


# ── Step 4：配额截断 ────────────────────────────────────────────────────


def test_quota_truncates_and_records_overflow() -> None:
    """配额是上限：8 个合格段、quota=5 → selected 5，overflow 3。"""
    segments = [_seg(i + 1, float(i * 100), float(i * 100) + 40.0) for i in range(8)]
    analysis = _analysis(
        styles=tuple(
            _style(
                float(i * 100), float(i * 100) + 40.0, (float(i * 100) + 5.0, float(i * 100) + 35.0)
            )
            for i in range(8)
        )
    )
    report = preselect(segments, analysis, EditedLedger(), MotionSamples(), quota=5)

    assert report.selected_count == 5
    assert len(report.overflow) == 3
    # overflow 不是剔除 —— 没有原因编号
    assert report.rejected_count == 0


def test_quota_is_upper_bound_not_target() -> None:
    """配额不足不补：只有 2 个合格段就只出 2 条。"""
    segments = [_seg(1, 0.0, 40.0), _seg(2, 100.0, 140.0)]
    analysis = _analysis(
        styles=(
            _style(0.0, 40.0, (5.0, 30.0)),
            _style(100.0, 140.0, (105.0, 130.0)),
        )
    )
    report = preselect(segments, analysis, EditedLedger(), MotionSamples(), quota=5)
    assert report.selected_count == 2
    assert report.overflow == ()


def test_quota_picks_highest_score_first() -> None:
    """Step 4：score 降序取前 N —— quota=1 时选卖点更密集（得分更高）的段。"""
    segments = [_seg(1, 0.0, 40.0), _seg(2, 100.0, 140.0)]
    analysis = _analysis(
        styles=(
            _style(0.0, 40.0, (5.0, 27.0)),  # 卖点 22s
            _style(100.0, 140.0, (105.0, 135.0)),  # 卖点 30s
        )
    )
    report = preselect(segments, analysis, EditedLedger(), MotionSamples(), quota=1)

    assert report.selected_count == 1
    assert report.selected[0].segment.index == 2
    assert len(report.overflow) == 1
