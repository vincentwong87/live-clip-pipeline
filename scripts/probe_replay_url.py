#!/usr/bin/env python3
"""回放 URL 探测诊断：一次跑完「方法 × UA」组合，定位服务端到底拒绝什么。

**为什么需要它**：下载失败时只看到一个状态码，无法区分是 URL 过期、UA 被拒、
HEAD 方法被拒、还是出口 IP 被封。本脚本把组合矩阵一次跑完并打印关键响应头，
让定位不再靠猜。

用法::

    LIVECLIP_REPLAY_URL="..." uv run python scripts/probe_replay_url.py
    uv run python scripts/probe_replay_url.py --url "..."

退出码：0 = 至少一种组合拿到可用响应；1 = 全部失败；2 = 参数错误。
"""

from __future__ import annotations

import argparse
import os
import sys

import httpx

URL_ENV = "LIVECLIP_REPLAY_URL"

UA_BROWSER = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
UA_CURL = "curl/8.7.1"
UA_LIB = "python-httpx/0.29.0"

#: 关心的响应头（用于判断是否支持分片、文件多大、谁在拒绝）
INTERESTING_HEADERS = (
    "content-length",
    "content-range",
    "accept-ranges",
    "content-type",
    "server",
    "via",
    "x-cache",
)


def _describe(resp: httpx.Response) -> str:
    lines = [f"    状态码      {resp.status_code}"]
    for name in INTERESTING_HEADERS:
        value = resp.headers.get(name)
        if value:
            lines.append(f"    {name:<12}{value}")
    if resp.status_code >= 400:
        # 错误响应体常含 CDN 的拒绝原因（如 Akamai 的 Reference 编号）
        snippet = resp.text[:300].replace("\n", " ").strip()
        if snippet:
            lines.append(f"    响应体      {snippet}")
    return "\n".join(lines)


def _run_case(client: httpx.Client, label: str, method: str, url: str, ua: str) -> bool:
    """跑一个组合并打印结果。返回是否拿到了可用响应（2xx）。"""
    headers = {"User-Agent": ua}
    if method == "GET":
        headers["Range"] = "bytes=0-0"
    print(f"\n[{label}] {method}  UA={ua[:40]}")
    try:
        resp = client.request(method, url, headers=headers)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        print(f"    传输失败    {type(exc).__name__}: {exc}")
        return False
    print(_describe(resp))
    return 200 <= resp.status_code < 300


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="回放 URL 探测诊断（方法 × UA 矩阵）")
    parser.add_argument("--url", default=None, help=f"回放直链；省略则读环境变量 {URL_ENV}")
    parser.add_argument("--timeout", type=float, default=20.0, help="单次请求超时秒数（默认 20）")
    args = parser.parse_args(argv)

    url = args.url or os.environ.get(URL_ENV)
    if not url:
        print(f"参数错误：未提供 URL。请用 --url 或设置环境变量 {URL_ENV}", file=sys.stderr)
        return 2

    print(f"URL 长度 {len(url)} 字符（签名 URL 不打印，避免凭据泄漏）")

    cases: list[tuple[str, str, str]] = [
        ("1", "HEAD", UA_CURL),
        ("2", "HEAD", UA_BROWSER),
        ("3", "HEAD", UA_LIB),
        ("4", "GET", UA_CURL),
        ("5", "GET", UA_BROWSER),
        ("6", "GET", UA_LIB),
    ]

    any_ok = False
    with httpx.Client(timeout=args.timeout, follow_redirects=True) as client:
        for label, method, ua in cases:
            if _run_case(client, label, method, url, ua):
                any_ok = True

    print("\n" + "=" * 60)
    if any_ok:
        print("结论：至少一种组合可用 —— 记下它对应的「方法 + UA」，下载即可跑通。")
        return 0
    print("结论：全部组合失败。")
    print("  · 全部 403/401 → URL 已过期，去浏览器重新播放并复制新 URL")
    print("  · 全部 5xx     → 出口 IP 被 CDN 限流，换网络（如手机热点）再试")
    return 1


if __name__ == "__main__":
    sys.exit(main())
