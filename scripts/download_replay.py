"""下载一场直播回放（plan §6.1 / ADR-004 决策 5）。

CLI 薄壳：只做参数解析 + 退出码，不含业务逻辑（plan §3.1）。

用法::

    uv run python scripts/download_replay.py --replay-id 20261207 --url "https://..."
    # URL 从环境变量读（推荐，避免签名 URL 出现在 shell history）
    LIVECLIP_REPLAY_URL="https://..." uv run python scripts/download_replay.py --replay-id 20261207

退出码（STD-002）：0 成功（含幂等跳过）/ 1 硬失败 / 2 参数错误
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from liveclip.core.ffmpeg import FfmpegError, run_ffmpeg
from liveclip.core.probe import ProbeError, probe
from liveclip.download import (
    DEFAULT_HLS_CONCURRENCY,
    DEFAULT_HLS_TIMEOUT,
    DEFAULT_USER_AGENT,
    DownloadError,
    fetch_hls,
    fetch_replay,
)

URL_ENV = "LIVECLIP_REPLAY_URL"


def _verify_decode(path: Path) -> None:
    """校验：完整解码一遍（不写输出），确认文件没截断。

    用 ``-f null`` 走完整解码而非只看头部 —— 截断的 mp4 头部往往完好，
    只有解到尾部才暴露。812MB 全解码耗时可接受，且这是「文件可完整解码」
    判据（spec §3.3 环节 1）的唯一可靠实现。
    """
    run_ffmpeg(["-v", "error", "-i", str(path), "-f", "null", "-"], timeout=3600.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="分片下载直播回放（支持断点续传与幂等跳过）",
    )
    parser.add_argument("--replay-id", required=True, help="平台回放 ID，用作文件名与幂等键")
    parser.add_argument(
        "--url",
        default=None,
        help=f"回放直链；省略则读环境变量 {URL_ENV}",
    )
    parser.add_argument(
        "--root",
        default="data",
        type=Path,
        help="落盘根目录（默认 data，与 run_step.py 一致）",
    )
    parser.add_argument("--chunk-mb", type=int, default=8, help="分片大小 MB（默认 8）")
    parser.add_argument("--max-attempts", type=int, default=3, help="单片重试上限（默认 3）")
    parser.add_argument(
        "--read-timeout",
        type=float,
        default=30.0,
        help="读超时秒数 —— 卡住判定线（默认 30）",
    )
    parser.add_argument(
        "--hls-timeout",
        default=DEFAULT_HLS_TIMEOUT,
        type=float,
        help=f"HLS 单片请求超时秒数（默认 {DEFAULT_HLS_TIMEOUT:.0f}）",
    )
    parser.add_argument(
        "--hls-concurrency",
        default=DEFAULT_HLS_CONCURRENCY,
        type=int,
        help=f"HLS 分片并发下载线程数（默认 {DEFAULT_HLS_CONCURRENCY}）",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="跳过完整解码校验（仅校验字节数）",
    )
    parser.add_argument(
        "--user-agent",
        default=DEFAULT_USER_AGENT,
        help="请求 User-Agent（默认浏览器 UA；CDN 会拒绝 httpx 默认库 UA）",
    )
    args = parser.parse_args(argv)

    url = args.url or os.environ.get(URL_ENV)
    if not url:
        print(
            f"参数错误：未提供回放 URL。请用 --url 或设置环境变量 {URL_ENV}",
            file=sys.stderr,
        )
        return 2

    if args.chunk_mb <= 0 or args.max_attempts <= 0 or args.read_timeout <= 0:
        print("参数错误：--chunk-mb / --max-attempts / --read-timeout 必须为正数", file=sys.stderr)
        return 2

    # ⚠️ **与 run_batch 的 download 步骤同路径**（2026-12-17 真跑统一）——
    # 旧路径 ``<root>/raw/<id>.mp4`` 与步骤产物 ``<root>/raw/<unit_id>/<id>.mp4``
    # 不一致：用本脚本下完的文件 run_batch 找不到（run_batch 会重下一遍）。
    from liveclip.core.workspace import make_unit_id

    unit = make_unit_id("tiktok", args.replay_id)
    dest = Path(args.root) / "raw" / unit / f"{unit}.mp4"

    def on_progress(done_bytes: int, total_bytes: int) -> None:
        pct = done_bytes * 100 / total_bytes if total_bytes else 0.0
        print(
            f"\r下载中 {done_bytes / 1048576:8.1f} / {total_bytes / 1048576:.1f} MB ({pct:5.1f}%)",
            end="",
            flush=True,
        )

    # 按 URL 形态分流：HLS（.m3u8）走 ffmpeg 拉流，mp4 直链走分片续传。
    # 判定只认「URL 含 .m3u8」，不认其它。
    is_hls = ".m3u8" in url

    try:
        if is_hls:
            result = fetch_hls(
                url,
                dest,
                user_agent=args.user_agent,
                verify=None if args.no_verify else _verify_decode,
                timeout=args.hls_timeout,
                concurrency=args.hls_concurrency,
            )
        else:
            result = fetch_replay(
                url,
                dest,
                chunk_bytes=args.chunk_mb * 1024 * 1024,
                max_attempts=args.max_attempts,
                read_timeout=args.read_timeout,
                user_agent=args.user_agent,
                verify=None if args.no_verify else _verify_decode,
                on_progress=on_progress,
            )
    except DownloadError as exc:
        print(f"\n硬失败：{exc}", file=sys.stderr)
        return 1
    except FfmpegError as exc:
        print(f"\n硬失败：解码校验出错 {exc}", file=sys.stderr)
        return 1

    print()  # 收掉进度行的 \r
    if result.skipped:
        print(f"幂等命中：{result.path} 已存在且校验通过，跳过下载")
    elif is_hls:
        print(
            f"HLS 分片下载完成：{result.path}\n"
            f"  分片      {result.chunks_downloaded}/{result.chunks_total} 片"
            f"（断点续传：{'是' if result.resumed else '否'}）\n"
            f"  本次下载  {result.downloaded_bytes / 1048576:.1f} MB\n"
            f"  文件大小  {result.total_bytes / 1048576:.1f} MB"
        )
    else:
        print(
            f"下载完成：{result.path}\n"
            f"  总大小    {result.total_bytes / 1048576:.1f} MB\n"
            f"  本次下载  {result.downloaded_bytes / 1048576:.1f} MB"
            f"（{result.chunks_downloaded}/{result.chunks_total} 片）\n"
            f"  断点续传  {'是' if result.resumed else '否'}\n"
            f"  累计尝试  {result.attempts} 次"
        )

    try:
        info = probe(result.path)
    except ProbeError as exc:
        print(f"警告：媒体探测失败（不影响下载结果）：{exc}", file=sys.stderr)
        return 0

    print(f"  时长      {info.duration_seconds:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
