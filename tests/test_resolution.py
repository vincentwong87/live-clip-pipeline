"""分辨率采样原语 ``measure_resolution``（2.1 B-1）测试。

⚠️ **止损点**（prompt-04-bugfix-tests §2.1）：合成视频在 PyAV 19 下
``packet.decode()`` 返回空列表（stream 的 codec_context 未打开）⇒
正常采样路径当前恒抛 ``ResolutionError("未能从视频中解出任何关键帧")``
（实测 3s / 12s 合成视频均如此；``container.decode(stream)`` 可正常解出帧）。
按 prompt 止损：**原语只保留「文件不存在 / 假字节抛错」两个分支**，
正常采样路径不写测试、不 hack 实现，交 02 裁定。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from liveclip.resolution import ResolutionError, measure_resolution


def test_measure_resolution_missing_file_raises(tmp_path: Path) -> None:
    """文件不存在 → ResolutionError。"""
    with pytest.raises(ResolutionError):
        measure_resolution(tmp_path / "nope.mp4")


def test_measure_resolution_fake_bytes_raises(tmp_path: Path) -> None:
    """假字节文件（解码失败分支）→ ResolutionError。"""
    fake = tmp_path / "fake.mp4"
    fake.write_bytes(b"not-a-video")
    with pytest.raises(ResolutionError):
        measure_resolution(fake)
