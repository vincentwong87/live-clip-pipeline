"""步骤：下载回放（spec 环节 1，ADR-004 决策 5）。

**幂等键 = 平台回放 ID**（spec §3.5）：已存在且校验通过 → 跳过。

**风控红线**（ADR-004 决策 4，写进代码不靠人记得）：
- 只读：不点任何写操作按钮
- 不自动登录：登录态失效 → 硬失败停止 + 明确提示人工重新登录
- 验证码 / 滑块 → 立即停止自动化

URL 从环境变量读（``LIVECLIP_REPLAY_URL``），**签名 URL 不进命令行**，
避免出现在 shell history。
"""

from __future__ import annotations

import os
from pathlib import Path

from liveclip.core.config import DownloadConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace

__all__ = ["URL_ENV", "run"]


def _unit_identity(ws: Workspace, replay_id: str) -> tuple[str, str]:
    """平台 + 原始 ID：ws 有前缀时取 ws.platform / ws.source_id，否则用 replay_id。"""
    platform = ws.platform or "tiktok"
    return platform, ws.source_id if ws.platform else replay_id


#: 回放 URL 的环境变量名
URL_ENV = "LIVECLIP_REPLAY_URL"


def run(
    ws: Workspace,
    cfg: DownloadConfig,
    report: ReportWriter,
    *,
    replay_id: str | None = None,
    url: str | None = None,
) -> StepOutcome:
    """下载回放到 ``data/raw/<unit_id>/<unit_id>.mp4``（ADR-060 生命周期分层）。

    :param replay_id: 平台回放 ID。省略则取环境变量 ``LIVECLIP_REPLAY_ID``
    :param url: 回放直链。省略则取环境变量 ``LIVECLIP_REPLAY_URL``
    """
    replay_id = replay_id or os.environ.get("LIVECLIP_REPLAY_ID")
    url = url or os.environ.get(URL_ENV)
    if not replay_id:
        raise HardFailure("未提供回放 ID：请用 --replay 或设置环境变量 LIVECLIP_REPLAY_ID")
    if not url:
        raise HardFailure(f"未提供回放 URL：请用 --url 或设置环境变量 {URL_ENV}")

    from liveclip.core.ffmpeg import FfmpegError, run_ffmpeg
    from liveclip.core.meta import UnitMeta, write_unit_meta
    from liveclip.download import DownloadError, fetch_hls, fetch_replay

    # 文件名随 unit_id 走（``tt_<replay_id>.mp4``）；平台原始 ID 记进 meta.json
    dest = ws.raw / f"{ws.session_id}.mp4"

    def verify(path: Path) -> None:
        """完整解码校验（spec §3.3 环节 1：文件可完整解码）。"""
        run_ffmpeg(["-v", "error", "-i", str(path), "-f", "null", "-"], timeout=3600.0)

    # 按 URL 形态分流：HLS（.m3u8）走 ffmpeg 拉流，mp4 直链走分片续传。
    # 判定只认「URL 含 .m3u8」，不认其它。
    is_hls = ".m3u8" in url

    try:
        if is_hls:
            result = fetch_hls(
                url,
                dest,
                concurrency=cfg.concurrency,
                user_agent=cfg.user_agent,
                verify=verify,
                cleanup_parts=cfg.cleanup_parts,
            )
        else:
            result = fetch_replay(
                url,
                dest,
                chunk_bytes=cfg.chunk_bytes,
                max_attempts=cfg.max_attempts,
                backoff_base=cfg.backoff_base,
                connect_timeout=cfg.connect_timeout,
                read_timeout=cfg.read_timeout,
                user_agent=cfg.user_agent,
                verify=verify,
            )
    except DownloadError as exc:
        raise HardFailure(f"回放下载失败: {exc}") from exc
    except FfmpegError as exc:
        raise HardFailure(f"回放解码校验失败: {exc}") from exc

    platform, source_id = _unit_identity(ws, replay_id)
    write_unit_meta(
        ws.raw,
        UnitMeta(unit_id=ws.session_id, platform=platform, source_id=source_id),
    )

    if result.skipped:
        report.success("download", replay_id, "幂等命中，已存在且校验通过，跳过")
        return StepOutcome(
            status="ok",
            exit_code=0,
            skipped=(result.path,),
            message=f"幂等命中，跳过下载（{result.path.name}）",
        )

    if is_hls:
        report.success(
            "download",
            replay_id,
            f"HLS 分片下载完成 {result.chunks_downloaded}/{result.chunks_total} 片"
            f"（{result.downloaded_bytes / 1048576:.1f}MB）",
            path=str(result.path),
            bytes=result.total_bytes,
        )
        return StepOutcome(
            status="ok",
            exit_code=0,
            artifacts=(result.path,),
            message=(
                f"HLS 分片下载完成 {result.chunks_downloaded}/{result.chunks_total} 片"
                f"（{result.downloaded_bytes / 1048576:.1f}MB）"
            ),
        )

    report.success(
        "download",
        replay_id,
        f"下载完成 {result.total_bytes / 1048576:.1f}MB（{result.chunks_downloaded}/{result.chunks_total} 片）",
        path=str(result.path),
        bytes=result.total_bytes,
        attempts=result.attempts,
    )
    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=(result.path,),
        message=f"下载完成 {result.total_bytes / 1048576:.1f}MB",
    )
