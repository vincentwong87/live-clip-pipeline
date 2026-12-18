"""时间轴换算测试（``src/liveclip/timeline.py``，B-3 / ADR-050）。

- 纯函数：``to_container_pts`` / ``to_decoded_s``（片内线性、边界 clamp、跨片台阶、
  空 parts、反向台阶、往返、单调）
- IO：``timeline_path_for`` / ``load_timeline`` / ``_timeline_from_payload``
  （降级契约：任何问题返回 None，绝不抛异常）
- ``convert_sentences``（timeline=None 恒等 / 有 timeline 换轴且保类型）
- ``build_timeline``（错误分支 + 合成 ts 正向分支）
- ``download._try_build_timeline``（only_if_missing / 目录缺失 / 异常吞掉 / 正常）
"""

from __future__ import annotations

import itertools
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from liveclip.core.ffmpeg import ffmpeg_binary
from liveclip.download import _try_build_timeline
from liveclip.timeline import (
    Timeline,
    TimelineBuildError,
    TimelinePart,
    _timeline_from_payload,
    build_timeline,
    convert_sentences,
    load_timeline,
    timeline_path_for,
)

# ── 夹具：3 片 Timeline（片间有 +24ms 台阶）───────────────────────────────

PART0 = TimelinePart(
    index=0,
    decoded_start_s=0.0,
    decoded_end_s=10.0,
    pts_start_s=0.5,
    pts_end_s=10.6,
    packet_count=10,
)
PART1 = TimelinePart(
    index=1,
    decoded_start_s=10.0,
    decoded_end_s=20.0,
    pts_start_s=10.624,
    pts_end_s=20.724,
    packet_count=10,
)
PART2 = TimelinePart(
    index=2,
    decoded_start_s=20.0,
    decoded_end_s=30.0,
    pts_start_s=20.8,
    pts_end_s=30.9,
    packet_count=10,
)


def _timeline(parts: tuple[TimelinePart, ...] = (PART0, PART1, PART2)) -> Timeline:
    return Timeline(
        session_id="s",
        sample_rate=48000,
        samples_per_frame=2048,
        parts=parts,
    )


# ── 1.1 to_container_pts / to_decoded_s ─────────────────────────────────


def test_to_container_pts_linear_within_part() -> None:
    """片内中点 decoded_s=(start+end)/2 → 返回 pts 中点（±1e-9）。"""
    tl = _timeline()
    assert tl.to_container_pts(5.0) == pytest.approx(5.55, abs=1e-9)
    assert tl.to_container_pts(15.0) == pytest.approx(10.624 + 0.5 * (20.724 - 10.624), abs=1e-9)


def test_to_container_pts_clamps_at_start() -> None:
    """decoded_s <= 首片起点（含负数）→ 首片 pts_start_s。"""
    tl = _timeline()
    assert tl.to_container_pts(-5.0) == PART0.pts_start_s
    assert tl.to_container_pts(0.0) == PART0.pts_start_s


def test_to_container_pts_clamps_at_end() -> None:
    """decoded_s >= 末片终点 → 末片 pts_end_s。"""
    tl = _timeline()
    assert tl.to_container_pts(30.0) == PART2.pts_end_s
    assert tl.to_container_pts(99.0) == PART2.pts_end_s


def test_to_container_pts_uses_each_parts_own_pts_span() -> None:
    """跨片台阶：第二片内按第二片自己的 pts_start/pts_end 插值（不是全局线性）。"""
    tl = _timeline()
    midpoint = tl.to_container_pts(15.0)
    # 全局线性：0.5 + 0.5*(30.9-0.5) = 15.7；按第二片插值应为 15.674
    assert midpoint == pytest.approx(15.674, abs=1e-9)
    assert midpoint != pytest.approx(15.7, abs=1e-6)


def test_empty_parts_is_identity() -> None:
    """空 parts=() → to_container_pts(x)==x、to_decoded_s(x)==x。"""
    tl = _timeline(parts=())
    assert tl.to_container_pts(12.3) == 12.3
    assert tl.to_decoded_s(12.3) == 12.3


def test_to_decoded_s_step_gap_maps_to_next_part_start() -> None:
    """pts 落在两片间的台阶间隙 → 归下一片 decoded_start_s（单调连续）。"""
    tl = _timeline()
    gap_pts = 10.612  # PART0.pts_end_s(10.6) < 10.612 < PART1.pts_start_s(10.624)
    assert tl.to_decoded_s(gap_pts) == PART1.decoded_start_s


def test_roundtrip_within_parts() -> None:
    """片内若干点：to_decoded_s(to_container_pts(x)) ≈ x。"""
    tl = _timeline()
    for x in (1.0, 5.0, 9.5, 10.5, 15.0, 19.5, 20.5, 25.0, 29.5):
        assert tl.to_decoded_s(tl.to_container_pts(x)) == pytest.approx(x, abs=1e-6)


def test_both_directions_are_monotonic() -> None:
    """to_container_pts 与 to_decoded_s 均非递减。"""
    tl = _timeline()
    decoded = [i * 0.5 for i in range(-4, 70)]
    pts = [tl.to_container_pts(x) for x in decoded]
    for a, b in itertools.pairwise(pts):
        assert a <= b
    back = [tl.to_decoded_s(y) for y in pts]
    for a, b in itertools.pairwise(back):
        assert a <= b


# ── 1.2 timeline_path_for / load_timeline / _timeline_from_payload ──────


def test_timeline_path_for_appends_suffix() -> None:
    assert timeline_path_for(Path("a/b/123.mp4")) == Path("a/b/123.mp4.timeline.json")


def _valid_payload() -> dict[str, Any]:
    return {
        "session_id": "s1",
        "sample_rate": 48000,
        "samples_per_frame": 2048,
        "parts": [
            {
                "index": 1,
                "decoded_start_s": 10.0,
                "decoded_end_s": 20.0,
                "pts_start_s": 10.6,
                "pts_end_s": 20.7,
                "packet_count": 5,
            },
            {
                "index": 0,
                "decoded_start_s": 0.0,
                "decoded_end_s": 10.0,
                "pts_start_s": 0.5,
                "pts_end_s": 10.6,
            },
        ],
    }


def test_load_timeline_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_timeline(tmp_path / "nope.mp4") is None


def test_load_timeline_invalid_json_returns_none(tmp_path: Path) -> None:
    raw = tmp_path / "raw.mp4"
    timeline_path_for(raw).write_text("not json", encoding="utf-8")
    assert load_timeline(raw) is None


@pytest.mark.parametrize(
    "payload",
    [
        {"sample_rate": 48000, "samples_per_frame": 2048},  # 缺 parts
        {"sample_rate": 48000, "samples_per_frame": 2048, "parts": []},
        {"sample_rate": 0, "samples_per_frame": 2048, "parts": _valid_payload()["parts"]},
        {
            "sample_rate": 48000,
            "samples_per_frame": 2048,
            "parts": [
                {
                    "index": 0,
                    "decoded_start_s": 10.0,
                    "decoded_end_s": 5.0,
                    "pts_start_s": 0.5,
                    "pts_end_s": 10.6,
                }
            ],
        },
        {"sample_rate": 48000, "samples_per_frame": 2048, "parts": ["not a dict"]},
        {"samples_per_frame": 2048, "parts": _valid_payload()["parts"]},  # 缺 sample_rate
        [],  # 根不是 dict
    ],
    ids=[
        "missing-parts",
        "empty-parts",
        "sample-rate-zero",
        "end-before-start",
        "row-not-dict",
        "missing-sample-rate",
        "root-not-dict",
    ],
)
def test_load_timeline_bad_payload_returns_none(tmp_path: Path, payload: object) -> None:
    raw = tmp_path / "raw.mp4"
    timeline_path_for(raw).write_text(json.dumps(payload), encoding="utf-8")
    assert load_timeline(raw) is None


def test_load_timeline_valid_payload_reads_and_sorts(tmp_path: Path) -> None:
    """合法 payload → 读回 Timeline，parts 按 decoded_start_s 升序；packet_count 缺省为 0。"""
    raw = tmp_path / "raw.mp4"
    timeline_path_for(raw).write_text(json.dumps(_valid_payload()), encoding="utf-8")
    tl = load_timeline(raw)
    assert tl is not None
    assert tl.session_id == "s1"
    assert tl.sample_rate == 48000
    assert tl.samples_per_frame == 2048
    assert [p.index for p in tl.parts] == [0, 1]
    assert tl.parts[0].packet_count == 0
    assert tl.parts[1].packet_count == 5


def test_timeline_from_payload_sorts_parts() -> None:
    tl = _timeline_from_payload(_valid_payload())
    assert tl is not None
    assert [p.index for p in tl.parts] == [0, 1]
    assert tl.parts[0].decoded_start_s == 0.0


# ── 1.3 convert_sentences ────────────────────────────────────────────────


@dataclass(frozen=True)
class _Sentence:
    index: int
    start: float
    end: float
    text: str = ""


def test_convert_sentences_none_returns_same_tuple() -> None:
    """timeline=None → 原样返回（值与类型不变，返回 tuple）。"""
    sents = (_Sentence(0, 5.0, 6.0, "a"), _Sentence(1, 15.0, 16.0, "b"))
    out = convert_sentences(sents, None)
    assert isinstance(out, tuple)
    assert out == sents
    assert all(isinstance(s, _Sentence) for s in out)


def test_convert_sentences_maps_times_and_preserves_type() -> None:
    """有 timeline → start/end 换成容器轴；类型保持原类、其它字段不变。"""
    tl = _timeline()
    sents = (_Sentence(0, 5.0, 6.0, "a"), _Sentence(1, 15.0, 16.0, "b"))
    out = convert_sentences(sents, tl)
    assert isinstance(out, tuple)
    assert all(isinstance(s, _Sentence) for s in out)
    assert out[0].index == 0
    assert out[0].text == "a"
    assert out[0].start == pytest.approx(5.55, abs=1e-9)
    assert out[0].end == pytest.approx(0.5 + 0.6 * (10.6 - 0.5), abs=1e-9)
    assert out[1].start == pytest.approx(15.674, abs=1e-9)
    assert out[1].end == pytest.approx(10.624 + 0.6 * (20.724 - 10.624), abs=1e-9)


# ── 1.4 build_timeline ───────────────────────────────────────────────────


def test_build_timeline_missing_raw_raises(tmp_path: Path) -> None:
    with pytest.raises(TimelineBuildError):
        build_timeline(tmp_path / "nope.mp4", tmp_path / "parts", tmp_path / "out.json")


def test_build_timeline_missing_parts_dir_raises(tmp_path: Path) -> None:
    raw = tmp_path / "raw.mp4"
    raw.write_bytes(b"x")
    with pytest.raises(TimelineBuildError):
        build_timeline(raw, tmp_path / "no_parts", tmp_path / "out.json")


def test_build_timeline_no_seg_files_raises(tmp_path: Path) -> None:
    raw = tmp_path / "raw.mp4"
    raw.write_bytes(b"x")
    parts_dir = tmp_path / "parts"
    parts_dir.mkdir()
    (parts_dir / "other.txt").write_text("x", encoding="utf-8")
    with pytest.raises(TimelineBuildError):
        build_timeline(raw, parts_dir, tmp_path / "out.json")


def test_build_timeline_fake_seg_bytes_raises(tmp_path: Path) -> None:
    raw = tmp_path / "raw.mp4"
    raw.write_bytes(b"x")
    parts_dir = tmp_path / "parts"
    parts_dir.mkdir()
    (parts_dir / "seg_00000.ts").write_bytes(b"not-a-video")
    with pytest.raises(TimelineBuildError):
        build_timeline(raw, parts_dir, tmp_path / "out.json")


def _run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        pytest.fail(f"ffmpeg 失败（{proc.returncode}）：{proc.stderr[-400:]}")


def _make_synthetic_raw_and_parts(tmp_path: Path, count: int = 2) -> tuple[Path, Path]:
    """合成 ``count`` 个带 AAC 的 ts 分片 + concat 出的 raw.mp4（纯本地）。"""
    ff = ffmpeg_binary()
    parts_dir = tmp_path / "raw.mp4.parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        out = parts_dir / f"seg_{i:05d}.ts"
        _run_ffmpeg(
            [
                ff,
                "-hide_banner",
                "-nostdin",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1.0",
                "-c:a",
                "aac",
                "-b:a",
                "64k",
                "-f",
                "mpegts",
                "-y",
                str(out),
            ]
        )
    list_file = tmp_path / "concat.txt"
    list_file.write_text(
        "".join(f"file '{p}'\n" for p in sorted(parts_dir.glob("seg_*.ts"))),
        encoding="utf-8",
    )
    raw = tmp_path / "raw.mp4"
    _run_ffmpeg(
        [
            ff,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c",
            "copy",
            "-y",
            str(raw),
        ]
    )
    return raw, parts_dir


def test_build_timeline_fake_raw_bytes_raises(tmp_path: Path) -> None:
    """分片可读但 raw 是假字节 → 解码失败分支抛 TimelineBuildError。"""
    ff = ffmpeg_binary()
    parts_dir = tmp_path / "raw.mp4.parts"
    parts_dir.mkdir()
    seg = parts_dir / "seg_00000.ts"
    _run_ffmpeg(
        [
            ff,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.0",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            "-f",
            "mpegts",
            "-y",
            str(seg),
        ]
    )
    raw = tmp_path / "raw.mp4"
    raw.write_bytes(b"not-a-video")
    with pytest.raises(TimelineBuildError):
        build_timeline(raw, parts_dir, tmp_path / "out.timeline.json")


def test_build_timeline_positive_from_synthetic_parts(tmp_path: Path) -> None:
    """合成 2 个 ts 分片 + concat raw → 输出了 Timeline 且写盘，parts 数 = 分片数。"""
    raw, parts_dir = _make_synthetic_raw_and_parts(tmp_path, count=2)
    out_path = timeline_path_for(raw)
    tl = build_timeline(raw, parts_dir, out_path)
    assert out_path.exists()
    assert tl.session_id == raw.stem
    assert len(tl.parts) == 2
    assert [p.index for p in tl.parts] == [0, 1]
    assert tl.sample_rate > 0
    assert tl.samples_per_frame > 0
    reloaded = load_timeline(raw)
    assert reloaded is not None
    assert len(reloaded.parts) == 2


# ── 1.5 download._try_build_timeline ─────────────────────────────────────


def _patch_build_timeline(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[Path, Path, Path]], *, fail: bool = False
) -> None:
    def fake_build(raw: Path, parts_dir: Path, out_path: Path) -> Timeline:
        calls.append((raw, parts_dir, out_path))
        if fail:
            raise RuntimeError("boom")
        return _timeline()

    monkeypatch.setattr("liveclip.timeline.build_timeline", fake_build)


def test_try_build_timeline_skips_when_existing_and_only_if_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dest = tmp_path / "raw.mp4"
    parts_dir = tmp_path / "raw.mp4.parts"
    parts_dir.mkdir()
    timeline_path_for(dest).write_text("{}", encoding="utf-8")
    calls: list[tuple[Path, Path, Path]] = []
    _patch_build_timeline(monkeypatch, calls)

    _try_build_timeline(dest, parts_dir, only_if_missing=True)
    assert calls == []


def test_try_build_timeline_skips_when_parts_dir_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dest = tmp_path / "raw.mp4"
    calls: list[tuple[Path, Path, Path]] = []
    _patch_build_timeline(monkeypatch, calls)

    _try_build_timeline(dest, tmp_path / "no_parts", only_if_missing=False)
    assert calls == []


def test_try_build_timeline_swallows_exception_and_prints(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dest = tmp_path / "raw.mp4"
    parts_dir = tmp_path / "raw.mp4.parts"
    parts_dir.mkdir()
    calls: list[tuple[Path, Path, Path]] = []
    _patch_build_timeline(monkeypatch, calls, fail=True)

    _try_build_timeline(dest, parts_dir, only_if_missing=False)
    captured = capsys.readouterr()
    assert "时间轴映射表生成失败" in captured.out + captured.err
    assert len(calls) == 1


def test_try_build_timeline_calls_build_with_expected_args(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dest = tmp_path / "raw.mp4"
    parts_dir = tmp_path / "raw.mp4.parts"
    parts_dir.mkdir()
    calls: list[tuple[Path, Path, Path]] = []
    _patch_build_timeline(monkeypatch, calls)

    _try_build_timeline(dest, parts_dir, only_if_missing=False)
    assert calls == [(dest, parts_dir, timeline_path_for(dest))]
    assert timeline_path_for(dest) == dest.with_name(dest.name + ".timeline.json")
