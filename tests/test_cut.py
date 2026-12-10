"""切片落盘测试（plan §6.3）。

**测试分层**（STD-002 §3）：本文件是 **ffmpeg 编码类** —— 用 lavfi 现场合成素材，
CI 不下载任何东西（`conftest.py` 的 ``make_video`` fixture）。

覆盖：
- 精确切分（起止对齐）
- 区间非法
- 源文件不存在
- 落盘位置（已确认款 / 待确认 / 缺口）
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import MakeVideo
from liveclip.core.probe import probe
from liveclip.cut import CutError, cut_clip, cut_range


@pytest.mark.slow
def test_cut_range_produces_correct_duration(make_video: MakeVideo, tmp_path: Path) -> None:
    source = make_video(duration=6.0, with_audio=True, name="src.mp4")
    dest = tmp_path / "out.mp4"
    result = cut_range(source, dest, start=1.0, end=3.0)
    assert result.path == dest
    assert dest.exists()
    assert result.bytes > 0
    # 时长误差在 0.5s 内（关键帧对齐 + 编码误差）
    assert probe(dest).duration_seconds == pytest.approx(2.0, abs=0.5)


@pytest.mark.slow
def test_cut_range_has_audio(make_video: MakeVideo, tmp_path: Path) -> None:
    source = make_video(duration=4.0, with_audio=True, name="src2.mp4")
    dest = tmp_path / "out2.mp4"
    cut_range(source, dest, start=0.5, end=2.5)
    assert probe(dest).has_audio


@pytest.mark.slow
def test_cut_range_creates_parent_dirs(make_video: MakeVideo, tmp_path: Path) -> None:
    source = make_video(duration=3.0, name="src3.mp4")
    dest = tmp_path / "a" / "b" / "out.mp4"
    cut_range(source, dest, start=0.0, end=1.0)
    assert dest.exists()


def test_cut_range_rejects_inverted_interval(tmp_path: Path) -> None:
    with pytest.raises(CutError, match="区间非法"):
        cut_range(tmp_path / "no.mp4", tmp_path / "o.mp4", start=3.0, end=1.0)


def test_cut_range_rejects_missing_source(tmp_path: Path) -> None:
    with pytest.raises(CutError, match="源文件不存在"):
        cut_range(tmp_path / "no.mp4", tmp_path / "o.mp4", start=0.0, end=1.0)


@pytest.mark.slow
def test_cut_clip_uses_given_filename(make_video: MakeVideo, tmp_path: Path) -> None:
    source = make_video(duration=3.0, name="src4.mp4")
    dest_dir = tmp_path / "款01_测试款"
    result = cut_clip(source, dest_dir, start=0.0, end=2.0, filename="clip_01")
    assert result.path == dest_dir / "clip_01.mp4"
    assert result.path.exists()
