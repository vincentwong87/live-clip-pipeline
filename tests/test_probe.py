"""媒体探测测试（环节 1 / 环节 3 判据的支撑）。

用 imageio-ffmpeg 合成素材，不依赖系统 ffmpeg、不下载任何外部资源。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from liveclip.core.ffmpeg import ffmpeg_binary, ffmpeg_version
from liveclip.core.probe import ProbeError, probe


def test_ffmpeg_binary_exists() -> None:
    assert Path(ffmpeg_binary()).exists()


def test_ffmpeg_version_not_empty() -> None:
    assert ffmpeg_version() != ""


def test_probe_duration_and_resolution(make_video: Callable[..., Path]) -> None:
    path = make_video(duration=2.0, with_audio=False)
    info = probe(path)
    assert info.has_video
    assert info.duration_seconds == pytest.approx(2.0, abs=0.3)
    assert info.width == 320
    assert info.height == 240
    assert not info.has_audio


def test_probe_detects_audio(make_video: Callable[..., Path]) -> None:
    path = make_video(duration=2.0, with_audio=True)
    info = probe(path)
    assert info.has_audio


def test_probe_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ProbeError, match="不存在"):
        probe(tmp_path / "nope.mp4")


def test_probe_invalid_file(tmp_path: Path) -> None:
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"this is not a video")
    with pytest.raises(ProbeError):
        probe(broken)


def test_media_info_to_dict_roundtrip(make_video: Callable[..., Path]) -> None:
    path = make_video(duration=1.0)
    payload = probe(path).to_dict()
    assert payload["resolution"] == "320x240"
    assert "duration_seconds" in payload
