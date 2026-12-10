"""pytest 共享 fixture。

合成媒体素材用 imageio-ffmpeg 自带的 ffmpeg 生成（无音轨 / 有音轨两种），
所以测试不依赖系统 ffmpeg，也不下载任何素材 —— CI 上完全离线可跑。
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Protocol

import pytest

from liveclip.core.ffmpeg import ffmpeg_binary


class MakeVideo(Protocol):
    """合成视频工厂的签名（供测试文件标注 fixture 参数类型）。"""

    def __call__(
        self,
        duration: float = ...,
        with_audio: bool = ...,
        name: str = ...,
    ) -> Path: ...


@pytest.fixture(scope="session")
def ffmpeg_path() -> str:
    """imageio-ffmpeg 提供的 ffmpeg 路径。"""
    return ffmpeg_binary()


@pytest.fixture(scope="session")
def make_video(ffmpeg_path: str, tmp_path_factory: pytest.TempPathFactory) -> MakeVideo:
    """生成合成视频。

    :param duration: 时长（秒）
    :param with_audio: 是否带音轨
    :param name: 文件名
    """
    out_dir = tmp_path_factory.mktemp("media")

    def _make(duration: float = 2.0, with_audio: bool = False, name: str = "sample.mp4") -> Path:
        out = out_dir / name
        args = [
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=320x240:rate=25:duration={duration}",
        ]
        if with_audio:
            args += [
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency=440:duration={duration}",
                "-shortest",
            ]
        args += [
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(out),
        ]
        proc = subprocess.run(
            [ffmpeg_path, *args],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0 or not out.exists():
            pytest.fail(
                "合成视频生成失败（用例判为 failed，不 skip —— STD-002 §4）: "
                f"returncode={proc.returncode} "
                f"exists={out.exists()} "
                f"stderr={proc.stderr[-300:]}"
            )
        return out

    return _make


@pytest.fixture
def sample_clip(tmp_path: Path) -> Path:
    """一个用于审核/审计测试的假成片文件（内容任意，只要能算 hash）。"""
    clip = tmp_path / "A001.mp4"
    clip.write_bytes(b"fake-clip-content-for-hash")
    return clip
