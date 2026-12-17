#!/usr/bin/env python
"""探测媒体基本信息（时长/分辨率/音轨）。

用法::

    uv run python scripts/probe_media.py data/sessions/<id>/raw/replay.mp4
    uv run python scripts/probe_media.py data/sessions/<id>/raw/replay.mp4 --json-only

用途：spec §3.3 环节 1 的判据「文件可完整解码 + 时长与平台显示一致（≤2s）」，
以及环节 3 的「无音轨 = 硬失败」。

退出码：
- 0 = 探测成功
- 1 = 探测失败（无法解码 / 文件不存在）
- 2 = 参数错误

不调模型。CI 里用合成素材跑这个脚本。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from liveclip.core.ffmpeg import ffmpeg_version
from liveclip.core.probe import ProbeError, probe


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="探测媒体信息")
    parser.add_argument("path", type=Path, help="媒体文件路径")
    parser.add_argument("--json-only", action="store_true", help="只输出 JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        info = probe(args.path)
    except ProbeError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1

    payload = info.to_dict()
    if args.json_only:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"文件: {args.path}")
        print(f"时长: {info.duration_seconds:.2f}s")
        print(f"分辨率: {info.resolution or '(无视频轨)'}")
        print(f"视频轨: {info.has_video} ({info.video_codec or '-'})")
        print(f"音频轨: {info.has_audio} ({info.audio_codec or '-'})")
        print(f"帧率: {info.fps:.3f}")
        print(f"ffmpeg: {ffmpeg_version()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
