"""环节 3 包装测试（ADR-012 / ADR-013 Step 6）。

⚠️ **全部 mock 掉 ``kaipai`` 调用** —— 真调会扣豆（8 豆/条）。
只测：参数生成、调用顺序、记账时机、失败处理。

合成素材用 ``conftest.py`` 的 ``make_video`` fixture（STD-002），
**合成失败不许 skip**。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from conftest import MakeVideo
from liveclip.package import (
    KaipaiError,
    PackageError,
    PackageResult,
    TitleOverlay,
    apply_title_overlay,
    build_title_overlay_args,
    compute_template_version,
    load_submitted,
    package_clip,
    package_many,
    record_submitted,
    smartedit_args,
    submit_smartedit,
    write_meta_sidecar,
)

# ── 参数生成（纯函数，不调 CLI）──────────────────────────────────────────


def test_smartedit_args_omits_template_material_id() -> None:
    """⚠️ **默认不传** ``--template-material-id`` —— 模板随机（用户 2026-12-08 定）。"""
    args = smartedit_args(Path("clip.mp4"))
    assert "--template-material-id" not in args
    assert args[:2] == ["kaipai", "smartedit"]
    assert "--video-file" in args
    assert args[args.index("--video-file") + 1] == "clip.mp4"
    assert args[args.index("--enable-quick-cut") + 1] == "1"
    assert args[args.index("--lang") + 1] == "zh-Hans"


def test_smartedit_args_includes_template_when_explicit() -> None:
    """需要可复现时可显式传。"""
    args = smartedit_args(Path("clip.mp4"), template_material_id="SEC0094")
    assert args[args.index("--template-material-id") + 1] == "SEC0094"


def test_smartedit_dry_run_adds_validate_only() -> None:
    """dry-run 加 ``--validate-only``（本地预检，不提交不扣费）。"""
    args = smartedit_args(Path("clip.mp4"), dry_run=True)
    assert "--validate-only" in args


def test_smartedit_dry_run_has_no_template_by_default() -> None:
    """dry-run 也不该带模板参数。"""
    args = smartedit_args(Path("clip.mp4"), dry_run=True)
    assert "--template-material-id" not in args


# ── 标题覆盖参数（纯函数）────────────────────────────────────────────────


def test_title_overlay_args_structure() -> None:
    """覆盖参数含 drawtext（STD-006 §2.1）。

    ⚠️ **默认不画黑底条**（用户 2026-12-08 定：「不用黑色矩形框」）——
    描边字精确盖原字，不遮画面（ADR-012 决策 4 残留问题「底条遮脸」）。
    """
    args = build_title_overlay_args(Path("in.mp4"), Path("out.mp4"), "四经绞罗", "黑色上衣橙边")
    vf = args[args.index("-vf") + 1]
    assert "drawbox=" not in vf
    assert "drawtext=" in vf
    assert "四经绞罗" in vf
    assert "黑色上衣橙边" in vf
    assert args[args.index("-c:v") + 1] == "libx264"
    assert args[args.index("-crf") + 1] == "20"
    assert args[args.index("-c:a") + 1] == "copy"


def test_title_overlay_uses_configured_rectangle() -> None:
    """⚠️ 矩形必须来自配置，**不能 hard code**（随机模板下位置不同）。"""
    overlay = TitleOverlay(x=11, y=22, width=333, height=444, draw_box=True)
    args = build_title_overlay_args(Path("in.mp4"), Path("out.mp4"), "标题", overlay=overlay)
    vf = args[args.index("-vf") + 1]
    assert "x=11:y=22:w=333:h=444" in vf


def test_title_overlay_draw_box_can_be_enabled() -> None:
    """黑底条**仍可开**（显式配置时）—— 开关，不是一刀切。"""
    overlay = TitleOverlay(draw_box=True)
    args = build_title_overlay_args(Path("in.mp4"), Path("out.mp4"), "标题", overlay=overlay)
    vf = args[args.index("-vf") + 1]
    assert "drawbox=" in vf
    assert "drawtext=" in vf


def test_title_overlay_without_box_uses_border_only() -> None:
    """无底条时必须有描边（borderw>0）—— 否则盖不住原标题。"""
    args = build_title_overlay_args(
        Path("in.mp4"), Path("out.mp4"), "标题", overlay=TitleOverlay(draw_box=False)
    )
    vf = args[args.index("-vf") + 1]
    assert "borderw=4" in vf


def test_title_overlay_default_rectangle_is_conservative() -> None:
    """默认底条高度要保守（不遮主播面部上缘 —— ADR-012 决策 4）。"""
    overlay = TitleOverlay()
    assert overlay.height <= 300


def test_title_overlay_without_subtitle_has_one_drawtext() -> None:
    """副标题为空时只画一条文字。"""
    args = build_title_overlay_args(Path("in.mp4"), Path("out.mp4"), "只有主标题")
    vf = args[args.index("-vf") + 1]
    assert vf.count("drawtext=") == 1


def test_title_overlay_escapes_special_characters() -> None:
    """冒号/单引号/逗号必须转义，否则 filtergraph 破图。"""
    args = build_title_overlay_args(Path("in.mp4"), Path("out.mp4"), "真丝:夏季'新款',限量")
    vf = args[args.index("-vf") + 1]
    # 转义后不应有裸冒号紧跟在 text=' 之后的未转义形式
    assert r"\:" in vf
    assert r"\'" in vf


def test_title_overlay_rejects_empty_title() -> None:
    """标题为空 → 报错（覆盖没有意义）。"""
    with pytest.raises(PackageError, match="标题不能为空"):
        build_title_overlay_args(Path("in.mp4"), Path("out.mp4"), "  ")


# ── mock kaipai ──────────────────────────────────────────────────────────


class _FakeProc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _patch_cli(monkeypatch: pytest.MonkeyPatch, responses: dict[str, _FakeProc]) -> list[list[str]]:
    """按「命令首词」mock CLI 调用，返回调用记录。"""
    calls: list[list[str]] = []

    def fake_run(args, **kwargs):  # type: ignore[no-untyped-def]
        argv = list(args)
        calls.append(argv)
        key = argv[1] if len(argv) > 1 else argv[0]
        proc = responses.get(key)
        if proc is None:
            return _FakeProc(returncode=0, stdout="")
        return proc

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def _recorder(sink: list[str]) -> object:
    """返回一个台账写入回调，把 key 记进 ``sink``。

    **必须是闭包** —— 用共享的模块级 helper 会让 ``recorded == []`` 这类
    断言变成恒真，测试等于没写。
    """

    def _write(key: str, _rec: object) -> None:
        sink.append(key)

    return _write


def _smartedit_ok(session: str = "sess-1", task: str = "task-1") -> _FakeProc:
    payload = {
        "sessionId": session,
        "execution": {"result": {"taskId": task}},
    }
    return _FakeProc(returncode=0, stdout=json.dumps(payload) + "\n")


# ── 提交 ─────────────────────────────────────────────────────────────────


def test_submit_smartedit_extracts_session_and_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """从输出里提取会话 ID 与任务 ID。"""
    _patch_cli(monkeypatch, {"smartedit": _smartedit_ok()})
    session_id, task_ids = submit_smartedit(Path("clip.mp4"))
    assert session_id == "sess-1"
    assert task_ids == ("task-1",)


def test_submit_smartedit_raises_on_nonzero_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI 失败 → 抛 KaipaiError。"""
    _patch_cli(monkeypatch, {"smartedit": _FakeProc(returncode=1, stderr="boom")})
    with pytest.raises(KaipaiError, match="smartedit 失败"):
        submit_smartedit(Path("clip.mp4"))


def test_submit_smartedit_raises_without_session_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """输出里没有会话 ID → 抛错（否则无法追踪结果）。"""
    _patch_cli(monkeypatch, {"smartedit": _FakeProc(returncode=0, stdout="{}\n")})
    with pytest.raises(KaipaiError, match="没有会话 ID"):
        submit_smartedit(Path("clip.mp4"))


# ── 端到端（mock CLI + 合成素材）─────────────────────────────────────────


@pytest.mark.slow
def test_package_clip_records_ledger_only_after_success(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """✅ 成功才记账（ADR-013 Step 6）。"""
    clip = make_video(duration=3.0, name="src.mp4")

    def fake_overlay(source, dest, title, subtitle="", overlay=None, **kw):  # type: ignore[no-untyped-def]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")
        return dest

    monkeypatch.setattr("liveclip.package.apply_title_overlay", fake_overlay)
    _patch_cli(
        monkeypatch,
        {
            "smartedit": _smartedit_ok(),
            "task-progress": _FakeProc(
                returncode=0, stdout=json.dumps({"url": "https://x/a.mp4"}) + "\n"
            ),
            "download": _FakeProc(returncode=0),
        },
    )

    def fake_download(url: str, out_dir: Path, **kw):  # type: ignore[no-untyped-def]
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(b"x")
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    recorded: list[tuple[str, dict[str, Any]]] = []
    result = package_clip(
        clip,
        tmp_path / "out",
        ledger_key="20261207@0.000",
        title="四经绞罗",
        ledger_writer=lambda key, rec: recorded.append((key, rec)),
    )

    assert result.status == "packaged"
    assert result.recorded is True
    assert len(recorded) == 1
    assert recorded[0][0] == "20261207@0.000"
    assert recorded[0][1]["edited_count"] == 1
    assert "last_edited_at" in recorded[0][1]


@pytest.mark.slow
def test_package_clip_does_not_record_on_failure(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """❌ 失败不记账 —— 否则留下假记录，后续误判为「已剪过」而漏剪。"""
    clip = make_video(duration=3.0, name="src2.mp4")
    _patch_cli(
        monkeypatch,
        {
            "smartedit": _smartedit_ok(),
            "task-progress": _FakeProc(
                returncode=0, stdout=json.dumps({"url": "https://x/a.mp4"}) + "\n"
            ),
        },
    )

    def fake_download(url: str, out_dir: Path, **kw):  # type: ignore[no-untyped-def]
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(b"x")
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    def boom(source, dest, title, subtitle="", overlay=None, **kw):  # type: ignore[no-untyped-def]
        raise PackageError("标题覆盖失败")

    monkeypatch.setattr("liveclip.package.apply_title_overlay", boom)

    recorded: list[str] = []
    with pytest.raises(PackageError, match="标题覆盖失败"):
        package_clip(
            clip,
            tmp_path / "out2",
            ledger_key="20261207@100.000",
            title="标题",
            # ⚠️ 必须显式开覆盖 —— 默认**不动画面**（用户 2026-12-08 定），
            # 不开的话覆盖这步不会执行，测不到「失败不记账」
            apply_overlay=True,
            ledger_writer=_recorder(recorded),
        )
    assert recorded == []


def test_package_clip_dry_run_does_not_submit(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """dry-run 只预检：不提交、不下载、不记账。"""
    clip = make_video(duration=2.0, name="src3.mp4")
    calls = _patch_cli(monkeypatch, {"smartedit": _FakeProc(returncode=0, stdout="{}\n")})

    recorded: list[str] = []
    result = package_clip(
        clip,
        tmp_path / "out3",
        ledger_key="k1",
        title="标题",
        dry_run=True,
        ledger_writer=_recorder(recorded),
    )

    assert result.status == "dry_run"
    assert result.recorded is False
    assert recorded == []
    # 只调了 smartedit，且带 --validate-only
    assert len(calls) == 1
    assert "--validate-only" in calls[0]


def test_package_clip_does_not_touch_frame_by_default(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """⚠️ **默认不对画面做任何处理**（用户 2026-12-08 定）。

    开拍自己的 AI 封面 + ASR 标题本来就挺好 ⇒ 默认直接用开拍原片，
    不跑本地 drawtext 覆盖（跑了反而会压住模板装饰）。
    """
    clip = make_video(duration=3.0, name="src_nooverlay.mp4")
    _patch_cli(
        monkeypatch,
        {
            "smartedit": _smartedit_ok(),
            "task-progress": _FakeProc(
                returncode=0, stdout=json.dumps({"url": "https://x/a.mp4"}) + "\n"
            ),
        },
    )

    def fake_download(url: str, out_dir: Path, **kw):  # type: ignore[no-untyped-def]
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(b"raw-bytes")
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    def boom(*a, **kw):  # type: ignore[no-untyped-def]
        raise AssertionError("默认不该调用本地覆盖")

    monkeypatch.setattr("liveclip.package.apply_title_overlay", boom)

    result = package_clip(
        clip,
        tmp_path / "out_nooverlay",
        ledger_key="20261207@200.000",
        title="标题",
    )
    assert result.status == "packaged"
    assert result.output_path is not None
    assert result.output_path.read_bytes() == b"raw-bytes"


def test_package_clip_missing_source_raises(make_video: MakeVideo, tmp_path: Path) -> None:
    """切片不存在 → 报错。"""
    with pytest.raises(PackageError, match="切片不存在"):
        package_clip(
            tmp_path / "nope.mp4",
            tmp_path / "o",
            ledger_key="k",
            title="标题",
        )


# ── 顺序提交、不并发（ADR-013 Step 6）───────────────────────────────────


def test_package_many_is_sequential_and_stops_on_failure(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """单条失败立即停 —— 不能让 5 条里扣了 3 条才发现问题。"""
    clip = make_video(duration=2.0, name="src4.mp4")
    _patch_cli(monkeypatch, {"smartedit": _FakeProc(returncode=1, stderr="fail")})

    items = [
        {"clip": str(clip), "ledger_key": "k1", "title": "标题1"},
        {"clip": str(clip), "ledger_key": "k2", "title": "标题2"},
        {"clip": str(clip), "ledger_key": "k3", "title": "标题3"},
    ]
    results = package_many(items, tmp_path / "out4")

    assert len(results) == 1
    assert results[0].status == "failed"


def test_package_many_continues_when_not_stopping(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """stop_on_failure=False 时继续下一条。"""
    clip = make_video(duration=2.0, name="src5.mp4")
    _patch_cli(monkeypatch, {"smartedit": _FakeProc(returncode=1, stderr="fail")})

    items = [
        {"clip": str(clip), "ledger_key": "k1", "title": "标题1"},
        {"clip": str(clip), "ledger_key": "k2", "title": "标题2"},
    ]
    results = package_many(items, tmp_path / "out5", stop_on_failure=False)

    assert len(results) == 2
    assert all(r.status == "failed" for r in results)


# ── 真实 ffmpeg 覆盖（合成素材）──────────────────────────────────────────


@pytest.mark.slow
def test_apply_title_overlay_produces_playable_file(make_video: MakeVideo, tmp_path: Path) -> None:
    """真实跑一次 ffmpeg 覆盖，产出可解码的文件。"""
    source = make_video(duration=2.0, name="ov_src.mp4")
    dest = tmp_path / "overlaid.mp4"

    apply_title_overlay(source, dest, "四经绞罗", "黑色上衣橙边")

    assert dest.exists()
    from liveclip.core.probe import probe

    info = probe(dest)
    assert info.duration_seconds == pytest.approx(2.0, abs=0.5)


@pytest.mark.slow
def test_apply_title_overlay_keeps_audio(make_video: MakeVideo, tmp_path: Path) -> None:
    """覆盖不应丢音轨（``-c:a copy``）。"""
    source = make_video(duration=2.0, with_audio=True, name="ov_src2.mp4")
    dest = tmp_path / "overlaid2.mp4"

    apply_title_overlay(source, dest, "标题")

    from liveclip.core.probe import probe

    assert probe(dest).has_audio


# ── 台账写入 ─────────────────────────────────────────────────────────────


def test_ledger_writer_appends_count(tmp_path: Path) -> None:
    """同 key 再次写入 → ``edited_count += 1``（不是覆盖成 1）。"""
    from liveclip.package import _make_ledger_writer

    ledger = tmp_path / "edited.json"
    write = _make_ledger_writer(ledger)

    write(
        "k1",
        {
            "edited_count": 1,
            "last_edited_at": "2026-12-08",
            "source_session": "s",
            "clip_paths": ["a.mp4"],
        },
    )
    write(
        "k1",
        {
            "edited_count": 1,
            "last_edited_at": "2026-12-09",
            "source_session": "s",
            "clip_paths": ["b.mp4"],
        },
    )

    payload = json.loads(ledger.read_text(encoding="utf-8"))
    assert payload["k1"]["edited_count"] == 2
    assert payload["k1"]["clip_paths"] == ["a.mp4", "b.mp4"]
    assert payload["k1"]["last_edited_at"] == "2026-12-09"


def test_ledger_writer_creates_file(tmp_path: Path) -> None:
    """台账文件不存在时创建。"""
    from liveclip.package import _make_ledger_writer

    ledger = tmp_path / "sub" / "edited.json"
    write = _make_ledger_writer(ledger)
    write(
        "k1",
        {
            "edited_count": 1,
            "last_edited_at": "2026-12-08",
            "source_session": "s",
            "clip_paths": ["a.mp4"],
        },
    )

    assert ledger.exists()
    assert json.loads(ledger.read_text(encoding="utf-8"))["k1"]["edited_count"] == 1


def test_ledger_writer_preserves_other_keys(tmp_path: Path) -> None:
    """写一条不能抹掉别的条目。"""
    from liveclip.package import _make_ledger_writer

    ledger = tmp_path / "edited.json"
    ledger.write_text(
        json.dumps({"other": {"edited_count": 5, "last_edited_at": "x", "clip_paths": []}}),
        encoding="utf-8",
    )
    write = _make_ledger_writer(ledger)
    write(
        "k1",
        {
            "edited_count": 1,
            "last_edited_at": "2026-12-08",
            "source_session": "s",
            "clip_paths": ["a.mp4"],
        },
    )

    payload = json.loads(ledger.read_text(encoding="utf-8"))
    assert payload["other"]["edited_count"] == 5
    assert payload["k1"]["edited_count"] == 1


def test_ledger_entry_has_sku_placeholder(tmp_path: Path) -> None:
    """台账条目必须有 ``sku`` 字段（空位）—— 人工补款号的落点。

    没这个字段，人工补的款号就没地方落 ⇒ 跨场去重彻底失效。
    """
    from liveclip.package import _make_ledger_writer

    ledger = tmp_path / "edited.json"
    write = _make_ledger_writer(ledger)
    write(
        "20261207@0.000",
        {
            "edited_count": 1,
            "last_edited_at": "2026-12-08",
            "source_session": "20261207",
            "clip_paths": ["a.mp4"],
        },
    )

    payload = json.loads(ledger.read_text(encoding="utf-8"))
    assert "sku" in payload["20261207@0.000"]
    assert payload["20261207@0.000"]["sku"] == ""


# ── 同名元数据（环节 4 的机械校验输入）───────────────────────────────────


def test_write_meta_sidecar_fills_replay_id_and_duration(
    make_video: MakeVideo, tmp_path: Path
) -> None:
    """成片落盘时写同名 ``.json`` —— **实测成片时长**，不是切前时长。"""
    source = make_video(duration=4.0, name="meta_src.mp4")
    out_dir = tmp_path / "pkg" / "20261207" / "_packaged"
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / "20261207@0.000.mp4"
    final.write_bytes(source.read_bytes())

    path = write_meta_sidecar(final, source, sku="101-25C23", replay_id="20261207")

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "20261207@0.000.json"
    assert payload["style_code"] == "101-25C23"
    assert payload["replay_id"] == "20261207"
    # 实测成片时长（不是 0，也不是切前时长）
    assert payload["duration_seconds"] > 0.0


def test_write_meta_sidecar_leaves_empty_values_empty(
    make_video: MakeVideo, tmp_path: Path
) -> None:
    """⚠️ **没有来源就留空，绝不编造**（款号空、文案空、product_id 空）。"""
    source = make_video(duration=2.0, name="meta_src2.mp4")
    out_dir = tmp_path / "pkg2" / "20261207" / "_packaged"
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / "20261207@100.000.mp4"
    final.write_bytes(source.read_bytes())

    path = write_meta_sidecar(final, source, sku="")
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["style_code"] == ""
    assert payload["title"] == ""
    assert payload["description"] == ""
    assert payload["hashtags"] == []
    assert payload["product_id"] == ""


def test_template_version_distinguishes_configs() -> None:
    """配置版本能区分版本即可（spec §3.5「配置版本变 → 出新版」）。"""
    v1 = compute_template_version(enable_quick_cut=1, lang="zh-Hans")
    v2 = compute_template_version(enable_quick_cut=1, lang="en")
    v3 = compute_template_version(enable_quick_cut=1, lang="zh-Hans")
    assert v1 != v2
    assert v1 == v3  # 同一配置 → 同一版本
    assert len(v1) == 12


def test_package_clip_writes_meta_sidecar(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """端到端：包装成功后**成片与同名元数据同时落盘**。"""
    clip = make_video(duration=3.0, name="src_meta.mp4")
    _patch_cli(
        monkeypatch,
        {
            "smartedit": _smartedit_ok(),
            "task-progress": _FakeProc(
                returncode=0, stdout=json.dumps({"url": "https://x/a.mp4"}) + "\n"
            ),
        },
    )

    def fake_download(url: str, out_dir: Path, **kw):  # type: ignore[no-untyped-def]
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(source_bytes)
        return target

    source_bytes = clip.read_bytes()
    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    out_dir = tmp_path / "pkg3" / "20261207" / "_packaged"
    result = package_clip(
        clip,
        out_dir,
        ledger_key="20261207@0.000",
        title="标题",
        sku="101-25C23",
        min_final_duration=0.0,
    )

    assert result.status == "packaged"
    assert result.output_path is not None
    assert result.meta_path is not None
    assert result.meta_path.exists()
    assert result.meta_path.name == "20261207@0.000.json"

    payload = json.loads(result.meta_path.read_text(encoding="utf-8"))
    assert payload["style_code"] == "101-25C23"
    assert payload["replay_id"] == "20261207"


# ── B-2 成片时长下限（min_final_duration，2.1）────────────────────────────


def _patch_package_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """mock smartedit + task-progress（返回一个成片 url）。"""
    _patch_cli(
        monkeypatch,
        {
            "smartedit": _smartedit_ok(),
            "task-progress": _FakeProc(
                returncode=0, stdout=json.dumps({"url": "https://x/a.mp4"}) + "\n"
            ),
        },
    )


def test_package_clip_dropped_when_final_shorter_than_minimum(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """成片 <3s（默认下限）→ dropped：不记账、无成片、无 meta。"""
    clip = make_video(duration=1.0, name="src_drop.mp4")
    _patch_package_cli(monkeypatch)
    source_bytes = clip.read_bytes()

    def fake_download(url: str, out_dir: Path, **kw: Any) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(source_bytes)
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    recorded: list[tuple[str, Any]] = []
    out_dir = tmp_path / "pkg_drop"
    result = package_clip(
        clip,
        out_dir,
        ledger_key="kdrop",
        title="标题",
        ledger_writer=lambda key, rec: recorded.append((key, rec)),
    )

    assert result.status == "dropped"
    assert result.recorded is False
    assert recorded == []
    assert result.output_path is None
    assert result.meta_path is None
    assert not (out_dir / "kdrop.mp4").exists()
    assert not (out_dir / "kdrop.json").exists()


def test_package_clip_dropped_does_not_overwrite_existing_output(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """dropped 不覆盖旧成片 —— 旧文件内容保持不变。"""
    clip = make_video(duration=1.0, name="src_drop_keep.mp4")
    _patch_package_cli(monkeypatch)
    source_bytes = clip.read_bytes()

    def fake_download(url: str, out_dir: Path, **kw: Any) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(source_bytes)
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    out_dir = tmp_path / "pkg_drop_keep"
    out_dir.mkdir(parents=True, exist_ok=True)
    existing = out_dir / "kkeep.mp4"
    existing.write_bytes(b"OLD-FINAL")

    result = package_clip(clip, out_dir, ledger_key="kkeep", title="标题")

    assert result.status == "dropped"
    assert existing.read_bytes() == b"OLD-FINAL"


def test_package_clip_min_final_duration_zero_keeps_short_clip(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """min_final_duration=0.0 关闭校验：短片照常 packaged，ok 为 True。"""
    clip = make_video(duration=3.0, name="src_zero.mp4")
    _patch_package_cli(monkeypatch)
    source_bytes = clip.read_bytes()

    def fake_download(url: str, out_dir: Path, **kw: Any) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(source_bytes)
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    out_dir = tmp_path / "pkg_zero"
    result = package_clip(
        clip,
        out_dir,
        ledger_key="kzero",
        title="标题",
        min_final_duration=0.0,
    )

    assert result.status == "packaged"
    assert result.ok is True
    assert result.output_path is not None
    assert result.output_path.exists()


def test_package_clip_probe_failure_skips_duration_check(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """probe 失败（假字节）→ 跳过时长校验，不误判 dropped。"""
    clip = make_video(duration=3.0, name="src_bad.mp4")
    _patch_package_cli(monkeypatch)

    def fake_download(url: str, out_dir: Path, **kw: Any) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(b"not-a-video")
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    result = package_clip(
        clip,
        tmp_path / "pkg_bad",
        ledger_key="kbad",
        title="标题",
    )

    assert result.status == "packaged"


def test_package_clip_default_min_final_duration_is_3s(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """默认下限 3.0s：恰好 3.0s 成片照常 packaged（判据是 < 不是 <=），钉住新默认。"""
    clip = make_video(duration=3.0, name="src_default_ok.mp4")
    _patch_package_cli(monkeypatch)
    source_bytes = clip.read_bytes()

    def fake_download(url: str, out_dir: Path, **kw: Any) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(source_bytes)
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    out_dir = tmp_path / "pkg_default_ok"
    result = package_clip(clip, out_dir, ledger_key="kdefaultok", title="标题")

    assert result.status == "packaged"
    assert result.output_path is not None
    assert result.output_path.exists()


def test_package_clip_dropped_below_3s_default(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """默认下限 3.0s：1.0s 成片 ⇒ dropped，原因写明 3.0s 阈值（钉住新默认值）。"""
    clip = make_video(duration=1.0, name="src_default_drop.mp4")
    _patch_package_cli(monkeypatch)
    source_bytes = clip.read_bytes()

    def fake_download(url: str, out_dir: Path, **kw: Any) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        target.write_bytes(source_bytes)
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    out_dir = tmp_path / "pkg_default_drop"
    result = package_clip(clip, out_dir, ledger_key="kdefaultdrop", title="标题")

    assert result.status == "dropped"
    assert "1.0s < 3.0s" in result.message


def test_package_result_ok_only_for_packaged_and_dry_run() -> None:
    """ok 只对 packaged / dry_run 为 True；dropped 等为 False。"""
    clip = Path("x.mp4")
    assert PackageResult(status="packaged", clip_path=clip).ok is True
    assert PackageResult(status="dry_run", clip_path=clip).ok is True
    assert PackageResult(status="dropped", clip_path=clip).ok is False
    assert PackageResult(status="submitted", clip_path=clip).ok is False
    assert PackageResult(status="failed", clip_path=clip).ok is False


def test_package_many_records_only_packaged_when_some_dropped(
    monkeypatch: pytest.MonkeyPatch, make_video: MakeVideo, tmp_path: Path
) -> None:
    """[dropped, packaged] → 2 条结果、不停批、台账只记 packaged 那条。"""
    clip = make_video(duration=1.0, name="src_mix.mp4")
    _patch_package_cli(monkeypatch)
    source_bytes = clip.read_bytes()
    calls = {"n": 0}

    def fake_download(url: str, out_dir: Path, **kw: Any) -> Path:
        calls["n"] += 1
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "raw.mp4"
        # 第一条真实短字节 ⇒ probe 成功且 <3s ⇒ dropped；
        # 第二条假字节 ⇒ probe 失败跳过校验 ⇒ packaged
        target.write_bytes(source_bytes if calls["n"] == 1 else b"not-a-video")
        return target

    monkeypatch.setattr("liveclip.package.download_artifact", fake_download)

    items = [
        {"clip": str(clip), "ledger_key": "mix1", "title": "标题1"},
        {"clip": str(clip), "ledger_key": "mix2", "title": "标题2"},
    ]
    ledger_path = tmp_path / "pkg_mix_ledger.json"
    results = package_many(items, tmp_path / "pkg_mix", ledger_path=ledger_path)

    assert len(results) == 2
    assert [r.status for r in results] == ["dropped", "packaged"]
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert list(ledger.keys()) == ["mix2"]


# ── _submitted.jsonl（洞 2：已提交未完成持久化）─────────────────────────────


def test_record_submitted_appends_jsonl(tmp_path: Path) -> None:
    """``record_submitted`` 追加一行 jsonl，字段齐全（ledger_key/session_id/task_ids/submitted_at）。"""
    out_dir = tmp_path / "pkg"
    record_submitted(out_dir, "key1", "sess1", ["t1", "t2"])
    path = out_dir / "_submitted.jsonl"
    assert path.exists()
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["ledger_key"] == "key1"
    assert rec["session_id"] == "sess1"
    assert rec["task_ids"] == ["t1", "t2"]
    assert isinstance(rec["submitted_at"], str)
    assert rec["submitted_at"]


def test_load_submitted_reads_back(tmp_path: Path) -> None:
    """两个不同 key 各写一行 → `load_submitted` 读回两个 key 的 dict。"""
    out_dir = tmp_path / "pkg"
    record_submitted(out_dir, "key1", "sess1", ["t1"])
    record_submitted(out_dir, "key2", "sess2", ["t2", "t3"])
    loaded = load_submitted(out_dir)
    assert set(loaded) == {"key1", "key2"}
    assert loaded["key1"]["task_ids"] == ["t1"]
    assert loaded["key1"]["session_id"] == "sess1"
    assert loaded["key2"]["task_ids"] == ["t2", "t3"]
    assert loaded["key2"]["session_id"] == "sess2"


def test_load_submitted_skips_bad_lines(tmp_path: Path) -> None:
    """坏行（坏 JSON / 非对象 / 缺 ledger_key）跳过不崩，只读到合法行。"""
    out_dir = tmp_path / "pkg"
    record_submitted(out_dir, "key1", "sess1", ["t1"])
    path = out_dir / "_submitted.jsonl"
    extra = "\n".join(
        [
            "{broken",
            "[1, 2, 3]",
            json.dumps({"session_id": "no-key"}),
            "",
        ]
    )
    path.write_text(path.read_text(encoding="utf-8") + extra + "\n", encoding="utf-8")
    loaded = load_submitted(out_dir)
    assert set(loaded) == {"key1"}
    assert loaded["key1"]["session_id"] == "sess1"


def test_load_submitted_later_wins(tmp_path: Path) -> None:
    """同 key 写两次 → 后写覆盖先写（返回第二次的 task_ids / session_id）。"""
    out_dir = tmp_path / "pkg"
    record_submitted(out_dir, "key1", "sess1", ["t1"])
    record_submitted(out_dir, "key1", "sess2", ["t9", "t10"])
    loaded = load_submitted(out_dir)
    assert set(loaded) == {"key1"}
    assert loaded["key1"]["session_id"] == "sess2"
    assert loaded["key1"]["task_ids"] == ["t9", "t10"]


def test_load_submitted_missing_returns_empty(tmp_path: Path) -> None:
    assert load_submitted(tmp_path / "nope") == {}
