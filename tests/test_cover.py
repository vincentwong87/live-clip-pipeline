"""2.0 封面单测（``cover.py``）—— 品类四档 + 套装 + 分层判据 + 字段归属 + 时间轴。

**不调真实 LLM / 不调开拍** —— LLM 调用一律 monkeypatch；媒体探测/抽帧在需要处打桩。

覆盖：
- ``fields_for_category``：上装 8 / 连体 10 / 下装 7 / 套装 11；非法品类 ⇒ ``CoverError``
- ``_normalize_category``：认四档；未知/空 ⇒ 空串（不抛）
- ``infer_category_hint``：只取首句；hint 优先级（套装/连体/下装/上装）
- ``extract_visual_attrs``：字段归属校验（下装输出 sleeve ⇒ 标 issues 并忽略）、
  category 空 ⇒ 上装兜底 + 标异常
- ``build_cover_prompt_from_attrs``：下装/上装/套装字段裁剪 + 套装呈现要求 + 空 category 兜底
- 套装字段口径覆盖（``_CATEGORY_FIELD_DESC_OVERRIDES["套装"]``）
- ``locate_torso_frame``：分层判据 prompt / 返回 ``(frame, frame_type)`` / 无合格帧 ``(None, None)``
- ``pick_frame``：只认成片时间轴的 ``cover_sec``（不接受 ``cover_frame``）
- ``resolve_cover_reference``：含 ``/`` 款号经 ``index.json`` 解析；普通/不存在 sku 行为
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from liveclip.cover import (
    _CATEGORY_FIELD_DESC_OVERRIDES,
    TORSO_FRAME_PROMPT,
    TORSO_FRAME_TYPES,
    CoverError,
    VisualAttrs,
    _normalize_category,
    build_cover_prompt_from_attrs,
    build_vision_prompt,
    extract_visual_attrs,
    field_description,
    fields_for_category,
    infer_category_hint,
    locate_torso_frame,
    pick_frame,
    resolve_cover_reference,
)

TITLE = "香云纱立领上衣"
SUBTITLE = "盘扣手工提花"


# ── 品类四档 ─────────────────────────────────────────────────────────────


def test_fields_for_category_counts() -> None:
    assert len(fields_for_category("上装")) == 8
    assert len(fields_for_category("连体")) == 10
    assert len(fields_for_category("下装")) == 7
    assert len(fields_for_category("套装")) == 11


def test_fields_for_category_composition() -> None:
    upper = fields_for_category("上装")
    lower = fields_for_category("下装")
    one_piece = fields_for_category("连体")
    set_fields = fields_for_category("套装")

    assert "collar" in upper and "leg" not in upper
    assert "length" in one_piece and "waist" in one_piece and "leg" not in one_piece
    assert "length" in lower and "leg" in lower and "collar" not in lower
    # 套装 = 上装 ∧ 下装 的字段并集（11 个）
    assert set(set_fields) == set(upper) | set(lower)


def test_fields_for_category_invalid_raises() -> None:
    with pytest.raises(CoverError, match="非法"):
        fields_for_category("外套")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("上装", "上装"),
        ("连体", "连体"),
        ("下装", "下装"),
        ("套装", "套装"),
        ("  下装  ", "下装"),
        ("", ""),
        ("   ", ""),
        ("外套", ""),
        ("上装/连体", ""),
    ],
)
def test_normalize_category(raw: str, expected: str) -> None:
    assert _normalize_category(raw) == expected


def test_normalize_category_none_returns_empty() -> None:
    assert _normalize_category(None) == ""


# ── infer_category_hint ─────────────────────────────────────────────────


def test_infer_category_hint_only_reads_first_sentence() -> None:
    """首句是上衣 ⇒ 上装；后文提到「连衣裙」不得误判连体（group17 实测坑）。"""
    text = "香云纱上衣做工精致，袖口有盘扣。模特还配了一条黑色连衣裙很好看。"
    assert infer_category_hint(text) == "上装"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("上衣+长裤套装", "套装"),
        ("上衣加半裙", "套装"),
        ("旗袍+外套", "连体"),
        ("连衣裙加外套", "连体"),
        ("香云纱裤", "下装"),
        ("衬衫", "上装"),
    ],
)
def test_infer_category_hint_priority(text: str, expected: str) -> None:
    assert infer_category_hint(text) == expected


def test_infer_category_hint_empty_returns_empty() -> None:
    assert infer_category_hint("") == ""
    assert infer_category_hint("   ") == ""


# ── extract_visual_attrs：字段归属校验 ──────────────────────────────────


def _fake_images(tmp_path: Path) -> tuple[Path, Path]:
    product = tmp_path / "product.jpg"
    torso = tmp_path / "torso.jpg"
    product.write_bytes(b"fake-product")
    torso.write_bytes(b"fake-torso")
    return product, torso


def _patch_llm(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    def fake_llm(parts: list[dict[str, Any]], **kwargs: object) -> tuple[str, None]:
        del parts, kwargs
        return raw, None

    monkeypatch.setattr("liveclip.match.call_llm_with_usage", fake_llm)


def test_extract_visual_attrs_flags_and_ignores_foreign_field(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """自判 category=下装 却返回 sleeve ⇒ 标 category_issues 且忽略该字段。"""
    product, torso = _fake_images(tmp_path)
    raw = json.dumps(
        {
            "category": "下装",
            "color": "藏青",
            "silhouette": "A字摆",
            "fabric_texture": "提花",
            "hem": "平直",
            "length": "脚踝",
            "waist": "高腰",
            "leg": "A字阔腿",
            "sleeve": "长袖",
        },
        ensure_ascii=False,
    )
    _patch_llm(monkeypatch, raw)

    attrs = extract_visual_attrs(product, torso)
    assert attrs.category == "下装"
    assert set(attrs.values) == set(fields_for_category("下装"))
    assert "sleeve" not in attrs.values
    assert attrs.values["color"] == "藏青"
    assert any("sleeve" in issue for issue in attrs.category_issues)


def test_extract_visual_attrs_unknown_category_falls_back_to_upper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """category 空/非法 ⇒ 不抛，按上装 8 字段兜底 + category_issues 标异常。"""
    product, torso = _fake_images(tmp_path)
    raw = json.dumps(
        {
            "category": "外套",
            "color": "白色",
            "silhouette": "收腰",
            "fabric_texture": "提花",
            "hem": "平直",
            "collar": "立领",
            "placket": "偏襟",
            "sleeve": "长袖",
            "fastening": "盘扣",
        },
        ensure_ascii=False,
    )
    _patch_llm(monkeypatch, raw)

    attrs = extract_visual_attrs(product, torso)
    assert attrs.category == ""
    assert set(attrs.values) == set(fields_for_category("上装"))
    assert attrs.category_issues
    assert any("未识别" in issue for issue in attrs.category_issues)


# ── build_cover_prompt_from_attrs：按品类裁剪 ───────────────────────────


def _attrs_for(category: str) -> dict[str, str]:
    del category
    return {
        "color": "藏青",
        "silhouette": "收腰A字摆",
        "fabric_texture": "提花",
        "hem": "平直",
        "collar": "立领",
        "placket": "偏襟",
        "sleeve": "长袖",
        "fastening": "盘扣",
        "length": "脚踝",
        "waist": "高腰",
        "leg": "A字阔腿",
    }


def test_cover_prompt_lower_has_no_upper_fields() -> None:
    prompt = build_cover_prompt_from_attrs(_attrs_for("下装"), TITLE, SUBTITLE, category="下装")
    for line in ("长度：", "腰型/腰线：", "裤腿/裙摆廓形："):
        assert line in prompt
    for line in ("领型：", "门襟（本款核心设计点）", "袖子：", "闭合方式："):
        assert line not in prompt


def test_cover_prompt_upper_has_no_lower_fields() -> None:
    prompt = build_cover_prompt_from_attrs(_attrs_for("上装"), TITLE, SUBTITLE, category="上装")
    for line in ("领型：", "门襟（本款核心设计点）", "袖子：", "闭合方式："):
        assert line in prompt
    for line in ("长度：", "腰型/腰线：", "裤腿/裙摆廓形："):
        assert line not in prompt


def test_cover_prompt_set_has_all_fields_and_full_outfit_requirement() -> None:
    prompt = build_cover_prompt_from_attrs(_attrs_for("套装"), TITLE, SUBTITLE, category="套装")
    assert len(fields_for_category("套装")) == 11
    for line in (
        "颜色：",
        "廓形/版型（本款核心设计点）：",
        "面料质感：",
        "下摆/裙摆/裤脚：",
        "领型：",
        "门襟（本款核心设计点）：",
        "袖子：",
        "闭合方式：",
        "长度：",
        "腰型/腰线：",
        "裤腿/裙摆廓形：",
    ):
        assert line in prompt
    assert "完整一套" in prompt
    assert "不能只画半身" in prompt


def test_cover_prompt_empty_category_falls_back_to_upper() -> None:
    attrs = _attrs_for("上装")
    prompt = build_cover_prompt_from_attrs(attrs, TITLE, SUBTITLE, category="")
    expected = build_cover_prompt_from_attrs(attrs, TITLE, SUBTITLE, category="上装")
    assert prompt == expected
    assert "领型：" in prompt


def test_cover_prompt_reads_category_from_visual_attrs() -> None:
    attrs = VisualAttrs(_attrs_for("下装"), category="下装")
    prompt = build_cover_prompt_from_attrs(attrs, TITLE, SUBTITLE)
    assert "领型：" not in prompt
    assert "裤腿/裙摆廓形：" in prompt


# ── 套装字段口径覆盖 ────────────────────────────────────────────────────


def test_set_field_description_overrides() -> None:
    overrides = _CATEGORY_FIELD_DESC_OVERRIDES["套装"]
    assert set(overrides) == {"color", "silhouette", "hem"}
    assert "两件主色" in overrides["color"]
    assert "上衣色" in overrides["color"] and "下装色" in overrides["color"]
    assert "分开写" in overrides["color"]
    assert "整套整体廓形" in overrides["silhouette"]
    assert "上衣下摆" in overrides["hem"]
    assert "裤脚/裙摆" in overrides["hem"]
    assert field_description("color", "套装") == overrides["color"]


# ── build_vision_prompt（品类 hint 软提示）─────────────────────────────


def test_build_vision_prompt_applies_hint_only_when_valid() -> None:
    with_hint = build_vision_prompt("人台", category_hint="下装")
    assert "品类预判 hint" in with_hint
    assert "下装" in with_hint
    without_hint = build_vision_prompt("人台", category_hint="乱写")
    assert "品类预判 hint" not in without_hint


# ── locate_torso_frame ──────────────────────────────────────────────────


def test_torso_prompt_documents_boundary_criteria() -> None:
    """边界口径：手扶衣架/捏边角、背景有其它衣物不算排除（写在 prompt 里）。"""
    assert "不算排除" in TORSO_FRAME_PROMPT
    assert "扶着衣架" in TORSO_FRAME_PROMPT
    assert "捏住袖口/下摆一角" in TORSO_FRAME_PROMPT
    assert "背景里有别的衣服" in TORSO_FRAME_PROMPT
    assert "不得选" in TORSO_FRAME_PROMPT
    assert TORSO_FRAME_TYPES == ("人台", "挂拍", "展开", "其他")


def _patch_media(monkeypatch: pytest.MonkeyPatch, *, duration: float = 10.0) -> None:
    def fake_probe(clip: Path) -> SimpleNamespace:
        del clip
        return SimpleNamespace(duration_seconds=duration)

    def fake_ffmpeg(args: list[str], **kwargs: object) -> None:
        del kwargs
        Path(args[-1]).write_bytes(b"fake")

    monkeypatch.setattr("liveclip.cover.probe", fake_probe)
    monkeypatch.setattr("liveclip.cover.run_ffmpeg", fake_ffmpeg)


def test_locate_torso_frame_manual_mode_returns_frame_and_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_media(monkeypatch)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    frame, frame_type = locate_torso_frame(clip, tmp_path / "work", mode="manual", cover_sec=2.5)
    assert frame is not None and frame.exists()
    assert frame == tmp_path / "work" / "torso_frames" / "manual_2.500.jpg"
    assert frame_type == "人台"


def test_locate_torso_frame_manual_requires_cover_sec(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_media(monkeypatch)
    with pytest.raises(CoverError, match="manual"):
        locate_torso_frame(tmp_path / "clip.mp4", tmp_path / "work", mode="manual")


def test_locate_torso_frame_manual_out_of_range_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_media(monkeypatch, duration=10.0)
    with pytest.raises(CoverError, match="越界"):
        locate_torso_frame(tmp_path / "clip.mp4", tmp_path / "work", mode="manual", cover_sec=12.0)


def test_locate_torso_frame_invalid_mode_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_media(monkeypatch)
    with pytest.raises(CoverError, match="非法"):
        locate_torso_frame(tmp_path / "clip.mp4", tmp_path / "work", mode="auto")


def _patch_llm_pick(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    def fake_grid(frame_paths: list[Path], out: Path, **kwargs: object) -> Path:
        del frame_paths, kwargs
        out.write_bytes(b"grid")
        return out

    def fake_llm(parts: list[dict[str, Any]], **kwargs: object) -> tuple[str, None]:
        del parts, kwargs
        return raw, None

    monkeypatch.setattr("liveclip.match.build_frame_grid", fake_grid)
    monkeypatch.setattr("liveclip.match.call_llm_with_usage", fake_llm)


def test_locate_torso_frame_llm_none_returns_none_pair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_media(monkeypatch)
    _patch_llm_pick(monkeypatch, "NONE")
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    result = locate_torso_frame(clip, tmp_path / "work", mode="llm", frame_count=3)
    assert result == (None, None)


def test_locate_torso_frame_llm_returns_selected_frame_and_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_media(monkeypatch)
    _patch_llm_pick(monkeypatch, "F2|挂拍")
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    frame, frame_type = locate_torso_frame(clip, tmp_path / "work", mode="llm", frame_count=3)
    assert frame is not None
    assert frame.name == "f_002.jpg"
    assert frame_type == "挂拍"


def test_locate_torso_frame_llm_missing_type_defaults_to_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_media(monkeypatch)
    _patch_llm_pick(monkeypatch, "第2帧")
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    frame, frame_type = locate_torso_frame(clip, tmp_path / "work", mode="llm", frame_count=3)
    assert frame is not None
    assert frame.name == "f_002.jpg"
    assert frame_type == "其他"


# ── pick_frame：成片时间轴 cover_sec（cover_frame 已退役）────────────────


def test_pick_frame_signature_has_cover_sec_not_cover_frame() -> None:
    params = inspect.signature(pick_frame).parameters
    assert "cover_sec" in params
    assert "cover_frame" not in params


def test_pick_frame_requires_cover_sec(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_media(monkeypatch, duration=10.0)
    with pytest.raises(CoverError, match="cover_sec"):
        pick_frame(tmp_path / "v.mp4", tmp_path / "out.jpg", cover_sec=None)


def test_pick_frame_out_of_range_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_media(monkeypatch, duration=10.0)
    with pytest.raises(CoverError, match="越界"):
        pick_frame(tmp_path / "v.mp4", tmp_path / "out.jpg", cover_sec=11.0)


def test_pick_frame_extracts_frame_at_cover_sec(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_media(monkeypatch, duration=10.0)
    out = tmp_path / "nested" / "out.jpg"
    result = pick_frame(tmp_path / "v.mp4", out, cover_sec=3.0)
    assert result == out
    assert out.exists()


# ── resolve_cover_reference ─────────────────────────────────────────────


def test_resolve_cover_reference_slash_sku_uses_index(tmp_path: Path) -> None:
    image = tmp_path / "101-ZLC26506_ZLC26505.jpg"
    image.write_bytes(b"x")
    (tmp_path / "index.json").write_text(
        json.dumps([{"sku": "101-ZLC26506/ZLC26505", "file": "101-ZLC26506_ZLC26505.jpg"}]),
        encoding="utf-8",
    )
    resolved = resolve_cover_reference("101-ZLC26506/ZLC26505", gallery_dir=tmp_path)
    assert resolved == image


def test_resolve_cover_reference_plain_sku(tmp_path: Path) -> None:
    image = tmp_path / "101-25B31.jpg"
    image.write_bytes(b"x")
    assert resolve_cover_reference("101-25B31", gallery_dir=tmp_path) == image


def test_resolve_cover_reference_missing_sku_returns_none(tmp_path: Path) -> None:
    assert resolve_cover_reference("NOPE-001", gallery_dir=tmp_path) is None
    assert resolve_cover_reference("", gallery_dir=tmp_path) is None


# ── run_cover._matched_skus：款号回绑口径（与 run_package 同口径）───────────


def _load_run_cover() -> Any:
    path = Path(__file__).resolve().parents[1] / "scripts" / "run_cover.py"
    spec = importlib.util.spec_from_file_location("liveclip_test_cover_script_run_cover", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_RUN_COVER = _load_run_cover()


def _write_cover_match_result(
    recut: Path, *, groups: list[dict[str, Any]], dropped: tuple[int, ...] = ()
) -> None:
    match_dir = recut / "match"
    match_dir.mkdir(parents=True, exist_ok=True)
    kept = [
        {"group_id": int(row["group_id"])} for row in groups if int(row["group_id"]) not in dropped
    ]
    payload = {
        "groups": groups,
        "dedup": {"kept": kept, "dropped": [{"group_id": gid} for gid in dropped]},
    }
    (match_dir / "match_result.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def test_run_cover_matched_skus_confirmed_and_out_of_library(tmp_path: Path) -> None:
    recut = tmp_path / "recut" / "s1"
    _write_cover_match_result(
        recut,
        groups=[
            {"group_id": 1, "assignment": {"status": "confirmed", "sku": "A100"}},
            {"group_id": 2, "assignment": {"status": "out_of_library", "sku": "待确认"}},
        ],
    )
    assert _RUN_COVER._matched_skus(recut) == {1: "A100", 2: "待确认"}


def test_run_cover_matched_skus_skips_manual_pending_and_needs_confirm(
    tmp_path: Path,
) -> None:
    recut = tmp_path / "recut" / "s1"
    _write_cover_match_result(
        recut,
        groups=[
            {"group_id": 1, "assignment": {"status": "confirmed", "sku": "A100"}},
            {"group_id": 2, "assignment": {"status": "manual_pending", "sku": ""}},
            {"group_id": 3, "assignment": {"status": "needs_confirm", "sku": "A100"}},
            {"group_id": 4, "assignment": {"status": "confirmed", "sku": "  "}},
        ],
    )
    assert _RUN_COVER._matched_skus(recut) == {1: "A100"}


def test_run_cover_matched_skus_excludes_dedup_dropped(tmp_path: Path) -> None:
    recut = tmp_path / "recut" / "s1"
    _write_cover_match_result(
        recut,
        groups=[
            {"group_id": 1, "assignment": {"status": "confirmed", "sku": "A100"}},
            {"group_id": 2, "assignment": {"status": "out_of_library", "sku": "待确认"}},
            {"group_id": 3, "assignment": {"status": "confirmed", "sku": "B200"}},
        ],
        dropped=(2, 3),
    )
    assert _RUN_COVER._matched_skus(recut) == {1: "A100"}


def test_run_cover_matched_skus_missing_or_corrupt_returns_empty(tmp_path: Path) -> None:
    recut = tmp_path / "recut" / "s1"
    assert _RUN_COVER._matched_skus(recut) == {}
    match_dir = recut / "match"
    match_dir.mkdir(parents=True, exist_ok=True)
    (match_dir / "match_result.json").write_text("{not valid json", encoding="utf-8")
    assert _RUN_COVER._matched_skus(recut) == {}
