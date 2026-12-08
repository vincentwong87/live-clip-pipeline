"""下载模块测试（STD-002 测试分层：外部依赖层，本地跑，不进 CI）。

做法是**接口隔离，不是 mock 浏览器**：`fetch_replay` 只需要一个能返回
Range 响应的 HTTP 端点，这里用 `httpx.MockTransport` 提供 —— 它走真实的
httpx 客户端栈（超时、Range 头、流式读取、状态码处理全是真的），只替换传输层。

覆盖的四件事：
1. 分片 + 位图落盘（正常路径）
2. **卡住重试**（读超时 → 指数退避 → 重试成功）—— 用户反馈的最大痛点
3. 403 硬失败且不重试（URL 失效）
4. 断点续传 + 幂等跳过
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from liveclip.download import DownloadError, fetch_replay

TOTAL = 1000
CHUNK = 400


def _payload() -> bytes:
    return bytes(range(256)) * 4  # 1024 字节，取前 TOTAL


def _make_transport(
    *,
    total: int = TOTAL,
    fail_first_chunk_attempts: int = 0,
    status: int = 200,
    accept_ranges: str = "bytes",
    fail_head_attempts: int = 0,
    fail_probe_get: bool = False,
) -> tuple[httpx.MockTransport, dict[str, int]]:
    """构造 MockTransport；返回 (transport, 调用计数)。

    :param fail_first_chunk_attempts: 前 N 次分片请求抛 ReadTimeout（模拟卡住）
    :param fail_head_attempts: 前 N 次 HEAD 返回 503（模拟 CDN 拒绝/抖动）
    :param fail_probe_get: 兜底探测 GET 也一律 503
    """
    data = _payload()[:total]
    counters = {
        "head": 0,
        "get": 0,
        "probe_get": 0,
        "range_ok": 0,
        "ua_lib": 0,
        "ua_browser": 0,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        ua = request.headers.get("user-agent", "")
        if "python-httpx" in ua:
            counters["ua_lib"] += 1
        if "Mozilla" in ua:
            counters["ua_browser"] += 1
        if request.method == "HEAD":
            counters["head"] += 1
            if counters["head"] <= fail_head_attempts:
                return httpx.Response(503, headers={"content-length": "0"})
            if status != 200:
                return httpx.Response(status, headers={"content-length": "0"})
            return httpx.Response(
                200,
                headers={
                    "content-length": str(total),
                    "accept-ranges": accept_ranges,
                    "content-type": "video/mp4",
                },
            )

        counters["get"] += 1
        if status != 200:
            return httpx.Response(status, headers={"content-length": "553"})

        range_header = request.headers.get("range")
        if range_header is None:
            return httpx.Response(200, content=data)

        # 兜底探测：Range: bytes=0-0 —— 只取 1 字节，从 Content-Range 读总大小
        if range_header == "bytes=0-0":
            counters["probe_get"] += 1
            if fail_probe_get:
                return httpx.Response(503, headers={"content-length": "0"})
            return httpx.Response(
                206,
                content=data[:1],
                headers={
                    "content-length": "1",
                    "content-range": f"bytes 0-0/{total}",
                    "accept-ranges": "bytes",
                },
            )

        if counters["get"] <= fail_first_chunk_attempts:
            raise httpx.ReadTimeout("模拟卡住：读超时", request=request)

        # 解析 bytes=start-end
        spec = range_header.removeprefix("bytes=")
        start_s, _, end_s = spec.partition("-")
        start, end = int(start_s), int(end_s)
        counters["range_ok"] += 1
        body = data[start : end + 1]
        return httpx.Response(
            206,
            content=body,
            headers={
                "content-length": str(len(body)),
                "content-range": f"bytes {start}-{end}/{total}",
                "accept-ranges": "bytes",
            },
        )

    return httpx.MockTransport(handler), counters


def test_downloads_in_chunks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """正常路径：分片下载，字节数与内容都对。"""
    transport, _counters = _make_transport()
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    dest = tmp_path / "raw" / "r1.mp4"
    result = fetch_replay("https://example.test/v.mp4?sig=abc", dest, chunk_bytes=CHUNK)

    assert result.path == dest
    assert dest.exists()
    assert dest.stat().st_size == TOTAL
    assert dest.read_bytes() == _payload()[:TOTAL]
    assert result.skipped is False
    assert result.chunks_total == 3  # ceil(1000/400)
    assert result.chunks_downloaded == 3
    # .part 与 .part.json 都已清理
    assert not dest.with_name(dest.name + ".part").exists()
    assert not dest.with_name(dest.name + ".part.json").exists()


def test_stalled_chunk_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """卡住（读超时）→ 重试 → 成功。这是用户反馈的最大痛点。"""
    transport, counters = _make_transport(fail_first_chunk_attempts=2)
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))
    # 退避基数调小，避免测试真等 2^1 + 2^2 秒
    dest = tmp_path / "raw" / "r2.mp4"
    result = fetch_replay(
        "https://example.test/v.mp4", dest, chunk_bytes=CHUNK, max_attempts=3, backoff_base=0.001
    )

    assert dest.stat().st_size == TOTAL
    assert result.attempts == 5  # 2 次超时 + 3 次成功
    assert counters["get"] == 5


def test_stall_exhausting_retries_hard_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重试耗尽 → 硬失败，且 .part 保留供诊断。"""
    transport, _ = _make_transport(fail_first_chunk_attempts=99)
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    dest = tmp_path / "raw" / "r3.mp4"
    with pytest.raises(DownloadError, match="重试 3 次仍失败"):
        fetch_replay(
            "https://example.test/v.mp4",
            dest,
            chunk_bytes=CHUNK,
            max_attempts=3,
            backoff_base=0.001,
        )

    assert dest.with_name(dest.name + ".part").exists()


def test_403_fails_without_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """URL 失效（403）→ 硬失败，不盲目重试（spec §3.4）。"""
    transport, counters = _make_transport(status=403)
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    dest = tmp_path / "raw" / "r4.mp4"
    with pytest.raises(DownloadError, match="已失效"):
        fetch_replay("https://example.test/v.mp4", dest, chunk_bytes=CHUNK)

    assert counters["get"] == 0  # 只发了 HEAD，没进分片循环


def test_sends_browser_user_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """必须发浏览器 UA —— httpx 默认库 UA 会被 CDN 回 503（2026-12-07 实测）。"""
    transport, counters = _make_transport()
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    dest = tmp_path / "raw" / "ua.mp4"
    fetch_replay("https://example.test/v.mp4", dest, chunk_bytes=CHUNK)

    assert counters["ua_lib"] == 0, "不应发出 python-httpx 库 UA"
    assert counters["ua_browser"] > 0, "应发出浏览器 UA"


def test_probe_5xx_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """探测遇 503 → 重试后成功，不一次抖动就硬失败。"""
    transport, counters = _make_transport(fail_head_attempts=2)
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    dest = tmp_path / "raw" / "probe_retry.mp4"
    result = fetch_replay("https://example.test/v.mp4", dest, chunk_bytes=CHUNK, backoff_base=0.0)

    assert counters["head"] == 3  # 2 次 503 + 1 次成功
    assert result.total_bytes == TOTAL


def test_probe_5xx_exhausts_retries_hard_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HEAD 与 GET 兜底都持续 503 → 硬失败，且提示排查 UA/网络。"""
    transport, counters = _make_transport(fail_head_attempts=99, fail_probe_get=True)
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    dest = tmp_path / "raw" / "probe_fail.mp4"
    with pytest.raises(DownloadError, match="503"):
        fetch_replay(
            "https://example.test/v.mp4", dest, chunk_bytes=CHUNK, max_attempts=3, backoff_base=0.0
        )

    assert counters["head"] == 3
    assert counters["probe_get"] == 3  # 兜底也重试 3 次
    assert counters["range_ok"] == 0  # 没进分片循环（无任何分片成功）


def test_probe_falls_back_to_range_get(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HEAD 持续 503 → 兜底用 GET + Range: bytes=0-0，从 Content-Range 取总大小。

    实测部分 CDN 拒绝 HEAD 但允许 GET（2026-12-07），兜底是必需的。
    """
    transport, counters = _make_transport(fail_head_attempts=99)
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    dest = tmp_path / "raw" / "fallback.mp4"
    result = fetch_replay(
        "https://example.test/v.mp4", dest, chunk_bytes=CHUNK, max_attempts=2, backoff_base=0.0
    )

    assert result.total_bytes == TOTAL
    assert counters["head"] == 2  # HEAD 重试耗尽后才兜底
    assert counters["probe_get"] == 1  # 兜底只发 1 次 GET
    assert dest.stat().st_size == TOTAL


def test_no_accept_ranges_hard_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transport, _ = _make_transport(accept_ranges="none")
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    dest = tmp_path / "raw" / "r5.mp4"
    with pytest.raises(DownloadError, match="不支持 Range"):
        fetch_replay("https://example.test/v.mp4", dest, chunk_bytes=CHUNK)


def test_idempotent_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """完整文件已存在且大小一致 → 幂等跳过（STD-002：幂等命中不是失败）。"""
    transport, counters = _make_transport()
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    dest = tmp_path / "raw" / "r6.mp4"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(_payload()[:TOTAL])

    result = fetch_replay("https://example.test/v.mp4", dest, chunk_bytes=CHUNK)

    assert result.skipped is True
    assert result.downloaded_bytes == 0
    assert counters["get"] == 0


def test_resume_from_part(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """已有 .part + .part.json 位图 → 只下缺的那些片。"""
    import json

    dest = tmp_path / "raw" / "r7.mp4"
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    meta = dest.with_name(dest.name + ".part.json")

    data = _payload()[:TOTAL]
    part.write_bytes(data)  # 假设前 2 片已下完
    import hashlib

    meta.write_text(
        json.dumps(
            {
                "url_sha256": hashlib.sha256(b"https://example.test/v.mp4").hexdigest(),
                "total_bytes": TOTAL,
                "chunk_bytes": CHUNK,
                "done": [0, 1],
            }
        ),
        encoding="utf-8",
    )

    transport, counters = _make_transport()
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    result = fetch_replay("https://example.test/v.mp4", dest, chunk_bytes=CHUNK)

    assert result.resumed is True
    assert result.chunks_downloaded == 1  # 只补了第 3 片
    assert counters["get"] == 1
    assert dest.read_bytes() == data


def test_url_change_discards_bitmap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """换了 URL（指纹变了）→ 丢弃旧位图，不能续旧文件。"""
    import hashlib
    import json

    dest = tmp_path / "raw" / "r8.mp4"
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    meta = dest.with_name(dest.name + ".part.json")

    part.write_bytes(_payload()[:TOTAL])
    meta.write_text(
        json.dumps(
            {
                "url_sha256": hashlib.sha256(b"https://example.test/OLD.mp4").hexdigest(),
                "total_bytes": TOTAL,
                "chunk_bytes": CHUNK,
                "done": [0, 1, 2],
            }
        ),
        encoding="utf-8",
    )

    transport, counters = _make_transport()
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    result = fetch_replay("https://example.test/NEW.mp4", dest, chunk_bytes=CHUNK)

    assert result.resumed is False
    assert result.chunks_downloaded == 3  # 全部重下
    assert counters["get"] == 3


def test_verify_failure_keeps_part(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验回调抛异常 → 硬失败，.part 保留，不 rename 成正式文件。"""
    transport, _ = _make_transport()
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real_client(*a, transport=transport, **k))

    def boom(_path: Path) -> None:
        raise RuntimeError("解码失败：文件截断")

    dest = tmp_path / "raw" / "r9.mp4"
    with pytest.raises(DownloadError, match="校验失败"):
        fetch_replay("https://example.test/v.mp4", dest, chunk_bytes=CHUNK, verify=boom)

    assert not dest.exists()
    assert dest.with_name(dest.name + ".part").exists()
