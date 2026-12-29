"""文案生成 2.18 / 2.1 收尾单测（``src/liveclip/copy.py``）。

覆盖：
- ``fallback_title_from_selling_points``：前 N 词「·」连接、去重/去分隔符、总长 ≤40 字截断、空/单元素
- ``fallback_copy_for_group``：title 用兜底、hashtags 用固定格（不含特有词）、description/specific_tag 为空
- ``load_trim_report_rows``：正常读 rows（只留 dict 行）；缺失/损坏/非 dict 根/rows 非 list → ``[]``
- ``check_style_copy``：第一道边界按素材句范围——basis 横跨组边界但落在素材句内通过；
  落在两句空隙失败（防编造）；素材句为空回落组区间，越出组区间失败
"""

from __future__ import annotations

import json
from pathlib import Path

from liveclip.copy import (
    BasisRef,
    MaterialSentence,
    StyleCopy,
    StyleMaterial,
    TermFix,
    apply_term_fixes,
    check_style_copy,
    fallback_copy_for_group,
    fallback_title_from_selling_points,
    load_trim_report_rows,
)
from liveclip.core.config import SubCopyConfig
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.glossary import Glossary
from liveclip.match import LLMUsage
from liveclip.steps import subcopy

REPO_ROOT = Path(__file__).resolve().parents[1]

# ── fallback_title_from_selling_points ───────────────────────────────────


def test_copy_fallback_title_from_selling_points_joins_top_terms() -> None:
    assert (
        fallback_title_from_selling_points(["真丝", "盘扣", "香云纱", "多余"]) == "真丝·盘扣·香云纱"
    )
    assert fallback_title_from_selling_points(["真丝", "盘扣", "做工"], max_terms=2) == "真丝·盘扣"


def test_copy_fallback_title_from_selling_points_dedupes_and_strips_dots() -> None:
    assert (
        fallback_title_from_selling_points(["真丝", "真丝", "·", " ", "真丝·", "盘扣"])
        == "真丝·盘扣"
    )
    # 已被更长已选词包含的短词跳过
    assert (
        fallback_title_from_selling_points(["原始的底稿的花型", "花型", "做工"])
        == "原始的底稿的花型·做工"
    )


def test_copy_fallback_title_from_selling_points_truncates_to_max_chars() -> None:
    # 第二词拼上后超 40 字 ⇒ 停在第一词（总长 ≤40）
    assert fallback_title_from_selling_points(["甲" * 25, "乙" * 25]) == "甲" * 25
    # 第一词本身就超 40 字 ⇒ 硬截断到 40 字
    assert fallback_title_from_selling_points(["甲" * 45]) == "甲" * 40
    assert len(fallback_title_from_selling_points(["甲" * 45])) == 40
    # 自定义上限：两个词恰好 9 字，第三词放不下 ⇒ 只保留前两词
    assert (
        fallback_title_from_selling_points(["甲乙丙丁", "戊己庚辛", "壬癸子丑"], max_chars=9)
        == "甲乙丙丁·戊己庚辛"
    )


def test_copy_fallback_title_from_selling_points_empty_and_single() -> None:
    assert fallback_title_from_selling_points([]) == ""
    assert fallback_title_from_selling_points(["", " ", "·"]) == ""
    assert fallback_title_from_selling_points(["真丝"]) == "真丝"
    assert fallback_title_from_selling_points(["真丝"], max_chars=0) == ""


# ── fallback_copy_for_group ──────────────────────────────────────────────


def test_copy_fallback_copy_for_group_uses_title_and_fixed_hashtags() -> None:
    rows = [
        {"group": 1, "selling_points_hit": ["别的词"]},
        {"group": 2, "selling_points_hit": ["真丝", "盘扣", "香云纱", "多余"]},
    ]
    out = fallback_copy_for_group(2, rows, ["香云纱", "新中式"])
    assert out == {
        "style_index": 2,
        "title": "真丝·盘扣·香云纱",
        "description": "",
        "hashtags": ["香云纱", "新中式"],
        "specific_tag": "",
        "basis": [],
    }


def test_copy_fallback_copy_for_group_missing_row_leaves_title_empty() -> None:
    rows = [{"group": 1, "selling_points_hit": ["真丝"]}]
    out = fallback_copy_for_group(9, rows, ["香云纱"])
    assert out == {
        "style_index": 9,
        "title": "",
        "description": "",
        "hashtags": ["香云纱"],
        "specific_tag": "",
        "basis": [],
    }


# ── load_trim_report_rows ────────────────────────────────────────────────


def test_copy_load_trim_report_rows_reads_dict_rows_only(tmp_path: Path) -> None:
    payload = {
        "rows": [
            {"group": 1, "status": "ok"},
            "junk",
            {"group": 2, "status": "ok"},
            42,
        ]
    }
    (tmp_path / "trim_report.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    assert load_trim_report_rows(tmp_path) == [
        {"group": 1, "status": "ok"},
        {"group": 2, "status": "ok"},
    ]


def test_copy_load_trim_report_rows_missing_or_corrupt_returns_empty(tmp_path: Path) -> None:
    assert load_trim_report_rows(tmp_path / "missing") == []

    corrupt = tmp_path / "corrupt"
    corrupt.mkdir()
    (corrupt / "trim_report.json").write_text("{broken", encoding="utf-8")
    assert load_trim_report_rows(corrupt) == []

    bad_root = tmp_path / "bad_root"
    bad_root.mkdir()
    (bad_root / "trim_report.json").write_text("[]", encoding="utf-8")
    assert load_trim_report_rows(bad_root) == []

    bad_rows = tmp_path / "bad_rows"
    bad_rows.mkdir()
    (bad_rows / "trim_report.json").write_text('{"rows": {}}', encoding="utf-8")
    assert load_trim_report_rows(bad_rows) == []


# ── check_style_copy：basis 按句吸附 ─────────────────────────────────────


def _style_copy(*, start: float, end: float, claim: str = "真丝面料") -> StyleCopy:
    return StyleCopy(
        style_index=1,
        title="香云纱真丝上衣",
        description="",
        hashtags=("香云纱",),
        specific_tag="",
        basis=(BasisRef(start=start, end=end, claim=claim),),
    )


def _style_material(
    *, sentences: tuple[MaterialSentence, ...], start: float = 790.0, end: float = 868.0
) -> StyleMaterial:
    return StyleMaterial(
        style_index=1,
        segment_id=1,
        start=start,
        end=end,
        selling_points=("真丝",),
        sentences=sentences,
    )


def test_copy_check_style_copy_accepts_basis_spanning_group_boundary() -> None:
    """basis 786–801 横跨组边界（组 790–868），但落在素材句范围内 ⇒ 通过。"""
    material = _style_material(
        sentences=(
            MaterialSentence(start=786.0, end=801.0, text="真丝面料"),
            MaterialSentence(start=810.0, end=820.0, text="做工"),
        )
    )
    item = _style_copy(start=786.0, end=801.0)
    assert check_style_copy(item, material, hashtag_base=("香云纱",)) == (True, "")


def test_copy_check_style_copy_rejects_basis_in_gap_between_sentences() -> None:
    """basis 805–808 落在两句素材空隙（786–801 / 810–820）⇒ 失败（防编造红线）。"""
    material = _style_material(
        sentences=(
            MaterialSentence(start=786.0, end=801.0, text="真丝面料"),
            MaterialSentence(start=810.0, end=820.0, text="做工"),
        )
    )
    item = _style_copy(start=805.0, end=808.0)
    assert check_style_copy(item, material, hashtag_base=("香云纱",)) == (
        False,
        "basis 时间 805-808s 在素材里找不到对应句（不许编区间）",
    )


def test_copy_check_style_copy_empty_sentences_falls_back_to_group_range() -> None:
    """素材句表为空 ⇒ 第一道边界回落组区间 790–868；basis 越出组区间 ⇒ 失败。"""
    material = _style_material(sentences=(), start=790.0, end=868.0)
    item = _style_copy(start=780.0, end=795.0)
    assert check_style_copy(item, material, hashtag_base=("香云纱",)) == (
        False,
        "basis 时间 780-795s 不在组区间 790-868s 内",
    )


# ── apply_term_fixes：词表层多字段纠错 + 留痕 ─────────────────────────────


def test_apply_term_fixes_corrects_fields_and_records_traces() -> None:
    glossary = Glossary(
        terms={
            "高支棉": ("高支棉", "高织棉"),
            "四经绞罗": ("四经绞罗", "四经角罗"),
        }
    )
    fields = {
        "title": "高织棉上衣，高织棉面料",
        "description": "四经角罗工艺",
        "hashtag": "净色",
    }
    out, fixes = apply_term_fixes(fields, glossary)
    assert out == {
        "title": "高支棉上衣，高支棉面料",
        "description": "四经绞罗工艺",
        "hashtag": "净色",
    }
    assert fixes == (
        TermFix(field="title", wrong="高织棉", right="高支棉", count=2),
        TermFix(field="description", wrong="四经角罗", right="四经绞罗", count=1),
    )
    assert apply_term_fixes({}, glossary) == ({}, ())


# ── subcopy 接线：basis[i].claim 的 ASR 错字被纠错并回写 ─────────────────


def test_subcopy_corrects_asr_typo_in_basis_claim(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, session_id="s1")
    ws.segments.mkdir(parents=True, exist_ok=True)
    (ws.segments / "plan.json").write_text(
        json.dumps({"ledger": {"segments": [{"start": 0.0, "end": 100.0}]}}),
        encoding="utf-8",
    )
    (ws.segments / "analysis_llm.json").write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "segment_id": 1,
                        "dense_ranges": [
                            {
                                "start": 0.0,
                                "end": 10.0,
                                "selling_points": ["高支棉", "桑蚕丝", "亚麻"],
                            }
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (ws.segments / "transcript.json").write_text(
        json.dumps(
            {"sentences": [{"start": 0.0, "end": 10.0, "text": "这件衣服是高织棉做的"}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    raw = json.dumps(
        [
            {
                "style_index": 0,
                "title": "高织棉亚麻上衣",
                "description": "香云纱质感",
                "specific_tag": "",
                "basis": [{"start": 0.0, "end": 10.0, "claim": "主播说这是高织棉面料"}],
            }
        ],
        ensure_ascii=False,
    )

    def fake_client(_prompt: str) -> tuple[str, LLMUsage]:
        return raw, LLMUsage(
            input_tokens=10, output_tokens=5, total_tokens=15, finish_reason="stop"
        )

    cfg = SubCopyConfig(
        glossary_path=str(REPO_ROOT / "docs" / "standards" / "005-fabric-glossary.md"),
        max_retry=0,
        resume=False,
    )
    outcome = subcopy.run(
        ws,
        cfg,
        ReportWriter(run_id="t", stage="subcopy"),
        client=fake_client,
    )
    assert outcome.exit_code == 0

    rows = json.loads((ws.segments / "copy.json").read_text(encoding="utf-8"))
    assert len(rows) == 1
    row = rows[0]
    assert row["basis"][0]["claim"] == "主播说这是高支棉面料"
    assert row["title"] == "高支棉亚麻上衣"
    fields = {(f["field"], f["wrong"], f["right"], f["count"]) for f in row["term_fixes"]}
    assert ("basis[0].claim", "高织棉", "高支棉", 1) in fields
    assert ("title", "高织棉", "高支棉", 1) in fields
