"""回放下载（plan §6.1 / ADR-004 决策 5）。

**为什么不用浏览器下**：浏览器是单连接、无读超时、卡住只能人工盯着重下。
本模块按固定分片逐片下载，每片**独立超时 + 独立重试** —— 卡住只损失一片
（默认 8MB），不会拖死整个 812MB 文件。

**为什么能分片**：实测回放 URL 满足 `Accept-Ranges: bytes`（2026-12-07），
且裸请求即 200（签名在 URL 查询参数里，不需要 cookie）。

**URL 时效**：实测生成 20+ 分钟后仍 200。403 视为 URL 失效 → 硬失败，
由人重新从浏览器复制。不自动登录、不重试刷（spec §3.4）。

**分层**：本模块属原语层，只收裸 ``Path``。解码校验通过 ``verify`` 回调注入，
避免原语层互相 import。**例外**：``fetch_hls`` 直接 import ``liveclip.ffmpeg``
—— ffmpeg 封装是红线（spec §4.2 第 5 条），不复用就等于自己 subprocess。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import httpx

__all__ = [
    "DEFAULT_BACKOFF_BASE",
    "DEFAULT_CHUNK_BYTES",
    "DEFAULT_CONNECT_TIMEOUT",
    "DEFAULT_HLS_CONCURRENCY",
    "DEFAULT_HLS_TIMEOUT",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_READ_TIMEOUT",
    "DEFAULT_USER_AGENT",
    "DownloadError",
    "DownloadResult",
    "fetch_hls",
    "fetch_replay",
    "remove_tree",
]

#: 分片大小。8MB 起点：单片重试代价小，且片数不过百（812MB ≈ 102 片）
DEFAULT_CHUNK_BYTES = 8 * 1024 * 1024
#: 单片重试次数上限（可重试错误：超时 / 连接重置 / 5xx）
DEFAULT_MAX_ATTEMPTS = 3
#: 指数退避基数
DEFAULT_BACKOFF_BASE = 2.0
#: 建连超时（秒）
DEFAULT_CONNECT_TIMEOUT = 15.0
#: HLS 拉流超时（秒）—— **单片 HTTP 请求超时**，不是整个回放的时长上限。
#:
#: ⚠️ 1.0 早期版本这里曾放「整场超时」，后被实测推翻：TikTok 回放 HLS
#: （3.4Mbps、4020s ≈ 1.7GB）在本机吞吐仅 ~0.4MB/s ⇒ 一把梭要 ~77 分钟，
#: 超时被杀后 mp4 的 moov 封尾丢失，**已下载的 1.24GB 全部作废**。
#: 现改为逐片下 ts + 断点续传，单片超时无需很大。
DEFAULT_HLS_TIMEOUT = 60.0
#: HLS 分片并发下载线程数。实测单片 1.7–2.4MB，6 并发几分钟下完 986 片。
#:
#: ⚠️ 2026-12-15 起**由内存 tier 决定**（``liveclip.core.memguard``）：
#: low=2 / mid=4 / high=6。**默认值 = high 档**（保持原行为不变）。
#: ⇒ 这里是**兜底默认**，配置侧走 ``DownloadConfig.concurrency``，
#: **不保留第二套独立默认值**（tier 表里的 high 档 = 6 = 本常量）。
DEFAULT_HLS_CONCURRENCY = 6
#: **读超时（秒）—— 这是"卡住"的判定线**：单片连续这么久收不到任何字节即判失败并重试。
#: 浏览器没有这条线，所以会无限期挂着。
DEFAULT_READ_TIMEOUT = 30.0
#: 请求 User-Agent。
#: **不能省**：httpx 默认发 ``python-httpx/<ver>``，实测 Akamai 对这类库 UA 直接回
#: 503（2026-12-07，curl UA 同一 URL 为 200）。取一个常规浏览器 UA 以贴合真实下载场景。
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class DownloadError(RuntimeError):
    """下载失败。

    调用方按 spec §3.2 分级：本异常属**硬失败**（环节 1 失败即阻断），
    不携带重试语义 —— 片级重试已在本模块内完成。
    """


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """:param path: 最终落盘的 mp4 路径
    :param total_bytes: 服务端声明的总字节数
    :param downloaded_bytes: 本次实际下载的字节数（续传时小于 total）
    :param skipped: 幂等命中（完整文件已存在且校验通过）
    :param resumed: 命中 ``.part.json`` 位图，从断点续传
    :param chunks_total: 分片总数
    :param chunks_downloaded: 本次实际下载的片数
    :param attempts: 本次累计重试次数（含首次）
    """

    path: Path
    total_bytes: int
    downloaded_bytes: int
    skipped: bool
    resumed: bool
    chunks_total: int
    chunks_downloaded: int
    attempts: int


def _url_fingerprint(url: str) -> str:
    """URL 指纹。

    **刻意不把 URL 原文写进 ``.part.json``**：签名 URL 本身即凭据
    （拿到就能下载），而 ``.part.json`` 不在 ``*.mp4`` 的 gitignore 覆盖范围内。
    只存 sha256，续传时比对"是不是同一个 URL"即可。
    """
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _load_meta(meta_path: Path, fingerprint: str, chunk_bytes: int) -> set[int]:
    """读取已完成片位图；URL 指纹或分片大小变了则丢弃（换 URL 不能续旧文件）。"""
    if not meta_path.exists():
        return set()
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if payload.get("url_sha256") != fingerprint:
        return set()
    if payload.get("chunk_bytes") != chunk_bytes:
        return set()
    done = payload.get("done")
    if not isinstance(done, list):
        return set()
    return {int(i) for i in done if isinstance(i, int)}


def _save_meta(
    meta_path: Path, fingerprint: str, total_bytes: int, chunk_bytes: int, done: set[int]
) -> None:
    payload = {
        "url_sha256": fingerprint,
        "total_bytes": total_bytes,
        "chunk_bytes": chunk_bytes,
        "done": sorted(done),
    }
    meta_path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")


def _load_parts_meta(meta_path: Path, fingerprint: str) -> set[int]:
    """读取 HLS 分片完成位图；URL 指纹变了则丢弃（换 URL 不能续旧分片）。

    语义照搬 ``_load_meta``：只存 sha256，不存 URL 原文（签名 URL 即凭据）。
    """
    if not meta_path.exists():
        return set()
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if payload.get("url_sha256") != fingerprint:
        return set()
    done = payload.get("done")
    if not isinstance(done, list):
        return set()
    return {int(i) for i in done if isinstance(i, int)}


def _save_parts_meta(meta_path: Path, fingerprint: str, total: int, done: set[int]) -> None:
    """写 HLS 分片完成位图（线程锁内调用）。

    **原子写**：先写 ``.tmp`` 再 ``Path.replace``（底层 ``os.replace``，原子替换）。
    直接 ``write_text`` 覆盖写**非原子** —— 下载进程被 kill 的瞬间，
    ``.parts.json`` 可能截断，已实测观察到 done 数回退（402→392）。
    """
    payload = {
        "url_sha256": fingerprint,
        "total": total,
        "done": sorted(done),
    }
    tmp = meta_path.with_name(meta_path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(meta_path)


class _ProbeUnavailable(Exception):
    """HEAD 探测不可用（5xx 耗尽 / 传输错误 / 方法不被允许），需换 GET 兜底。

    故意**不**继承 ``DownloadError`` —— 它是内部路由信号，不是对外失败。
    """


def _parse_total(raw: str | None, what: str) -> int:
    if raw is None:
        raise DownloadError(f"响应缺少 {what}，无法确定文件大小")
    try:
        total = int(raw)
    except ValueError as exc:
        raise DownloadError(f"{what} 不是整数：{raw!r}") from exc
    if total <= 0:
        raise DownloadError(f"{what} 非正数：{total}")
    return total


def _raise_if_expired(status: int) -> None:
    if status in (401, 403):
        raise DownloadError(
            f"回放 URL 已失效（HTTP {status}）。"
            "请重新从浏览器复制新的回放 URL —— 签名 URL 有时效，不自动重新登录。"
        )


def _probe_via_head(
    client: httpx.Client, url: str, *, max_attempts: int, backoff_base: float
) -> int:
    """HEAD 取总字节数，并确认支持 Range。5xx / 传输错误按 ``max_attempts`` 重试。"""
    last_error: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.head(url)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = exc
            if attempt < max_attempts:
                time.sleep(backoff_base**attempt)
            continue

        _raise_if_expired(resp.status_code)
        if resp.status_code in (405, 501):
            raise _ProbeUnavailable(f"HEAD 不被允许（HTTP {resp.status_code}）")
        if resp.status_code >= 500:
            last_error = DownloadError(f"HEAD 返回 HTTP {resp.status_code}")
            if attempt < max_attempts:
                time.sleep(backoff_base**attempt)
            continue
        if resp.status_code >= 400:
            raise DownloadError(f"探测回放 URL 返回 HTTP {resp.status_code}")

        accept_ranges = resp.headers.get("accept-ranges", "").lower()
        if "bytes" not in accept_ranges:
            raise DownloadError(
                "服务端不支持 Range（Accept-Ranges 缺失），无法分片下载。"
                "请确认 URL 是 mp4 直链而非 blob: 地址。"
            )
        return _parse_total(resp.headers.get("content-length"), "Content-Length")

    raise _ProbeUnavailable(f"HEAD 探测重试 {max_attempts} 次仍失败：{last_error}")


def _probe_via_range(
    client: httpx.Client, url: str, *, max_attempts: int, backoff_base: float
) -> int:
    """GET + ``Range: bytes=0-0`` 兜底，从 ``Content-Range`` 解析总字节。

    只取 1 字节，既拿到总大小，又**顺带实证**了 Range 真的可用（比信
    ``Accept-Ranges`` 头更可靠）。HEAD 被 CDN 拒绝时走这条。
    """
    last_error: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.get(url, headers={"Range": "bytes=0-0"})
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = exc
            if attempt < max_attempts:
                time.sleep(backoff_base**attempt)
            continue

        _raise_if_expired(resp.status_code)
        if resp.status_code >= 500:
            last_error = DownloadError(f"GET 探测返回 HTTP {resp.status_code}")
            if attempt < max_attempts:
                time.sleep(backoff_base**attempt)
            continue
        if resp.status_code == 200:
            raise DownloadError(
                "服务端忽略 Range 请求（返回 200 整文件），无法分片下载与断点续传。"
                "请确认 URL 是支持 Range 的 mp4 直链。"
            )
        if resp.status_code != 206:
            raise DownloadError(f"GET 探测返回 HTTP {resp.status_code}（期望 206）")

        # Content-Range: bytes 0-0/851719900
        content_range = resp.headers.get("content-range", "")
        total_part = content_range.rpartition("/")[2].strip()
        if not total_part or total_part == "*":
            raise DownloadError(f"Content-Range 未给出总大小：{content_range!r}")
        return _parse_total(total_part, "Content-Range 总大小")

    raise DownloadError(
        f"GET 探测重试 {max_attempts} 次仍失败：{last_error}。"
        "若持续 5xx，多为服务端拒绝当前 User-Agent 或出口 IP；"
        "请确认 URL 仍有效，并检查 --user-agent / 网络环境。"
    )


def _probe_total(
    client: httpx.Client,
    url: str,
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    backoff_base: float = DEFAULT_BACKOFF_BASE,
) -> int:
    """探测总字节数：先 HEAD，不可用则 GET + Range 兜底。

    兜底存在的原因：实测部分 CDN 对 HEAD 回 5xx 但对 GET 正常（2026-12-07）。
    """
    head_reason = ""
    try:
        return _probe_via_head(client, url, max_attempts=max_attempts, backoff_base=backoff_base)
    except _ProbeUnavailable as exc:
        head_reason = str(exc)

    try:
        return _probe_via_range(client, url, max_attempts=max_attempts, backoff_base=backoff_base)
    except DownloadError as exc:
        raise DownloadError(f"HEAD 探测失败（{head_reason}）；GET 兜底也失败：{exc}") from exc


def _download_chunk(client: httpx.Client, url: str, start: int, end: int, dest_fh: object) -> int:
    """下载一片并写入 ``dest_fh`` 的 ``start`` 偏移处。返回写入字节数。"""
    headers = {"Range": f"bytes={start}-{end}"}
    written = 0
    with client.stream("GET", url, headers=headers) as resp:
        if resp.status_code in (401, 403):
            raise DownloadError(
                f"分片下载中途 URL 失效（HTTP {resp.status_code}，字节 {start}-{end}）。"
                "已下载部分保留在 .part，重新提供新 URL 即可从断点续传。"
            )
        if resp.status_code == 404:
            raise DownloadError(f"回放不存在或已过期（HTTP 404，字节 {start}-{end}）")
        if resp.status_code != 206:
            raise DownloadError(
                f"期望 206 Partial Content，实际 HTTP {resp.status_code}（服务端忽略了 Range 请求）"
            )
        dest_fh.seek(start)  # type: ignore[attr-defined]
        for block in resp.iter_bytes(chunk_size=64 * 1024):
            dest_fh.write(block)  # type: ignore[attr-defined]
            written += len(block)
    return written


def fetch_replay(
    url: str,
    dest: Path,
    *,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    backoff_base: float = DEFAULT_BACKOFF_BASE,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    read_timeout: float = DEFAULT_READ_TIMEOUT,
    user_agent: str = DEFAULT_USER_AGENT,
    verify: Callable[[Path], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> DownloadResult:
    """分片下载回放到 ``dest``，支持断点续传与幂等跳过。

    :param url: 回放直链（mp4，带签名查询参数）
    :param dest: 最终落盘路径，如 ``data/sessions/<id>/raw/<replay_id>.mp4``
    :param chunk_bytes: 分片大小
    :param max_attempts: 单片重试上限（仅对可重试错误）
    :param backoff_base: 指数退避基数
    :param connect_timeout: 建连超时（秒）
    :param read_timeout: **读超时（秒）—— 卡住判定线**
    :param user_agent: 请求 User-Agent。默认取浏览器 UA —— httpx 默认库 UA 会被 CDN 回 503
    :param verify: 落盘前校验回调（如 ffmpeg 完整解码）。抛异常即视为校验失败，
        保留 ``.part`` 供诊断，**不 rename**。为 None 则只校验字节数。
    :param on_progress: 进度回调 ``(已下载字节, 总字节)``，每片完成后调用
    :raises DownloadError: URL 失效 / 不支持 Range / 分片重试耗尽 / 校验失败
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    meta = dest.with_name(dest.name + ".part.json")
    fingerprint = _url_fingerprint(url)

    timeout = httpx.Timeout(connect=connect_timeout, read=read_timeout, write=30.0, pool=30.0)
    attempts_total = 0

    with httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": user_agent},
    ) as client:
        total = _probe_total(client, url, max_attempts=max_attempts, backoff_base=backoff_base)

        # 幂等：完整文件已存在且大小一致 → 校验通过就跳过
        if dest.exists() and dest.stat().st_size == total:
            if verify is not None:
                try:
                    verify(dest)
                except Exception as exc:
                    raise DownloadError(f"已存在的文件校验失败，请删除后重试：{exc}") from exc
            return DownloadResult(
                path=dest,
                total_bytes=total,
                downloaded_bytes=0,
                skipped=True,
                resumed=False,
                chunks_total=(total + chunk_bytes - 1) // chunk_bytes,
                chunks_downloaded=0,
                attempts=0,
            )

        chunks_total = (total + chunk_bytes - 1) // chunk_bytes
        done = _load_meta(meta, fingerprint, chunk_bytes)
        resumed = bool(done)

        if not part.exists():
            part.touch()
            done = set()
            resumed = False

        downloaded = 0
        chunks_downloaded = 0

        with part.open("r+b") as fh:
            for index in range(chunks_total):
                if index in done:
                    continue
                start = index * chunk_bytes
                end = min(start + chunk_bytes, total) - 1

                last_error: Exception | None = None
                for attempt in range(1, max_attempts + 1):
                    attempts_total += 1
                    try:
                        written = _download_chunk(client, url, start, end, fh)
                    except DownloadError:
                        # 401/403/404/非 206 属不可重试错误，直接上抛
                        raise
                    except (httpx.TimeoutException, httpx.TransportError) as exc:
                        last_error = exc
                        if attempt < max_attempts:
                            time.sleep(backoff_base**attempt)
                        continue
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code >= 500 and attempt < max_attempts:
                            last_error = exc
                            time.sleep(backoff_base**attempt)
                            continue
                        raise DownloadError(
                            f"分片 {index} 返回 HTTP {exc.response.status_code}"
                        ) from exc

                    expected = end - start + 1
                    if written != expected:
                        last_error = DownloadError(
                            f"分片 {index} 字节数不符：期望 {expected}，实收 {written}"
                        )
                        if attempt < max_attempts:
                            time.sleep(backoff_base**attempt)
                            continue
                        raise last_error

                    fh.flush()
                    done.add(index)
                    _save_meta(meta, fingerprint, total, chunk_bytes, done)
                    downloaded += written
                    chunks_downloaded += 1
                    if on_progress is not None:
                        on_progress(
                            len(done) * chunk_bytes if len(done) < chunks_total else total, total
                        )
                    break
                else:
                    raise DownloadError(
                        f"分片 {index}（字节 {start}-{end}）重试 {max_attempts} 次仍失败：{last_error}"
                    )

    actual = part.stat().st_size
    if actual != total:
        raise DownloadError(f"下载字节数不符：期望 {total}，实际 {actual}")

    if verify is not None:
        try:
            verify(part)
        except Exception as exc:
            raise DownloadError(f"下载文件校验失败（.part 已保留供诊断）：{exc}") from exc

    part.replace(dest)
    meta.unlink(missing_ok=True)
    return DownloadResult(
        path=dest,
        total_bytes=total,
        downloaded_bytes=downloaded,
        skipped=False,
        resumed=resumed,
        chunks_total=chunks_total,
        chunks_downloaded=chunks_downloaded,
        attempts=attempts_total,
    )


def _fetch_playlist(m3u8_url: str, *, user_agent: str, timeout: float) -> list[str]:
    """GET 主清单，返回 ts 分片 URL 列表。

    主清单是 VOD（``EXT-X-PLAYLIST-TYPE:VOD``），非 ``#`` 开头的非空行
    就是分片 URL（RES-007 §5 实测 986 片）。

    :raises DownloadError: URL 失效 / 请求失败 / 清单里没有分片
    """
    try:
        with httpx.Client(
            timeout=httpx.Timeout(connect=30.0, read=timeout, write=30.0, pool=30.0),
            follow_redirects=True,
            headers={"User-Agent": user_agent},
        ) as client:
            resp = client.get(m3u8_url)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise DownloadError(f"拉取 m3u8 主清单失败：{exc}") from exc

    _raise_if_expired(resp.status_code)
    if resp.status_code >= 400:
        raise DownloadError(f"拉取 m3u8 主清单返回 HTTP {resp.status_code}")

    segments = [
        line.strip()
        for line in resp.text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not segments:
        raise DownloadError("m3u8 主清单里没有解析到分片 URL")
    return segments


def remove_tree(path: Path) -> None:
    """删一个目录树 —— **逐文件删**，不用 ``shutil.rmtree``，且**失败不抛**。

    ⚠️ **为什么不用 ``shutil.rmtree``**（2026-12-15 实测，RES-046 §5）：
    WorkBuddy 沙箱的 ``sitecustomize.py`` **hook 了 ``shutil.rmtree``**，
    删 >50 个文件时走「批量删除护栏」，**抛 ``SystemExit(1)``**：

    ```
    File "src/liveclip/download.py", line 734, in fetch_hls
        shutil.rmtree(parts_dir, ignore_errors=True)
    File ".../sandbox-center-runtime-kit/shim/sitecustomize.py", line 1529
        _safe_shutil_rmtree
    File ".../sitecustomize.py", line 1014, in _exit_bulk_guard_control
        raise SystemExit(1)
    ```

    ⚠️ **``SystemExit`` 继承自 ``BaseException``** ⇒ **穿透所有
    ``except Exception``** ⇒ 进程**静默退出**（SystemExit 不打 traceback）、
    退出码 1 ⇒ 现象是「下载完 986 片就退 1，报错原文一行都没有」。

    ⚠️ **护栏是「同一 turn 内累计计数」**（实测：同一 turn 删到第 ~50 个文件
    就被拦；换个 turn 再删同样的文件就通过）⇒ 逐文件 unlink 也可能被拦。

    ⇒ **本函数保留 ``ignore_errors`` 语义**：删不掉就留着（.parts/ 只是下载
    缓存，下次下载会幂等命中；**清理失败绝不能阻断下载主流程**）。
    删不掉的文件留在盘上，总代价 1.7GB —— 远小于「整个下载步骤失败」。

    :param path: 要删的目录（不存在则忽略）
    """
    if not path.exists():
        return
    for child in sorted(path.rglob("*"), reverse=True):
        try:
            if child.is_dir():
                child.rmdir()
            else:
                child.unlink()
        except OSError:
            continue
        except SystemExit:
            # ⚠️ 沙箱批量删除护栏 —— **吞掉，不让它冒泡**（清理是尽力而为）。
            # 剩下的文件留在盘上；下次下载会幂等命中。
            return
    with contextlib.suppress(OSError, SystemExit):
        path.rmdir()


def _download_segment(
    client: httpx.Client,
    url: str,
    dest: Path,
    *,
    max_attempts: int,
    backoff_base: float,
) -> int:
    """下载单个 ts 分片到 ``dest``，返回字节数。

    可重试错误（超时 / 传输错误 / 5xx）重试 ``max_attempts`` 次；
    4xx 直接上抛（不可重试）。
    """
    last_error: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.get(url)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = exc
            if attempt < max_attempts:
                time.sleep(backoff_base**attempt)
                continue
            break

        if resp.status_code in (401, 403):
            raise DownloadError(f"分片 URL 已失效（HTTP {resp.status_code}）")
        if resp.status_code >= 500:
            last_error = DownloadError(f"分片返回 HTTP {resp.status_code}")
            if attempt < max_attempts:
                time.sleep(backoff_base**attempt)
                continue
            break
        if resp.status_code >= 400:
            raise DownloadError(f"分片返回 HTTP {resp.status_code}")

        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(resp.content)
        return len(resp.content)

    raise DownloadError(f"分片重试 {max_attempts} 次仍失败：{last_error}")


def _try_build_timeline(dest: Path, parts_dir: Path, *, only_if_missing: bool) -> None:
    """补生成逐片时间轴映射表 ``<dest>.timeline.json``（B-3 / ADR-050 决策 2）。

    ⚠️ **副产品，失败不阻断下载** —— 捕获全部异常只打告警；缺表时切分层走降级
    （恒等换算 + 告警）。
    """
    from liveclip.timeline import build_timeline, timeline_path_for

    out_path = timeline_path_for(dest)
    if only_if_missing and out_path.exists():
        return
    if not parts_dir.is_dir():
        return
    try:
        build_timeline(dest, parts_dir, out_path)
    except Exception as exc:
        print(f"⚠️ 时间轴映射表生成失败（不影响下载/切分）：{exc}")


def fetch_hls(
    m3u8_url: str,
    dest: Path,
    *,
    user_agent: str = DEFAULT_USER_AGENT,
    verify: Callable[[Path], None] | None = None,
    timeout: float = DEFAULT_HLS_TIMEOUT,
    concurrency: int = DEFAULT_HLS_CONCURRENCY,
    cleanup_parts: bool = False,
) -> DownloadResult:
    """下载 HLS 回放（``.m3u8``）合并落盘到 ``dest``，支持断点续传。

    **为什么单独一套**：``fetch_replay`` 是 mp4 Range 分片续传，语义保持纯净
    （04 有测试覆盖）；mp4 直链场景未来仍可能存在（RES-002）。
    **不把 m3u8 判断塞进 ``fetch_replay`` 做入口分流** —— 那会污染它的语义和测试。

    **为什么不用「ffmpeg -i m3u8 -c copy」一把梭**（已实测推翻）：
    65min ≈ 986 片 ≈ 2GB，本机吞吐 ~0.44MB/s ⇒ 全程 ~77 分钟；
    且 mp4 的 ``moov`` 封尾写在最后，中途被杀**已下载的 1.24GB 全部作废**。
    ⇒ 改为「逐片下 ts + 断点续传 + concat demuxer 合并」。

    **URL 时效**：主清单 ``l=`` 时间戳非短期有效（RES-007 T26 已关闭），
    分片签名到 2027 年 ⇒ 断点重跑无需重抓 m3u8。

    :param m3u8_url: HLS 主清单 URL（含 ``download=true``）
    :param dest: 最终落盘路径，如 ``data/sessions/<id>/raw/<replay_id>.mp4``
    :param user_agent: 请求 User-Agent（CDN 可能拒绝库默认 UA）
    :param verify: 落盘前校验回调（如 ffmpeg 完整解码）。为 None 则只查文件存在。
    :param timeout: 单片 HTTP 请求超时秒数
    :param concurrency: 并发下载分片的线程数
    :raises DownloadError: 主清单失效 / 分片下载失败 / 合并失败 / 校验失败
    """
    from liveclip.core.ffmpeg import FfmpegError, run_ffmpeg

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")

    # 幂等：完整文件已存在且校验通过 → 跳过
    if dest.exists():
        if verify is not None:
            try:
                verify(dest)
            except Exception as exc:
                raise DownloadError(f"已存在的文件校验失败，请删除后重试：{exc}") from exc
        # 老场次幂等补生成：raw.mp4 已在但缺 <raw>.timeline.json，且 .parts/ 还在
        _try_build_timeline(
            dest,
            dest.parent / (dest.name + ".parts"),
            only_if_missing=True,
        )
        size = dest.stat().st_size
        return DownloadResult(
            path=dest,
            total_bytes=size,
            downloaded_bytes=0,
            skipped=True,
            resumed=False,
            chunks_total=0,
            chunks_downloaded=0,
            attempts=0,
        )

    segments = _fetch_playlist(m3u8_url, user_agent=user_agent, timeout=timeout)

    # 断点续传状态：``.parts/`` 存分片，``.parts.json`` 存已完成位图
    parts_dir = dest.parent / (dest.name + ".parts")
    meta_path = dest.with_name(dest.name + ".parts.json")
    fingerprint = _url_fingerprint(m3u8_url)
    done = _load_parts_meta(meta_path, fingerprint)
    resumed = bool(done)

    missing = [i for i in range(len(segments)) if i not in done]
    if resumed:
        print(f"断点续传：跳过已下 {len(done)}/{len(segments)} 片，本次需下 {len(missing)} 片")

    parts_dir.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    downloaded_bytes = 0

    def worker(index: int) -> int:
        """下载一个分片，返回字节数。"""
        url = segments[index]
        target = parts_dir / f"seg_{index:05d}.ts"
        tmp = target.with_suffix(".ts.part")
        try:
            with httpx.Client(
                timeout=httpx.Timeout(connect=30.0, read=timeout, write=60.0, pool=60.0),
                follow_redirects=True,
                headers={"User-Agent": user_agent},
            ) as client:
                size = _download_segment(
                    client,
                    url,
                    tmp,
                    max_attempts=DEFAULT_MAX_ATTEMPTS,
                    backoff_base=DEFAULT_BACKOFF_BASE,
                )
            tmp.replace(target)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        with lock:
            done.add(index)
            _save_parts_meta(meta_path, fingerprint, len(segments), done)
        return size

    if missing:
        print(f"开始下载 {len(missing)} 个分片（并发 {concurrency}）…")
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = {pool.submit(worker, index): index for index in missing}
            for completed, future in enumerate(as_completed(futures), start=1):
                index = futures[future]
                try:
                    size = future.result()
                except Exception as exc:
                    for pending in futures:
                        pending.cancel()
                    raise DownloadError(f"分片 {index} 下载失败：{exc}") from exc
                downloaded_bytes += size
                if completed % 50 == 0 or completed == len(missing):
                    print(
                        f"  已下 {completed}/{len(missing)} 片（累计 {len(done)}/{len(segments)}）"
                    )

    # 合并：ffmpeg concat demuxer（复用 run_ffmpeg，不自己 subprocess）
    # ⚠️ concat.txt 里必须写**绝对路径**：concat demuxer 会把相对路径当成
    # 相对 concat.txt 所在目录来解析，写相对路径会被拼成
    # ``sessions/<id>/raw/xxx.parts/sessions/<id>/raw/xxx.parts/seg_00000.ts``（实测报错）。
    parts_dir_abs = parts_dir.resolve()
    concat_path = parts_dir / "concat.txt"
    concat_path.write_text(
        "\n".join(f"file '{parts_dir_abs / f'seg_{i:05d}.ts'}'" for i in range(len(segments)))
        + "\n",
        encoding="utf-8",
    )

    try:
        run_ffmpeg(
            [
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_path),
                "-c",
                "copy",
                "-y",
                "-f",
                "mp4",
                str(part),
            ],
            timeout=timeout,
        )
    except FfmpegError as exc:
        raise DownloadError(f"HLS 分片合并失败：{exc}") from exc

    if not part.exists() or part.stat().st_size == 0:
        raise DownloadError("HLS 合并结束但产物为空")

    if verify is not None:
        try:
            verify(part)
        except Exception as exc:
            # ⚠️ 保留 .parts/ 与 .parts.json —— 这是断点续传的基础
            part.unlink(missing_ok=True)
            raise DownloadError(f"下载文件校验失败（.parts/ 已保留供续传）：{exc}") from exc

    size = part.stat().st_size
    part.replace(dest)
    # 逐片时间轴映射表（ADR-050 决策 2）：merge 完成后一次性生成副产品
    _try_build_timeline(dest, parts_dir, only_if_missing=False)
    # 清理分片与状态（只在成功后清）
    # ⚠️ **默认不清**（2026-12-15 实测，RES-046 §5）：沙箱的批量删除护栏是
    # **「同 tool_call 内累计删除数 ≥50 ⇒ 拦」** ⇒ 删这 987 个分片会把
    # **整条 run_batch 链的删除额度用光** ⇒ 后续 asr 步删 1 个 audio 也被拦
    # ⇒ 整条链退 1（且报错原文一行都没有）。
    #
    # ⇒ **.parts/ 留着**：它是**断点续传的基础**，留着不影响下次下载
    # （幂等命中 mp4 直接跳过），代价是 1.7GB 磁盘。
    # ⇒ 人工清理请**单独一次**跑（别和主链路同 turn）。
    if cleanup_parts:
        remove_tree(parts_dir)
        meta_path.unlink(missing_ok=True)

    return DownloadResult(
        path=dest,
        total_bytes=size,
        downloaded_bytes=downloaded_bytes,
        skipped=False,
        resumed=resumed,
        chunks_total=len(segments),
        chunks_downloaded=len(missing),
        attempts=0,
    )
