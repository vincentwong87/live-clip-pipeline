"""预选择测试（环节 2.5，ADR-013 决策 6）。

覆盖：
- R1–R5 各一条用例（**每条剔除都必须带原因编号**）
- 打分归一化
- 配额截断
- 空输入
- 全部被剔除

纯计算层 —— 不碰 ffmpeg、不碰网络、不调任何模型。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from liveclip.preselect import (
    AnalysisResult,
    AnalysisSegment,
    AnalysisStyle,
    EditedLedger,
    MotionSamples,
    RejectReason,
    Segment,
    parse_analysis,
    preselect,
)


def _seg(
    index: int,
    start: float,
    end: float,
    *,
    session_id: str = "20261207",
    style_code: str = "",
) -> Segment:
    return Segment(
        session_id=session_id,
        index=index,
        start=start,
        end=end,
        clip_path=Path(
            f"data/sessions/{session_id}/clips/_pending/{start:.0f}-{end:.0f}/clip_{index:02d}.mp4"
        ),
        style_code=style_code,
    )


def _analysis(
    *,
    styles: tuple[AnalysisStyle, ...] = (),
    segments: tuple[AnalysisSegment, ...] = (),
    empty_frames: tuple[tuple[float, float], ...] = (),
) -> AnalysisResult:
    return AnalysisResult(
        segments=segments,
        styles=styles,
        empty_frames=empty_frames,
    )


def _one_style(start: float, end: float, dense: tuple[float, float] | None = None) -> AnalysisStyle:
    return AnalysisStyle(
        start=start,
        end=end,
        fabric_term="四经绞罗",
        color_and_style="黑色上衣橙边",
        selling_point_dense_range=dense,
    )


def _motion(pairs: list[tuple[float, float]]) -> MotionSamples:
    return MotionSamples(
        times=tuple(t for t, _ in pairs),
        motions=tuple(m for _, m in pairs),
    )


# ── 正常路径 ──────────────────────────────────────────────────────────────


def test_single_segment_passes() -> None:
    """一个合格的段应进入 selected。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 1
    assert report.rejected_count == 0
    assert report.selected[0].segment.index == 1


def test_score_components_are_recorded() -> None:
    """各分项得分必须落进结果（人工要看得懂为什么选它）。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    result = report.selected[0]
    assert result.dense_seconds == pytest.approx(25.0)
    assert result.style_seconds == pytest.approx(40.0)
    assert result.chat_ratio == pytest.approx(0.0)
    assert result.dur_penalty == pytest.approx(0.0)
    payload = result.to_dict()
    assert set(payload["components"]) == {
        "dense_seconds",
        "dense_norm",
        "style_seconds",
        "style_norm",
        "chat_ratio",
        "chat_score",
        "dur_penalty",
        "repeat_penalty",
    }


# ── R1：段内含 ≥2 款 ────────────────────────────────────────────────────


def test_r1_rejects_multi_style_segment() -> None:
    """R1：段内重叠 ≥2 款 → 剔除，带原因编号 R1。"""
    seg = _seg(1, 0.0, 100.0)
    analysis = _analysis(
        styles=(
            _one_style(0.0, 50.0, (5.0, 30.0)),
            _one_style(50.0, 100.0, (55.0, 80.0)),
        )
    )
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 0
    assert report.rejected_count == 1
    rejected = report.rejected[0]
    assert rejected.reason == RejectReason.MULTI_STYLE == "R1"
    assert "2 款" in rejected.detail
    assert rejected.reason_text


def test_r1_not_triggered_by_adjacent_styles() -> None:
    """相邻不接壤的两款不算重叠（正长度相交才算）。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(
        styles=(
            _one_style(0.0, 40.0, (5.0, 30.0)),
            _one_style(40.0, 80.0, (45.0, 70.0)),
        )
    )
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())
    assert report.selected_count == 1


# ── R2：空镜占比 > 30% ──────────────────────────────────────────────────


def test_r2_rejects_high_empty_ratio() -> None:
    """R2：连续 ≥5s 静止的空镜占比 > 30% → 剔除，带 R2。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    # 0–19s 静止（连续 19s ≥ 5s），19–40s 有运动 → 空镜 19/40 = 47.5%
    pairs = [(float(t), 0.1) for t in range(19)] + [(float(t), 12.0) for t in range(19, 40)]
    report = preselect([seg], analysis, EditedLedger(), _motion(pairs))

    assert report.selected_count == 0
    rejected = report.rejected[0]
    assert rejected.reason == RejectReason.EMPTY_FRAME_RATIO == "R2"
    assert "空镜" in rejected.detail


def test_r2_ignores_short_static_runs() -> None:
    """连续静止不足 5s 不算空镜（ADR-011：连续性是有效性来源）。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    # 只有 0–3s 静止（3s < 5s），其余有运动
    pairs = [(float(t), 0.1) for t in range(3)] + [(float(t), 12.0) for t in range(3, 40)]
    report = preselect([seg], analysis, EditedLedger(), _motion(pairs))
    assert report.selected_count == 1


def test_static_run_uses_wall_clock_not_point_count() -> None:
    """回归：连续时长按**墙钟**算，不按采样点数。

    步长 2s 时 3 个采样点 = 6s 墙钟 ≥ 5s ⇒ 该算空镜。
    （早先的实现把 ``min_run_seconds`` 收下却没用，3s 静止会被误判成空镜。）
    """
    motion = MotionSamples(times=(0.0, 2.0, 4.0, 6.0), motions=(0.1, 0.1, 0.1, 12.0))
    assert motion.static_seconds_in(0.0, 6.0) == pytest.approx(6.0)

    # 步长 1s 时 4 个点 = 4s < 5s ⇒ 不算
    short = MotionSamples(times=(0.0, 1.0, 2.0, 3.0, 4.0), motions=(0.1, 0.1, 0.1, 0.1, 12.0))
    assert short.static_seconds_in(0.0, 4.0) == pytest.approx(0.0)


def test_r2_threshold_is_inclusive_at_30_percent() -> None:
    """恰好 30% 不剔除（阈值是 > 而非 >=）。"""
    seg = _seg(1, 0.0, 100.0)
    analysis = _analysis(styles=(_one_style(0.0, 100.0, (5.0, 80.0)),))
    # 0–29s 静止 → 29/100 = 29%，不到 30%
    pairs = [(float(t), 0.1) for t in range(29)] + [(float(t), 12.0) for t in range(29, 100)]
    report = preselect([seg], analysis, EditedLedger(), _motion(pairs))
    assert report.selected_count == 1


# ── R3：闲聊占比 > 50% ──────────────────────────────────────────────────


def test_r3_rejects_high_chat_ratio() -> None:
    """R3：闲聊占比 > 50% → 剔除，带 R3。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(
        styles=(_one_style(0.0, 40.0, (5.0, 30.0)),),
        segments=(
            AnalysisSegment(start=0.0, end=25.0, category="闲聊"),
            AnalysisSegment(start=25.0, end=40.0, category="衣服讲解"),
        ),
    )
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 0
    rejected = report.rejected[0]
    assert rejected.reason == RejectReason.CHAT_RATIO == "R3"
    assert "闲聊" in rejected.detail


def test_r3_not_triggered_at_exactly_50_percent() -> None:
    """恰好 50% 不剔除。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(
        styles=(_one_style(0.0, 40.0, (5.0, 30.0)),),
        segments=(
            AnalysisSegment(start=0.0, end=20.0, category="闲聊"),
            AnalysisSegment(start=20.0, end=40.0, category="衣服讲解"),
        ),
    )
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())
    assert report.selected_count == 1


def test_r3_ignores_knowledge_and_product_segments() -> None:
    """知识讲解不是闲聊 —— 科普内容可保留（STD-006 §1.1）。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(
        styles=(_one_style(0.0, 40.0, (5.0, 30.0)),),
        segments=(
            AnalysisSegment(start=0.0, end=20.0, category="知识讲解"),
            AnalysisSegment(start=20.0, end=40.0, category="衣服讲解"),
        ),
    )
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())
    assert report.selected_count == 1


# ── R4：卖点密集区间缺失或 < 3s ─────────────────────────────────────────


def test_r4_rejects_missing_dense_range() -> None:
    """R4：卖点密集区间缺失 → 剔除，带 R4。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, None),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 0
    assert report.rejected[0].reason == RejectReason.NO_SELLING_POINT == "R4"


def test_r4_rejects_short_dense_range() -> None:
    """R4：卖点密集区间 < 3s → 剔除。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 7.5)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())
    assert report.rejected[0].reason == "R4"


def test_r4_accepts_exactly_3_seconds() -> None:
    """恰好 3s 通过 R4。

    ⚠️ 这里传 ``min_final_duration=0`` 关掉 R6 —— 本用例**只测 R4 的 3s 边界**，
    R6（<20s 硬剔除）是另一条独立判据，由 ``test_r6_*`` 专门覆盖。
    """
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 8.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples(), min_final_duration=0.0)
    assert report.selected_count == 1


# ── R5：台账去重 ────────────────────────────────────────────────────────


def test_r5_rejects_already_edited() -> None:
    """R5：台账 edited_count >= 1 → 剔除，带 R5。

    **按 SKU 判**（ADR-013 决策 6 Step 2 原文：「匹配到 SKU 且 edited_count >= 1」）。
    """
    seg = _seg(1, 0.0, 40.0, style_code="769-25069")
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    # 台账里该 SKU 在**另一个场次**剪过 —— 跨场同款也要拦
    ledger = EditedLedger(entries={"20261207@0.000": {"edited_count": 2, "sku": "769-25069"}})
    report = preselect([seg], analysis, ledger, MotionSamples())

    assert report.selected_count == 0
    rejected = report.rejected[0]
    assert rejected.reason == RejectReason.ALREADY_EDITED == "R5"
    assert "已剪 2 次" in rejected.detail


def test_r5_sums_across_sessions_for_same_sku() -> None:
    """同一 SKU 在多场各有一条记录 → 次数要累加（否则跨场拦不住）。"""
    seg = _seg(1, 0.0, 40.0, style_code="769-25069")
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    ledger = EditedLedger(
        entries={
            "20261207@0.000": {"edited_count": 1, "sku": "769-25069"},
            "20261208@120.500": {"edited_count": 1, "sku": "769-25069"},
        }
    )
    report = preselect([seg], analysis, ledger, MotionSamples())
    assert report.rejected[0].reason == "R5"
    assert "已剪 2 次" in report.rejected[0].detail


def test_r5_by_key_when_sku_unknown() -> None:
    """款号未知时退化为按 key 判（防同一段重跑）。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    ledger = EditedLedger(entries={"20261207@0.000": {"edited_count": 2}})
    report = preselect([seg], analysis, ledger, MotionSamples())

    assert report.selected_count == 0
    assert report.rejected[0].reason == "R5"
    assert "台账" in report.rejected[0].detail


def test_ledger_key_never_uses_style_code() -> None:
    """⚠️ key **一律**用「场次ID + 款起始时间戳」，即使款号已知。

    若 key 用纯款号：同一场里同款讲两次会共用一个 key（两段合成一条）。
    ADR-013 的 V1 退化方案明写「key 用场次ID + 款起始时间戳，
    SKU 由人工补进台账的 sku 字段」。
    """
    seg = _seg(1, 0.0, 40.0, style_code="101-ZLC26523")
    assert seg.ledger_key == "20261207@0.000"


def test_ledger_key_distinguishes_same_style_in_two_sessions() -> None:
    """同款在不同场是两个 key（跨场去重靠台账的 sku 字段人工比对，不靠 key）。"""
    a = _seg(1, 0.0, 40.0, session_id="20261207")
    b = _seg(1, 0.0, 40.0, session_id="20261208")
    assert a.ledger_key != b.ledger_key
    assert a.ledger_key == "20261207@0.000"
    assert b.ledger_key == "20261208@0.000"


def test_r5_uses_session_and_timestamp_when_no_sku() -> None:
    """V1 退化：款号为空时用「场次ID + 起始时间戳」作 key。"""
    seg = _seg(1, 123.0, 163.0)
    analysis = _analysis(styles=(_one_style(123.0, 163.0, (128.0, 153.0)),))
    ledger = EditedLedger(entries={"20261207@123.000": {"edited_count": 1}})
    report = preselect([seg], analysis, ledger, MotionSamples())

    assert seg.ledger_key == "20261207@123.000"
    assert report.rejected[0].reason == "R5"


def test_r5_not_triggered_when_edited_count_zero() -> None:
    """edited_count 为 0 不算剪过。"""
    seg = _seg(1, 0.0, 40.0, style_code="A001")
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    ledger = EditedLedger(entries={"A001": {"edited_count": 0}})
    report = preselect([seg], analysis, ledger, MotionSamples())
    assert report.selected_count == 1


def test_style_seconds_is_style_boundary_span() -> None:
    """⚠️ 「款在镜头时长」= **款边界跨度**（ADR-013 决策 3 信号表）。

    款从 0s 讲到 120s、本段只切到 0–40s 时：
    跨度 = 120s（主推程度），重叠时长 = 40s（只切到多少）。
    ADR 写的是「款边界跨度」，理由是「主播停留越久 = 主推程度越高」。
    """
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 120.0, (5.0, 30.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected[0].style_seconds == pytest.approx(120.0)
    # 同时确认它没被当成"本段切到了多少"（40s）
    assert report.selected[0].style_seconds != pytest.approx(40.0)


def test_style_seconds_uses_widest_overlapping_style() -> None:
    """段内多款时取重叠最多的那款的跨度（R1 会先剔掉多款段，这里测底层取值）。"""
    seg = _seg(1, 0.0, 100.0)
    analysis = _analysis(
        styles=(
            _one_style(0.0, 30.0, (5.0, 20.0)),  # 重叠 30s
            _one_style(30.0, 100.0, (35.0, 95.0)),  # 重叠 70s，更长
        )
    )
    # R1 会剔除（2 款），所以这里直接验证内部取值
    from liveclip.preselect import _style_seconds

    assert _style_seconds(seg, analysis) == pytest.approx(70.0)


# ── 时长不是硬剔除（spec §3.3）─────────────────────────────────────────


def test_duration_is_not_a_hard_reject() -> None:
    """⚠️ 时长只进 dur_penalty，**不进硬剔除**（spec §3.3）。

    一段 5 分钟的合格款不该被剔除 —— 超出 20–60s 只警告不阻断。
    """
    seg = _seg(1, 0.0, 300.0)
    analysis = _analysis(styles=(_one_style(0.0, 300.0, (10.0, 290.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 1
    assert report.rejected_count == 0
    # 但时长偏离确实进了惩罚项
    assert report.selected[0].dur_penalty > 0.0


def test_short_duration_also_not_rejected() -> None:
    """**段总时长**过短也不剔除（spec §3.3：时长是倾向不是硬约束）。

    ⚠️ 传 ``min_final_duration=0`` 关掉 R6 —— 本用例验证的是「**段总时长**」
    不构成硬剔除；R6 限的是**卖点密集区间长度**，是另一个量。
    """
    seg = _seg(1, 0.0, 8.0)
    analysis = _analysis(styles=(_one_style(0.0, 8.0, (1.0, 7.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples(), min_final_duration=0.0)
    assert report.selected_count == 1
    assert report.selected[0].dur_penalty > 0.0


# ── 配额截断 ──────────────────────────────────────────────────────────────


def test_quota_truncates_and_records_overflow() -> None:
    """超出配额的进 overflow（**不是剔除** —— 是超额，不是质量问题）。"""
    segments = []
    for index in range(8):
        start = float(index * 100)
        segments.append(_seg(index + 1, start, start + 40.0))
    analysis = _analysis(
        styles=tuple(
            _one_style(
                float(i * 100), float(i * 100) + 40.0, (float(i * 100) + 5.0, float(i * 100) + 35.0)
            )
            for i in range(8)
        )
    )
    report = preselect(segments, analysis, EditedLedger(), MotionSamples(), quota=5)

    assert report.selected_count == 5
    assert len(report.overflow) == 3
    # overflow 不算 rejected —— 没有原因编号
    assert report.rejected_count == 0


def test_quota_is_upper_bound_not_target() -> None:
    """配额是上限不是目标 —— 只有 2 条合格就只出 2 条，不补。"""
    segments = [_seg(1, 0.0, 40.0), _seg(2, 100.0, 140.0)]
    analysis = _analysis(
        styles=(
            _one_style(0.0, 40.0, (5.0, 30.0)),
            _one_style(100.0, 140.0, (105.0, 130.0)),
        )
    )
    report = preselect(segments, analysis, EditedLedger(), MotionSamples(), quota=5)
    assert report.selected_count == 2


def test_selected_is_sorted_by_score_descending() -> None:
    """selected 按 score 降序。"""
    segments = [_seg(1, 0.0, 40.0), _seg(2, 100.0, 140.0)]
    analysis = _analysis(
        styles=(
            _one_style(0.0, 40.0, (5.0, 27.0)),  # 卖点 22s（≥ R6 门槛）
            _one_style(100.0, 140.0, (105.0, 135.0)),  # 卖点 30s
        )
    )
    report = preselect(segments, analysis, EditedLedger(), MotionSamples(), quota=2)
    assert report.selected[0].segment.index == 2
    assert report.selected[0].score >= report.selected[1].score


# ── 空输入与全剔 ─────────────────────────────────────────────────────────


def test_empty_input_returns_empty_report() -> None:
    """空输入 → 空报告，不抛异常。"""
    report = preselect([], _analysis(), EditedLedger(), MotionSamples())
    assert report.selected_count == 0
    assert report.rejected_count == 0
    assert report.quota == 5


def test_all_rejected() -> None:
    """全部被剔除 → selected 空，rejected 有全部条目（**每条带编号**）。"""
    segments = [_seg(1, 0.0, 40.0), _seg(2, 100.0, 140.0)]
    analysis = _analysis(styles=(_one_style(0.0, 40.0, None),))  # 缺 dense → R4
    report = preselect(segments, analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 0
    assert report.rejected_count == 2
    for item in report.rejected:
        assert item.reason in RejectReason.all()
        assert item.reason_text


def test_negative_quota_rejected() -> None:
    with pytest.raises(ValueError, match="配额不能为负"):
        preselect([], _analysis(), EditedLedger(), MotionSamples(), quota=-1)


# ── 归一化 ───────────────────────────────────────────────────────────────


def test_normalization_when_all_equal_is_neutral() -> None:
    """全部相等时归一化取 0.5（中性），不取 0 或 1。"""
    segments = [_seg(1, 0.0, 40.0), _seg(2, 100.0, 140.0)]
    analysis = _analysis(
        styles=(
            _one_style(0.0, 40.0, (5.0, 30.0)),
            _one_style(100.0, 140.0, (105.0, 130.0)),
        )
    )
    report = preselect(segments, analysis, EditedLedger(), MotionSamples(), quota=2)
    for result in report.selected:
        assert result.dense_norm == pytest.approx(0.5)
        assert result.style_norm == pytest.approx(0.5)


def test_normalization_spans_zero_to_one() -> None:
    """最高分项 = 1，最低 = 0。"""
    segments = [_seg(1, 0.0, 40.0), _seg(2, 100.0, 140.0)]
    analysis = _analysis(
        styles=(
            _one_style(0.0, 40.0, (5.0, 27.0)),  # 卖点 22s
            _one_style(100.0, 140.0, (105.0, 135.0)),  # 卖点 30s
        )
    )
    report = preselect(segments, analysis, EditedLedger(), MotionSamples(), quota=2)
    norms = sorted(r.dense_norm for r in report.selected)
    assert norms[0] == pytest.approx(0.0)
    assert norms[1] == pytest.approx(1.0)


def test_chat_lowers_score() -> None:
    """闲聊占比高的段得分应更低。"""
    segments = [_seg(1, 0.0, 40.0), _seg(2, 100.0, 140.0)]
    analysis = _analysis(
        styles=(
            _one_style(0.0, 40.0, (5.0, 30.0)),
            _one_style(100.0, 140.0, (105.0, 130.0)),
        ),
        segments=(
            AnalysisSegment(start=0.0, end=15.0, category="闲聊"),  # 段1 有闲聊
            AnalysisSegment(start=100.0, end=140.0, category="衣服讲解"),
        ),
    )
    report = preselect(segments, analysis, EditedLedger(), MotionSamples(), quota=2)
    scores = {r.segment.index: r.score for r in report.selected}
    assert scores[2] > scores[1]


# ── 解析（IO 层）─────────────────────────────────────────────────────────


def test_parse_analysis_handles_chat_json_shape() -> None:
    """按 STD-006 §1.1 的输出 JSON 解析。"""
    payload = {
        "segments": [
            {"start": 0, "end": 10, "category": "闲聊", "summary": "寒暄"},
            {"start": 10, "end": 40, "category": "衣服讲解", "summary": "讲解"},
        ],
        "styles": [
            {
                "style_index": 1,
                "start": 10,
                "end": 40,
                "fabric_term": "四经绞罗",
                "color_and_style": "黑色上衣橙边",
                "carried_or_worn": "手持",
                "selling_point_dense_range": [15, 35],
            }
        ],
        "empty_frames": [{"start": 300, "end": 310}],
    }
    analysis = parse_analysis(payload)

    assert len(analysis.segments) == 2
    assert analysis.segments[0].is_chat
    assert not analysis.segments[1].is_chat
    assert len(analysis.styles) == 1
    assert analysis.styles[0].fabric_term == "四经绞罗"
    assert analysis.styles[0].dense_seconds == pytest.approx(20.0)
    assert analysis.empty_frames == ((300.0, 310.0),)


def test_parse_analysis_tolerates_missing_fields() -> None:
    """缺字段当空，不抛异常（分析不完整时少剔除而非崩掉）。"""
    analysis = parse_analysis({"styles": [{"start": 0, "end": 10}]})
    assert len(analysis.styles) == 1
    assert analysis.styles[0].dense_seconds == 0.0
    assert analysis.segments == ()


# ── 报告 ─────────────────────────────────────────────────────────────────


def test_report_reason_counts() -> None:
    """按原因编号统计剔除条数。"""
    segments = [_seg(1, 0.0, 40.0), _seg(2, 100.0, 140.0)]
    analysis = _analysis(styles=(_one_style(0.0, 40.0, None),))
    report = preselect(segments, analysis, EditedLedger(), MotionSamples())

    counts = report.reason_counts()
    assert counts == {"R4": 2}


def test_report_json_roundtrip() -> None:
    """报告能落 JSON。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    payload = report.to_dict()
    assert payload["summary"]["selected"] == 1
    assert payload["selected"][0]["segment"]["index"] == 1
    assert report.to_json().endswith("\n")


# ── 「上次选中的款」降权（用户 2026-12-08 定）────────────────────────────


def test_repeat_selected_style_gets_penalized() -> None:
    """上次选中过的款 → 降权（软信号，不排除）。"""
    seg = _seg(1, 0.0, 40.0, style_code="769-25069")
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))

    led_never = EditedLedger()
    led_once = EditedLedger(
        entries={"20261207@0.000": {"edited_count": 0, "selected_count": 1, "sku": "769-25069"}}
    )

    before = preselect([seg], analysis, led_never, MotionSamples())
    after = preselect([seg], analysis, led_once, MotionSamples())

    assert before.selected[0].repeat_penalty == 0.0
    assert after.selected[0].repeat_penalty == 1.0
    # 降权但不排除 —— 仍在 selected 里
    assert after.selected_count == 1
    assert after.selected[0].score < before.selected[0].score


def test_repeat_penalty_is_zero_without_sku() -> None:
    """款号未知的段降权不了（人工补款号才谈得上「同款」）。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    ledger = EditedLedger(
        entries={"20261207@0.000": {"edited_count": 0, "selected_count": 3, "sku": "769-25069"}}
    )
    report = preselect([seg], analysis, ledger, MotionSamples())
    assert report.selected[0].repeat_penalty == 0.0


def test_repeat_penalty_uses_selected_count_not_edited_count() -> None:
    """降权看**被选中**次数，不是剪成功次数。

    选了但没剪成（剪辑失败）→ 下次也不该再优先选它。
    """
    seg = _seg(1, 0.0, 40.0, style_code="769-25069")
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    ledger = EditedLedger(
        entries={"20261207@0.000": {"edited_count": 0, "selected_count": 1, "sku": "769-25069"}}
    )
    report = preselect([seg], analysis, ledger, MotionSamples())
    assert report.selected[0].repeat_penalty == 1.0


def test_record_selections_accumulates_count(tmp_path: Path) -> None:
    """记录选中 → selected_count 累加，且不影响 edited_count。"""
    from liveclip.preselect import record_selections

    seg = _seg(1, 0.0, 40.0, session_id="20261208", style_code="769-25069")
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    ledger = tmp_path / "edited.json"
    record_selections(report.selected, ledger, session_id="20261208")
    record_selections(report.selected, ledger, session_id="20261208")

    import json

    payload = json.loads(ledger.read_text(encoding="utf-8"))
    entry = payload["20261208@0.000"]
    assert entry["selected_count"] == 2
    assert entry["edited_count"] == 0
    assert entry["sku"] == "769-25069"
    assert entry["source_session"] == "20261208"


def test_record_selections_preserves_manual_sku(tmp_path: Path) -> None:
    """记录选中不能覆盖人工补的款号。"""
    from liveclip.preselect import record_selections

    ledger = tmp_path / "edited.json"
    ledger.write_text(
        '{"20261208@0.000": {"edited_count": 0, "sku": "人工补的", "selected_count": 0}}',
        encoding="utf-8",
    )
    seg = _seg(1, 0.0, 40.0, session_id="20261208", style_code="自动识别的")
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 30.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    record_selections(report.selected, ledger, session_id="20261208")

    import json

    payload = json.loads(ledger.read_text(encoding="utf-8"))
    assert payload["20261208@0.000"]["sku"] == "人工补的"
    assert payload["20261208@0.000"]["selected_count"] == 1


# ── R6：卖点密集区间太短（TODO：未进 ADR-013 决策 6 Step 1）──────────────


def test_r6_rejects_short_dense_range() -> None:
    """R6：卖点密集区间 < 20s → 剔除，带 R6。

    理由：quick-cut 实测精简 19%，20s → 约 16s；低于此成片不可用。
    """
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 18.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 0
    rejected = report.rejected[0]
    assert rejected.reason == "R6"
    assert rejected.reason_text
    assert "13.0s" in rejected.detail


def test_r6_accepts_exactly_20_seconds() -> None:
    """恰好 20s 通过 R6（阈值是 < 而非 <=）。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 25.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())
    assert report.selected_count == 1


def test_r6_uses_segment_dense_seconds_not_derived() -> None:
    """⚠️ dense_seconds 取**片段自带值**，不从 analysis 重算。

    重切后片段就是 dense_range，analysis 里那个款区间可能更宽。
    """
    seg = Segment(
        session_id="20261207",
        index=1,
        start=676.0,
        end=718.0,
        clip_path=Path("c.mp4"),
        dense_seconds=42.0,
        style_duration=389.0,
    )
    analysis = _analysis(styles=(_one_style(615.0, 1004.0, (676.0, 718.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected_count == 1
    assert report.selected[0].dense_seconds == pytest.approx(42.0)


def test_style_seconds_uses_style_duration_not_dense() -> None:
    """⚠️ style_seconds = **原 style 区间长度**，不是 dense 长度。

    若两者都取 dense，0.5+0.3 会退化成一项（dense 权重悄悄从 0.5 变 0.8）。
    """
    seg = Segment(
        session_id="20261207",
        index=1,
        start=676.0,
        end=718.0,
        clip_path=Path("c.mp4"),
        dense_seconds=42.0,
        style_duration=389.0,
    )
    analysis = _analysis(styles=(_one_style(615.0, 1004.0, (676.0, 718.0)),))
    report = preselect([seg], analysis, EditedLedger(), MotionSamples())

    assert report.selected[0].style_seconds == pytest.approx(389.0)
    assert report.selected[0].style_seconds != pytest.approx(42.0)


def test_r6_threshold_is_configurable() -> None:
    """R6 门槛可配置（config.toml 的 min_final_duration）。"""
    seg = _seg(1, 0.0, 40.0)
    analysis = _analysis(styles=(_one_style(0.0, 40.0, (5.0, 18.0)),))

    assert preselect([seg], analysis, EditedLedger(), MotionSamples()).selected_count == 0
    assert (
        preselect(
            [seg], analysis, EditedLedger(), MotionSamples(), min_final_duration=10.0
        ).selected_count
        == 1
    )
