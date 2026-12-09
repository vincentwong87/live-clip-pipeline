"""抓直播回放列表（CDP）→ ``data/live_list.json``。

**为什么必须用 CDP**（RES-007 §3/§5，ADR-018 决策 2）：
列表页在 Seller Center 里 JS 渲染 + 需登录态，纯 httpx 爬不了；
扩展模式缺 JS 执行 + 网络抓包，「拿回放 URL」做不成。
CDP（连 ``localhost:9222``）全链路已现场验证通过。

**边界**（ADR-004 决策 4 风控红线，写进代码不靠人记得）：
- 只读：不点任何写操作按钮（含「下载」按钮 —— 只借道取 URL，不触发浏览器下载）
- 不自动登录：连不上 / 未登录 → 硬失败停止 + 提示人工处理
- 不导出 cookie：登录态由本机 Chrome profile 承载

**Chrome 启动 + 登录由人做**（docs/README.md「运行前置」）：本脚本**不负责**
起 Chrome、不复制 profile、不登录，连不上 9222 即报错提示。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from websocket import create_connection

from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE

__all__ = ["main"]

#: CDP 调试端口（Chrome 以 ``--remote-debugging-port=9222`` 启动）
CDP_PORT = 9222
#: ``--date`` 格式：8 位数字 ``YYYYMMDD``
DATE_RE = re.compile(r"^\d{8}$")
#: 直播历史记录页
LIST_URL = "https://shop.tiktok.com/streamer/compass/live-details/view"
#: 直播大屏页（回放播放器在这里）
OVERVIEW_URL = "https://shop.tiktok.com/workbench/live/overview?room_id={room_id}&region=SG"

#: 场次ID：19 位数字（RES-007 §2 实测两处一致：列表页「场次ID」= URL 的 room_id）
REPLAY_ID_RE = re.compile(r"^ID:\s*(\d{19})$")
#: 列表页开始时间格式实测为 ``20:54 2026/12/7``
STARTED_AT_RE = re.compile(r"(\d{1,2}):(\d{2})\s+(\d{4})/(\d{1,2})/(\d{1,2})")


def _get_tabs() -> list[dict[str, Any]]:
    """列出 CDP 目标页。"""
    with urllib.request.urlopen(f"http://localhost:{CDP_PORT}/json", timeout=5) as resp:
        payload = json.load(resp)
    return [t for t in payload if t.get("type") == "page"]


def _connect(ws_url: str) -> Any:
    """连上 CDP WebSocket。

    ⚠️ ``suppress_origin=True`` 是硬要求：Chrome 136+ 校验 Origin，
    不抑制会直接 403（RES-007 §5）。
    """
    return create_connection(ws_url, timeout=30, suppress_origin=True)


def _send(ws: Any, msg_id: int, method: str, params: dict[str, Any]) -> None:
    ws.send(json.dumps({"id": msg_id, "method": method, "params": params}))


def _await_id(ws: Any, msg_id: int, timeout: float = 30.0) -> dict[str, Any] | None:
    """等某条带 id 的 CDP 响应。超时/断开返回 None。"""
    ws.settimeout(timeout)
    while True:
        try:
            msg = json.loads(ws.recv())
        except Exception:
            return None
        if msg.get("id") == msg_id:
            return msg


def _evaluate(ws_url: str, expression: str) -> Any:
    """在目标页执行 JS 并取回 ``returnByValue`` 结果。"""
    ws = _connect(ws_url)
    try:
        _send(ws, 1, "Runtime.evaluate", {"expression": expression, "returnByValue": True})
        resp = _await_id(ws, 1, timeout=30.0)
    finally:
        ws.close()
    if resp is None:
        return None
    return resp.get("result", {}).get("result", {}).get("value")


#: 列表页提取脚本。
#:
#: 结构（2026-12-09 实测探明，非猜测）：
#: - 行 = ``table tbody tr``
#: - 场次ID = 行内文本匹配 ``^ID:\s*\d{19}$`` 的 span
#: - 标题 = 第 1 个 td（``td[0]``）里**不含 ID** 的那一行
#: - 开始时间 = 第 2 个 td（``td[1]``）文本里的 ``20:54 2026/12/7``
_EXTRACT_JS = r"""
(() => {
  const rows = Array.from(document.querySelectorAll('table tbody tr'));
  const out = [];
  for (const tr of rows) {
    const tds = Array.from(tr.querySelectorAll('td'));
    if (tds.length < 2) continue;
    const idSpan = Array.from(tr.querySelectorAll('span'))
      .find(x => /^ID:\s*\d{19}$/.test((x.textContent || '').trim()));
    if (!idSpan) continue;
    const replayId = idSpan.textContent.trim().replace(/^ID:\s*/, '');
    const c0 = (tds[0].innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    const title = c0.find(line => !/^ID:\s*\d{19}$/.test(line)) || '';
    const c1 = (tds[1].innerText || '');
    const tm = c1.match(/(\d{1,2}):(\d{2})\s+(\d{4})\/(\d{1,2})\/(\d{1,2})/);
    const startedAtRaw = tm ? tm[0].trim() : '';
    out.push({replay_id: replayId, title: title, started_at_raw: startedAtRaw});
  }
  return JSON.stringify(out);
})()
"""


def _parse_started_at(raw: str) -> str:
    """``20:54 2026/12/7`` → ``2026-12-07 20:54:00``；解析不了就置空。"""
    match = STARTED_AT_RE.search(raw)
    if not match:
        return ""
    hour, minute, year, month, day = match.groups()
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d} {int(hour):02d}:{minute}:00"


def _find_host_tab() -> dict[str, Any] | None:
    """找一个已登录 Seller Center 的页面 tab 作宿主。"""
    for tab in _get_tabs():
        if "shop.tiktok.com" in tab.get("url", ""):
            return tab
    return None


def _extract_rows(ws_url: str) -> list[dict[str, str]]:
    """读列表页的行数据。"""
    value = _evaluate(ws_url, _EXTRACT_JS)
    if not value:
        return []
    try:
        rows = json.loads(value)
    except json.JSONDecodeError:
        return []
    result: list[dict[str, str]] = []
    for row in rows:
        result.append(
            {
                "replay_id": str(row.get("replay_id", "")),
                "title": str(row.get("title", "")),
                "started_at": _parse_started_at(str(row.get("started_at_raw", ""))),
            }
        )
    return result


def _sniff_m3u8(ws_url: str, *, wait: float = 20.0) -> tuple[str, list[str]]:
    """开 Network 抓包，取该场次回放主清单 URL。

    流程照已验证的 ``/tmp/cdp_sniff.py``：``Network.enable`` → ``Page.reload``
    → 收事件 ≤20s，收集所有媒体请求 URL。

    :return: ``(主清单 URL, 全部媒体请求 URL 列表)``；没抓到时主清单为空串
    """
    ws = _connect(ws_url)
    media_urls: list[str] = []
    try:
        _send(ws, 1, "Network.enable", {})
        _send(ws, 2, "Page.reload", {"ignoreCache": False})
        deadline = time.time() + wait
        ws.settimeout(2.0)
        while time.time() < deadline:
            try:
                msg = json.loads(ws.recv())
            except Exception:
                continue
            if msg.get("method") == "Network.requestWillBeSent":
                url = msg.get("params", {}).get("request", {}).get("url", "")
                if url and url not in media_urls:
                    media_urls.append(url)
            elif msg.get("method") == "Network.responseReceived":
                resp = msg.get("params", {}).get("response", {})
                url = resp.get("url", "")
                mime = resp.get("mimeType", "")
                if url and ("mpegurl" in mime or "video" in mime) and url not in media_urls:
                    media_urls.append(url)
    finally:
        ws.close()

    m3u8s = [u for u in media_urls if ".m3u8" in u.lower()]
    with_download = [u for u in m3u8s if "download=true" in u.lower()]
    if with_download:
        return with_download[0], media_urls
    if m3u8s:
        return m3u8s[0], media_urls
    return "", media_urls


def _date_span(rows: list[dict[str, str]]) -> str:
    """列出 ``rows`` 覆盖的日期（去重排序），用于「该日期无回放」的提示。"""
    days = sorted(
        {row.get("started_at", "")[:10] for row in rows if row.get("started_at", "")}
    )
    return "、".join(days) if days else "(无时间信息)"


def _filter_by_date(
    rows: list[dict[str, str]], date: str
) -> list[dict[str, str]]:
    """按 ``YYYYMMDD`` 过滤行。

    比对口径：``started_at[:10].replace("-", "") == date``。
    ``started_at`` 为空（页面没给时间）的行不匹配任何日期。
    """
    return [
        row
        for row in rows
        if row.get("started_at", "")[:10].replace("-", "") == date
    ]


def _select_one(rows: list[dict[str, str]]) -> dict[str, str] | None:
    """从候选行里单选一场（ADR-018 决策 7 形态 B）。

    - 1 场 → 直接选它
    - 多场 → 打印 1-based 编号列表，读 stdin；非法输入（非数字/越界）重新提示

    :return: 选中的行；stdin 关闭（EOF）时返回 None
    """
    if len(rows) == 1:
        return rows[0]

    print(f"\n该日期有 {len(rows)} 场，请单选（输入编号）：")
    for index, row in enumerate(rows, start=1):
        print(
            f"  {index}) {row['replay_id']}  {row['started_at']}  {row['title']}"
        )

    while True:
        try:
            raw = input("编号：").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消选择。")
            return None
        if not raw.isdigit():
            print("  输入无效：请输入数字编号。")
            continue
        choice = int(raw)
        if not (1 <= choice <= len(rows)):
            print(f"  编号越界：请输入 1–{len(rows)}。")
            continue
        return rows[choice - 1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="CDP 抓直播回放列表 → data/live_list.json",
    )
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument(
        "--out",
        default=None,
        type=Path,
        help="输出文件（默认 <root>/live_list.json）",
    )
    parser.add_argument(
        "--wait",
        default=20.0,
        type=float,
        help="每场抓 m3u8 的等待秒数（默认 20）",
    )
    parser.add_argument(
        "--date",
        default=None,
        type=str,
        help="按日期单选（格式 YYYYMMDD，如 20261207）。省略 = 抓全部场次",
    )
    args = parser.parse_args(argv)

    if args.date is not None and not DATE_RE.match(args.date):
        print(
            f"参数错误：--date 格式应为 YYYYMMDD（如 20261207），收到 {args.date!r}。",
            file=sys.stderr,
        )
        return EXIT_USAGE

    try:
        _get_tabs()
    except (urllib.error.URLError, OSError) as exc:
        print(
            f"硬失败：连不上 Chrome 调试端口 {CDP_PORT}（{exc}）。\n"
            "请先手动启动 Chrome 并登录 Seller Center，命令见 docs/README.md「运行前置」：\n"
            '  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \\\n'
            '    --remote-debugging-port=9222 --user-data-dir="$HOME/chrome-automation" '
            "--restore-last-session",
            file=sys.stderr,
        )
        return EXIT_FAILED

    host = _find_host_tab()
    if host is None:
        print(
            "硬失败：没找到已登录 Seller Center 的页面 tab。\n"
            "请在 Chrome 里登录 Seller Center 并打开任意 TikTok Shop 页（脚本不负责登录）。",
            file=sys.stderr,
        )
        return EXIT_FAILED

    ws_url = host["webSocketDebuggerUrl"]
    print(f"宿主 tab：{host.get('title', '')} -> {host.get('url', '')}")

    print(f"导航到列表页：{LIST_URL}")
    ws = _connect(ws_url)
    try:
        _send(ws, 1, "Page.navigate", {"url": LIST_URL})
        _await_id(ws, 1, timeout=15.0)
    finally:
        ws.close()
    time.sleep(7)  # 等 JS 渲染

    rows = _extract_rows(ws_url)
    if not rows:
        print("硬失败：列表页没读到任何行（页面可能没登录或结构变了）。", file=sys.stderr)
        return EXIT_FAILED
    print(f"读到 {len(rows)} 场：")
    for row in rows:
        print(f"  - {row['replay_id']}  {row['started_at']}  {row['title']}")

    # ── --date：先过滤再单选，**只对选中的场抓 m3u8** ────────────────
    # （每场抓 m3u8 要 20s，对不选的场白抓是纯浪费）
    targets = rows
    if args.date is not None:
        targets = _filter_by_date(rows, args.date)
        if not targets:
            print(
                f"该日期无回放：{args.date}（列表页当前 {len(rows)} 场，日期范围 "
                f"{_date_span(rows)}）。",
                file=sys.stderr,
            )
            return EXIT_FAILED
        print(f"\n日期 {args.date} 命中 {len(targets)} 场。")
        picked = _select_one(targets)
        if picked is None:
            return EXIT_USAGE
        targets = [picked]
        print(f"已选定：{picked['replay_id']}  {picked['started_at']}  {picked['title']}")

    records: list[dict[str, str]] = []
    for row in targets:
        replay_id = row["replay_id"]
        print(f"\n[{replay_id}] 打开大屏页抓 m3u8 …")
        ws = _connect(ws_url)
        try:
            _send(ws, 1, "Page.navigate", {"url": OVERVIEW_URL.format(room_id=replay_id)})
            _await_id(ws, 1, timeout=15.0)
        finally:
            ws.close()
        time.sleep(6)  # 等播放器起来

        m3u8, media_urls = _sniff_m3u8(ws_url, wait=args.wait)
        if not m3u8:
            print(
                f"⚠️ 跳过 {replay_id}：{args.wait:.0f}s 内没抓到 .m3u8。"
                f"本次共抓到 {len(media_urls)} 条媒体请求。",
                file=sys.stderr,
            )
            continue

        record = {
            "replay_id": replay_id,
            "m3u8_url": m3u8,
            "title": row["title"],
            "started_at": row["started_at"],
        }
        records.append(record)
        print(f"  ✅ m3u8：{m3u8[:110]}")

    if not records:
        print("\n硬失败：一场都没抓到 m3u8。", file=sys.stderr)
        return EXIT_FAILED

    out_path = args.out or (args.root / "live_list.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"\n已写入 {out_path}（{len(records)} 条）")

    # 下载是几十分钟的长任务，**不内置**（ADR-018 决策 7 形态 B）：
    # 抓列表与下载解耦，各自可独立重跑。
    for record in records:
        print(
            "下载命令：\n"
            f"  uv run python scripts/download_replay.py "
            f"--replay-id {record['replay_id']} --url \"{record['m3u8_url']}\""
        )
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
