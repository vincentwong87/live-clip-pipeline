"""封面烧帧 SAR 修复回归（``burn.py``，任务七踩坑）。

2026-12-15 实测：新 smartedit 原片（异常 SAR 0:1）与封面图 scale 后 SAR 不一致，
``concat`` 报 ``SAR 0:1 do not match ... SAR 512:513`` ⇒ 两侧 scale 后必须显式
``setsar=1`` 统一成 1:1。

覆盖：
- ``build_cover_burn_args``：两路 scale 后都带 ``setsar=1``（视频链 ``[cv]`` 与 ``[restv]``）
- 真实 ffmpeg 回归：原片 SAR=0:1 + JPEG 封面 ⇒ 烧帧成功、时长不变、编码仍 HEVC
"""

from __future__ import annotations

import inspect
import subprocess
from pathlib import Path

import pytest

from liveclip.burn import build_cover_burn_args, burn_cover, verify_burn
from liveclip.core.ffmpeg import ffmpeg_binary


def test_build_cover_burn_args_sets_sar_on_both_chains() -> None:
    args = build_cover_burn_args(Path("raw.mp4"), Path("cover.jpg"), Path("out.mp4"))
    filter_complex = args[args.index("-filter_complex") + 1]

    # 两路 scale 后都带 setsar=1（cv = 封面卡链，restv = 原片链）
    assert filter_complex.count("setsar=1") == 2
    assert "setsar=1[cv]" in filter_complex
    assert "setsar=1[restv]" in filter_complex
    # 两路都要 scale 到同一尺寸
    assert filter_complex.count("scale=1080:1920") == 2
    assert "[cover][rest]concat=n=2:v=1:a=0[v]" in filter_complex


def test_build_cover_burn_args_keeps_hevc_and_copies_audio() -> None:
    args = build_cover_burn_args(Path("raw.mp4"), Path("cover.jpg"), Path("out.mp4"))
    assert args[args.index("-c:v") + 1] == "libx265"
    assert args[args.index("-tag:v") + 1] == "hvc1"
    assert args[args.index("-c:a") + 1] == "copy"


def _run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        pytest.fail(f"ffmpeg 失败（{proc.returncode}）：{proc.stderr[-400:]}")


@pytest.mark.slow
def test_burn_cover_with_sar_mismatch_source_succeeds(tmp_path: Path) -> None:
    """原片 SAR=0:1（异常）与封面图不一致 ⇒ 烧帧不再触发 concat 参数不匹配。"""
    ff = ffmpeg_binary()
    raw = tmp_path / "raw.mp4"
    cover = tmp_path / "cover.jpg"
    out = tmp_path / "out.mp4"

    _run_ffmpeg(
        [
            ff,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=25:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-vf",
            "setsar=0:1",
            "-c:v",
            "libx265",
            "-preset",
            "ultrafast",
            "-tag:v",
            "hvc1",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            "-y",
            str(raw),
        ]
    )
    _run_ffmpeg(
        [
            ff,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:size=320x240:duration=0.04",
            "-frames:v",
            "1",
            "-y",
            str(cover),
        ]
    )

    result_path = burn_cover(raw, cover, out, seconds=0.5, preset="ultrafast")
    assert result_path == out
    assert out.exists()

    result = verify_burn(raw, out)
    assert result.duration_delta == pytest.approx(0.0, abs=0.1)
    assert result.video_codec == "hevc"


def test_build_cover_burn_args_loops_cover_once_before_cover_input() -> None:
    """B-3 / ADR-050 决策 4：封面静态图必须 ``-loop 1``，且紧贴封面 ``-i`` 之前。"""
    args = build_cover_burn_args(Path("raw.mp4"), Path("cover.jpg"), Path("out.mp4"))
    assert args.count("-loop") == 1
    loop_index = args.index("-loop")
    assert args[loop_index + 1] == "1"
    cover_input_index = args.index(str(Path("cover.jpg")))
    raw_input_index = args.index(str(Path("raw.mp4")))
    assert args[raw_input_index - 1] == "-i"
    assert args[cover_input_index - 1] == "-i"
    # -loop 1 必须位于封面 -i 之前（序列：-i raw ... -loop 1 -i cover）
    assert raw_input_index < loop_index < cover_input_index
    assert raw_input_index - 2 < 0 or "-loop" not in args[:raw_input_index]
    # 封面 -i 之后仍接 -filter_complex
    assert args[cover_input_index + 1] == "-filter_complex"


def test_burn_cover_default_tolerance_is_0_05() -> None:
    """B-3：默认时长容差放宽到 0.05s（30fps 帧网格 + 元数据少报 ~19ms）。"""
    assert inspect.signature(burn_cover).parameters["tolerance"].default == 0.05
