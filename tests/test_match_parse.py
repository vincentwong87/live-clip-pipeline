"""LLM 款匹配纯解析层单测（``src/liveclip/match.py``）—— 不碰网络与 ffmpeg。

覆盖：
- ``_extract_json`` / ``_as_bool`` / ``_parse_frame_no`` / ``_normalize_label`` /
  ``sanitize_for_llm``：LLM 脏输出的归一化（错了会**静默错配款号**）
- ``parse_match_response`` / ``parse_visual_response``：三合一输出 → 款号归属 / 帧号 /
  画面语义（``cover_sec`` 退役后恒为 ``None``，只记录 ``cover_frame``）
- ``FrameMatch.to_dict`` / ``LLMUsage.to_dict`` / ``CandidateUnit.is_multicolor``
- ``_letter_label`` / ``_safe_name`` / ``_adaptive_cols`` 与空输入报错
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from liveclip.match import (
    CandidateUnit,
    Confirmed,
    FrameMatch,
    LLMUsage,
    MatchError,
    NeedsConfirm,
    VisualParse,
    _adaptive_cols,
    _as_bool,
    _extract_json,
    _letter_label,
    _normalize_label,
    _parse_frame_no,
    _safe_name,
    build_candidate_pages,
    build_frame_grid,
    frame_no_to_sec,
    parse_match_response,
    parse_visual_response,
    sanitize_for_llm,
)

CODES: dict[str, str] = {"A": "101-25B31", "B": "102-KK01", "C": "103-ZZ99"}


# ── _extract_json ───────────────────────────────────────────────────────


def test_extract_json_pure_json() -> None:
    assert _extract_json('{"置信度": "高"}') == {"置信度": "高"}


def test_extract_json_fenced_code_block() -> None:
    raw = '```json\n{"置信度": "高", "候选编号": ["A"]}\n```'
    assert _extract_json(raw) == {"置信度": "高", "候选编号": ["A"]}
    raw_no_lang = '```\n{"a": 1}\n```'
    assert _extract_json(raw_no_lang) == {"a": 1}


def test_extract_json_prose_around_json() -> None:
    raw = '分析如下：\n{"候选编号": ["A"]}\n以上，请参考。'
    assert _extract_json(raw) == {"候选编号": ["A"]}


def test_extract_json_non_object_or_broken_returns_none() -> None:
    assert _extract_json("[1, 2, 3]") is None
    assert _extract_json('"just a string"') is None
    assert _extract_json('{"a": 1') is None
    assert _extract_json("hello") is None
    assert _extract_json("") is None


# ── _as_bool ────────────────────────────────────────────────────────────


def test_as_bool_bool_and_numbers() -> None:
    assert _as_bool(True) is True
    assert _as_bool(False) is False
    assert _as_bool(0) is False
    assert _as_bool(1) is True
    assert _as_bool(2.5) is True


@pytest.mark.parametrize("raw", ["false", "FALSE", " False ", "no", "否", "无", "0", ""])
def test_as_bool_false_strings(raw: str) -> None:
    assert _as_bool(raw) is False


@pytest.mark.parametrize("raw", ["true", "yes", "是", "有", "1"])
def test_as_bool_true_strings(raw: str) -> None:
    assert _as_bool(raw) is True


def test_as_bool_unknown_non_empty_fallback_true() -> None:
    """未知非空字符串走 ``bool(text)`` 兜底 —— 不能退化成「非空即 True 的字段值」漏网。"""
    assert _as_bool("maybe") is True


# ── _parse_frame_no / frame_no_to_sec ───────────────────────────────────


def test_parse_frame_no_none_bool_and_numbers() -> None:
    assert _parse_frame_no(None) is None
    assert _parse_frame_no(True) is None
    assert _parse_frame_no(False) is None
    assert _parse_frame_no(1) == 1
    assert _parse_frame_no(3) == 3
    assert _parse_frame_no(3.9) == 3
    assert _parse_frame_no(0) is None
    assert _parse_frame_no(-1) is None


def test_parse_frame_no_text_forms() -> None:
    assert _parse_frame_no("F3") == 3
    assert _parse_frame_no("3") == 3
    assert _parse_frame_no("第3帧") == 3
    assert _parse_frame_no("  F7  ") == 7
    assert _parse_frame_no("F12") == 12
    assert _parse_frame_no("F0") is None
    assert _parse_frame_no("0") is None
    assert _parse_frame_no("abc") is None
    assert _parse_frame_no("") is None


def test_frame_no_to_sec_maps_and_clamps() -> None:
    assert frame_no_to_sec(None) is None
    assert frame_no_to_sec(1) == 0.0
    assert frame_no_to_sec(2) == 1.0
    assert frame_no_to_sec(4) == 3.0
    assert frame_no_to_sec(0) == 0.0
    assert frame_no_to_sec(-3) == 0.0


def test_frame_no_to_sec_respects_interval() -> None:
    assert frame_no_to_sec(2, interval=0.5) == 0.5
    assert frame_no_to_sec(5, interval=0.5) == 2.0
    assert frame_no_to_sec(3, interval=2.0) == 4.0


# ── _normalize_label ────────────────────────────────────────────────────


def test_normalize_label_strips_page_prefix_and_uppercases() -> None:
    assert _normalize_label("L") == "L"
    assert _normalize_label(" l ") == "L"
    assert _normalize_label("AA") == "AA"
    assert _normalize_label("第1页-L") == "L"
    assert _normalize_label("P1-L") == "L"
    assert _normalize_label("第1页L") == "L"
    assert _normalize_label("第12页") == ""
    assert _normalize_label("") == ""


# ── sanitize_for_llm（数据外传边界，spec §4.1）──────────────────────────


def test_sanitize_for_llm_strips_forbidden_fields() -> None:
    out = sanitize_for_llm("款号: 101-25B31，面料真丝")
    assert "101-25B31" not in out
    assert "款号" not in out
    assert "面料真丝" in out

    out2 = sanitize_for_llm("价格：99元、成本:30元，销量 1200 件。")
    for token in ("99元", "30元", "销量", "1200"):
        assert token not in out2

    out3 = sanitize_for_llm("账号: acctA 供应商: 某厂")
    assert "acctA" not in out3
    assert "某厂" not in out3
    assert "供应商" not in out3


def test_sanitize_for_llm_clean_text_unchanged() -> None:
    text = "真丝香云纱 圆领 短袖 黑色"
    assert sanitize_for_llm(text) == text


# ── parse_match_response / _assignment_from_payload ─────────────────────


def test_parse_match_response_confirmed_high_and_medium_confidence() -> None:
    for confidence in ("高", "中"):
        raw = json.dumps({"候选编号": ["A"], "置信度": confidence}, ensure_ascii=False)
        assignment, conf = parse_match_response(raw, CODES)
        assert assignment == Confirmed(sku="101-25B31")
        assert conf == confidence


def test_parse_match_response_low_confidence_falls_to_candidates() -> None:
    raw = json.dumps({"候选编号": ["A"], "置信度": "低"}, ensure_ascii=False)
    assignment, conf = parse_match_response(raw, CODES)
    assert assignment == NeedsConfirm(candidates=(("101-25B31", 1.0),))
    assert conf == "低"


def test_parse_match_response_multiple_candidates_scores_and_top_n() -> None:
    raw = json.dumps({"候选编号": ["A", "B", "C"], "置信度": "高"}, ensure_ascii=False)
    assignment, _conf = parse_match_response(raw, CODES)
    assert isinstance(assignment, NeedsConfirm)
    assert assignment.candidates == (
        ("101-25B31", 1.0),
        ("102-KK01", 0.5),
        ("103-ZZ99", 1.0 / 3),
    )

    truncated, _conf = parse_match_response(raw, CODES, top_candidates=1)
    assert truncated == NeedsConfirm(candidates=(("101-25B31", 1.0),))


def test_parse_match_response_dedupes_sku_and_skips_unknown_labels() -> None:
    codes = {"A": "X100", "B": "X100", "C": "Y200"}
    raw = json.dumps({"候选编号": ["A", "B", "Z", "C"], "置信度": "高"}, ensure_ascii=False)
    assignment, _conf = parse_match_response(raw, codes)
    assert isinstance(assignment, NeedsConfirm)
    assert [sku for sku, _ in assignment.candidates] == ["X100", "Y200"]
    assert assignment.candidates[0] == ("X100", 1.0)

    only_unknown = json.dumps({"候选编号": ["Z", "Q"], "置信度": "高"}, ensure_ascii=False)
    assignment2, _conf2 = parse_match_response(only_unknown, codes)
    assert assignment2 == NeedsConfirm(candidates=())


@pytest.mark.parametrize("flag", [True, "true", "是", "有", 1])
def test_parse_match_response_no_match_flag_gives_no_candidates(flag: object) -> None:
    raw = json.dumps({"候选编号": ["A"], "置信度": "高", "若无匹配": flag}, ensure_ascii=False)
    assignment, _conf = parse_match_response(raw, CODES)
    assert assignment == NeedsConfirm(candidates=())


def test_parse_match_response_empty_or_missing_labels() -> None:
    for payload in (
        {"置信度": "高"},
        {"候选编号": [], "置信度": "高"},
        {"候选编号": ["  "], "置信度": "高"},
    ):
        assignment, conf = parse_match_response(json.dumps(payload, ensure_ascii=False), CODES)
        assert assignment == NeedsConfirm(candidates=())
        assert conf == "高"


def test_parse_match_response_string_candidate_and_page_prefix() -> None:
    raw = json.dumps({"候选编号": "第2页-B", "置信度": "高"}, ensure_ascii=False)
    assignment, _conf = parse_match_response(raw, CODES)
    assert assignment == Confirmed(sku="102-KK01")

    raw2 = json.dumps({"候选编号": ["第1页-A"], "置信度": "高"}, ensure_ascii=False)
    assignment2, _conf2 = parse_match_response(raw2, CODES)
    assert assignment2 == Confirmed(sku="101-25B31")


def test_parse_match_response_invalid_json_raises() -> None:
    with pytest.raises(MatchError, match="无法解析为 JSON"):
        parse_match_response("not json at all", CODES)
    with pytest.raises(MatchError, match="无法解析为 JSON"):
        parse_match_response("", CODES)


# ── parse_visual_response ───────────────────────────────────────────────


def test_parse_visual_response_full_payload() -> None:
    payload = {
        "selected_frames": ["F1", "F3", "F3", "bad", "F0", "F5"],
        "视频中商品描述": "  黑色真丝上衣  ",
        "cover_frame": "F3",
        "cover_desc": " 主体居中 ",
        "候选编号": ["A"],
        "置信度": "高",
        "理由": " 图A 门襟 ↔ 图B 门襟 ",
        "若无匹配": False,
    }
    parsed = parse_visual_response(json.dumps(payload, ensure_ascii=False), CODES)
    assert isinstance(parsed, VisualParse)
    assert parsed.assignment == Confirmed(sku="101-25B31")
    assert parsed.confidence == "高"
    assert parsed.reason == "图A 门襟 ↔ 图B 门襟"
    assert parsed.video_description == "黑色真丝上衣"
    assert parsed.selected_frames == (1, 3, 5)
    assert parsed.cover_frame == 3
    assert parsed.cover_sec is None
    assert parsed.cover_desc == "主体居中"
    assert parsed.no_match is False


def test_parse_visual_response_scalar_frames_and_defaults() -> None:
    base = {"候选编号": "A", "置信度": "高"}
    parsed = parse_visual_response(
        json.dumps({**base, "selected_frames": "F2"}, ensure_ascii=False), CODES
    )
    assert parsed.selected_frames == (2,)
    assert parsed.cover_frame is None
    assert parsed.cover_sec is None
    assert parsed.reason == ""
    assert parsed.video_description == ""
    assert parsed.cover_desc == ""
    assert parsed.no_match is False

    parsed_int = parse_visual_response(
        json.dumps({**base, "selected_frames": 4}, ensure_ascii=False), CODES
    )
    assert parsed_int.selected_frames == (4,)

    parsed_none = parse_visual_response(
        json.dumps({**base, "selected_frames": None}, ensure_ascii=False), CODES
    )
    assert parsed_none.selected_frames == ()


def test_parse_visual_response_cover_sec_stays_none_regardless_of_interval() -> None:
    """任务九C：``cover_frame`` 只记录不换算秒 —— 任何 interval 下 ``cover_sec`` 都是 None。"""
    payload = {"cover_frame": "F9", "selected_frames": [], "候选编号": ["A"], "置信度": "高"}
    for interval in (1.0, 0.5, 2.0):
        parsed = parse_visual_response(
            json.dumps(payload, ensure_ascii=False), CODES, frame_interval=interval
        )
        assert parsed.cover_frame == 9
        assert parsed.cover_sec is None


def test_parse_visual_response_invalid_json_raises() -> None:
    with pytest.raises(MatchError, match="无法解析为 JSON"):
        parse_visual_response("no json here", CODES)


# ── FrameMatch.to_dict / LLMUsage.to_dict / CandidateUnit ───────────────


def test_frame_match_to_dict_confirmed_branch() -> None:
    fm = FrameMatch(
        sec=12.34567,
        assignment=Confirmed(sku="101-25B31"),
        confidence="高",
        raw_output="raw-output",
        reason="证据链",
        video_description="黑色真丝上衣",
        selected_frames=(1, 3),
        cover_frame=3,
        cover_sec=None,
        cover_desc="主体居中",
        no_match=False,
        usage=None,
    )
    d = fm.to_dict()
    assert d["sec"] == 12.346
    assert d["assignment"] == {"status": "confirmed", "sku": "101-25B31"}
    assert d["confidence"] == "高"
    assert d["reason"] == "证据链"
    assert d["video_description"] == "黑色真丝上衣"
    assert d["selected_frames"] == [1, 3]
    assert d["cover_frame"] == 3
    assert d["cover_sec"] is None
    assert d["cover_desc"] == "主体居中"
    assert d["no_match"] is False
    assert d["usage"] is None
    assert d["raw_output"] == "raw-output"


def test_frame_match_to_dict_needs_confirm_branch_and_truncates_raw() -> None:
    usage = LLMUsage(
        input_tokens=100,
        output_tokens=50,
        reasoning_tokens=20,
        cached_tokens=5,
        total_tokens=150,
        finish_reason="stop",
    )
    fm = FrameMatch(
        sec=0.0,
        assignment=NeedsConfirm(candidates=(("A1", 1.0), ("B2", 0.5))),
        confidence="低",
        raw_output="x" * 2500,
        usage=usage,
    )
    d = fm.to_dict()
    assert d["assignment"] == {
        "status": "needs_confirm",
        "candidates": [{"sku": "A1", "score": 1.0}, {"sku": "B2", "score": 0.5}],
    }
    assert len(str(d["raw_output"])) == 2000
    assert d["usage"] == usage.to_dict()


def test_llm_usage_to_dict() -> None:
    usage = LLMUsage(
        input_tokens=10,
        output_tokens=20,
        reasoning_tokens=5,
        cached_tokens=3,
        total_tokens=30,
        finish_reason="length",
    )
    assert usage.to_dict() == {
        "input_tokens": 10,
        "output_tokens": 20,
        "reasoning_tokens": 5,
        "cached_tokens": 3,
        "total_tokens": 30,
        "finish_reason": "length",
        "reasoning_included_in_output": True,
    }


def test_candidate_unit_is_multicolor() -> None:
    single = CandidateUnit(sku="S1", images=(Path("a.jpg"),))
    multi = CandidateUnit(sku="S2", images=(Path("a.jpg"), Path("b.jpg")))
    assert single.is_multicolor is False
    assert multi.is_multicolor is True


# ── 拼图辅助纯函数（不触发 ffmpeg）──────────────────────────────────────


def test_letter_label_sequence() -> None:
    assert [_letter_label(i) for i in (0, 1, 25)] == ["A", "B", "Z"]
    assert _letter_label(26) == "AA"
    assert _letter_label(27) == "AB"
    assert _letter_label(51) == "AZ"
    assert _letter_label(52) == "BA"


def test_safe_name_replaces_path_unsafe_chars() -> None:
    assert _safe_name("101-25B31") == "101-25B31"
    assert _safe_name("a/b:c d") == "a_b_c_d"


def test_adaptive_cols_tiers() -> None:
    assert [_adaptive_cols(n) for n in (1, 9)] == [3, 3]
    assert [_adaptive_cols(n) for n in (10, 36)] == [6, 6]
    assert [_adaptive_cols(n) for n in (37, 200)] == [8, 8]


def test_empty_inputs_raise_match_error(tmp_path: Path) -> None:
    with pytest.raises(MatchError, match="帧列表为空"):
        build_frame_grid([], tmp_path / "frames.jpg")
    with pytest.raises(MatchError, match="候选列表为空"):
        build_candidate_pages([], tmp_path)
