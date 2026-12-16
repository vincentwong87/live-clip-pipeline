#!/usr/bin/env python
"""对账回填（ADR-042 决策 6）。

recheck 是「批量预填 → 人点发布 → 对账回填」三段式。人点发布后账本停
``PENDING``，缺「回填 ``platform_video_id`` + ``SUCCEEDED``」这一步。
本脚本补这一步。

流程：

1. 读上传账本里状态为 ``PENDING`` 的条目（**带 title** —— 匹配键）；
2. 连 9222（复用浏览器登录态），打开 ``/tiktokstudio/content`` 作品列表，
   提取每条的 ``19 位视频 ID`` + 链接文本；
3. 按 **title** 匹配作品列表：
   - **唯一匹配** → 回填 ``platform_video_id`` + 状态 ``SUCCEEDED``；
   - **匹配不上 / 唯一性存疑** → **保持 PENDING，列出交人**（不自动回填）。

为什么按 title 匹配（02 已查，ADR-042 决策 6 的原文「style_code 回退标题」
有瑕疵）：

- 账本 ``UploadRecord`` 有 ``style_code`` 但**没有 title** ⇒ 已补字段；
- 作品列表每条 ``<a href="/@账号/video/<19位ID>">``，链接文本 =
  **标题 + 描述 + hashtags 拼接**，**不含款号**；
- ⇒ ``style_code`` 在作品列表里找不到 ⇒ 唯一可行的桥梁是 **title**。

红线：

- **匹配不上绝不猜** —— 保持 PENDING + 列出交人（回填错了 = 账本说谎，
  影响后续判重与 D-3 删除回填）；
- **唯一性存疑不回填** —— 同名作品可能有多条（重发、改标题再发）；
- **只回填 PENDING** —— ``SUCCEEDED`` / ``SUBMITTED_UNVERIFIED`` 不动；
- **写操作零自动重试** —— 本脚本只对账，不重发任何东西。

用法::

    uv run python scripts/reconcile_upload.py \\
        --ledger data/ledger/upload.json \\
        --account my_account

退出码：
- 0 = 全部处理完（**含「有匹配不上」的正常情况** —— 那是交人清单，不是失败）
- 2 = 参数/IO 错误
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from liveclip.upload import UploadLedger, UploadRecord, UploadStatus

CONTENT_URL = "https://www.tiktok.com/tiktokstudio/content"

#: 匹配用的标题最短长度（字符）。⚠️ **太短的标题会误匹配** ——
#: 标题是作品列表链接文本的**前缀**，短标题（如「上新」）能命中一堆作品。
MIN_TITLE_LEN = 8


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="对账回填：PENDING → SUCCEEDED + video_id")
    parser.add_argument(
        "--ledger",
        default=Path("data/ledger/upload.json"),
        type=Path,
        help="上传账本 JSON 路径（默认 data/ledger/upload.json）",
    )
    parser.add_argument("--account", default=None, help="目标账号（默认取账本里的）")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将要回填什么，**不写账本**",
    )
    parser.add_argument(
        "--packaged-dir",
        default=None,
        type=Path,
        help=(
            "成片 meta 目录（默认 ``data/sessions/<session>/clips/_packaged``）—— "
            "用来给**账本里缺 title 的老记录**补 title"
        ),
    )
    parser.add_argument(
        "--edited-ledger",
        default=None,
        type=Path,
        help=("剪辑台账（默认 ``data/ledger/edited.json``）—— 用款号把台账记录对到成片 meta"),
    )
    return parser


def _read_content_list(port: int = 9222) -> list[dict[str, str]]:
    """读作品列表 → ``[{"id": "19位ID", "text": "链接文本"}, …]``。

    ⚠️ **复用浏览器登录态**（走 9222 CDP）—— 不自己登录、不碰凭据。

    :param port: CDP 端口
    :return: 作品列表；连不上返回空列表
    """
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/json/new?{CONTENT_URL}", method="PUT"
        )
        with urllib.request.urlopen(request, timeout=15) as resp:
            payload = json.load(resp)
    except (urllib.error.URLError, OSError, json.JSONDecodeError):
        return []

    tab_id = str(payload.get("id", ""))
    ws_url = str(payload.get("webSocketDebuggerUrl", ""))
    rows: list[dict[str, str]] = []
    ws = None
    try:
        from websocket import create_connection

        ws = create_connection(ws_url, timeout=30, suppress_origin=True)
        msg_id = 0

        def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
            nonlocal msg_id
            msg_id += 1
            ws.send(json.dumps({"id": msg_id, "method": method, "params": params}))
            while True:
                resp: dict[str, Any] = json.loads(ws.recv())
                if resp.get("id") == msg_id:
                    return resp

        # 等页面加载完
        deadline = time.time() + 40
        ready = False
        while time.time() < deadline:
            call("Runtime.evaluate", {"expression": "1", "returnByValue": True})
            time.sleep(1.0)
            probe = call(
                "Runtime.evaluate",
                {
                    "expression": (
                        "(() => { const b = document.body ? document.body.innerText : '';"
                        " return JSON.stringify({rs: document.readyState, len: b.length});"
                        "})()"
                    ),
                    "returnByValue": True,
                },
            )
            value = probe.get("result", {}).get("result", {}).get("value")
            if isinstance(value, str):
                data = json.loads(value)
                if data.get("rs") == "complete" and int(data.get("len", 0)) > 0:
                    ready = True
                    break
            time.sleep(0.5)
        if not ready:
            return []

        js = (
            "(() => {"
            " const as = Array.from(document.querySelectorAll('a'));"
            " const vids = as.filter(a => (a.getAttribute('href') || '').indexOf('/video/') >= 0);"
            " return JSON.stringify(vids.map(a => {"
            "   const href = a.getAttribute('href') || '';"
            "   const m = href.match(/video\\/(\\d+)/);"
            "   return {id: m ? m[1] : '', text: (a.innerText || '').trim()};"
            " }));"
            "})()"
        )
        out = call("Runtime.evaluate", {"expression": js, "returnByValue": True})
        value = out.get("result", {}).get("result", {}).get("value")
        if isinstance(value, str) and value:
            for item in json.loads(value):
                if isinstance(item, dict) and item.get("id"):
                    rows.append(
                        {
                            "id": str(item.get("id", "")),
                            "text": str(item.get("text", "")),
                        }
                    )
    except Exception:  # 取证脚本，任何异常都当「读不到」
        return []
    finally:
        if ws is not None:
            with contextlib.suppress(OSError):
                ws.close()
        # 关掉只读用的 tab（不留在浏览器里堆积）
        if tab_id:
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/json/close/{tab_id}", method="PUT"
                )
                with urllib.request.urlopen(request, timeout=5):
                    pass
            except (urllib.error.URLError, OSError):
                pass
    return rows


def _match(title: str, rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """按标题在作品列表里找匹配项。

    ⚠️ **必须用足够长的标题**（≥ ``MIN_TITLE_LEN``）—— 标题是链接文本的**前缀**，
    短标题能命中一堆无关作品。

    :return: 命中的作品列表（**可能多条** ⇒ 唯一性存疑）
    """
    title = title.strip()
    if len(title) < MIN_TITLE_LEN:
        return []
    needle = title.replace(" ", "")
    return [row for row in rows if needle in row["text"].replace(" ", "")]


def _record_by_key(ledger: UploadLedger) -> dict[tuple[str, str], UploadRecord]:
    return {record.key: record for record in ledger.records}


def _titles_from_packaged(packaged_dirs: list[Path], edited_ledger: Path) -> dict[str, str]:
    """从**成片 meta** 拿「款号 → 标题」。

    ⚠️ **为什么需要这条兜底**（2026-12-15 实测）：账本里的 ``title`` 是
    recheck 写进去的，而 **recheck 可能失败**（hashtag 联想间歇不触发，
    台账 T50）⇒ 失败的记录**根本没写进账本** ⇒ 账本里那条老记录
    的 title 仍是空。

    ⇒ 「标题的权威来源」其实是**成片 meta**（``_packaged/<key>.json`` 的
    ``title`` 字段），不是账本。剪辑台账用 ``sku`` 把 key 对上款号。

    :param packaged_dirs: 成片 meta 目录（可多个）
    :param edited_ledger: 剪辑台账（``{key: {sku: ...}}``）
    :return: ``{款号: 标题}``
    """
    out: dict[str, str] = {}
    if not edited_ledger.exists():
        return out
    try:
        edited = json.loads(edited_ledger.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    if not isinstance(edited, dict):
        return out

    for key, entry in edited.items():
        if not isinstance(entry, dict):
            continue
        sku = str(entry.get("sku", "") or "")
        if not sku:
            continue
        for packaged_dir in packaged_dirs:
            meta_path = packaged_dir / f"{key}.json"
            if not meta_path.exists():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict):
                continue
            title = str(meta.get("title", "") or "")
            if title:
                out[sku] = title
            break
    return out


#: 账本 scheduled_at 未带时区时的默认业务时区（+08:00，Asia/Shanghai）
_BUSINESS_TZ = timezone(timedelta(hours=8))


def _is_scheduled_in_future(scheduled_at: str, now: datetime) -> bool:
    """该条是否处于「定时预约未到点」（``pending + scheduled_at > now``）。

    - ``scheduled_at`` 为空 ⇒ ``False``（立即发布/未定时 ⇒ 照旧对账）；
    - 解析失败（格式脏）⇒ ``False``（**按空处理，不让一个脏字段卡住整批**）；
    - 无时区的字符串按业务时区 ``+08:00`` 解释；与带时区的 ``now`` 比较。
    """
    raw = (scheduled_at or "").strip()
    if not raw:
        return False
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=_BUSINESS_TZ)
    return when > now


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        ledger = UploadLedger.load(args.ledger)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[error] 读取账本失败: {exc}", file=sys.stderr)
        return 2

    pending = [r for r in ledger.records if r.status is UploadStatus.PENDING]
    if not pending:
        print("账本里没有 PENDING 条目 —— 无需对账。")
        return 0

    accounts = {r.account for r in pending}
    if args.account:
        accounts = {args.account}
    print(f"PENDING {len(pending)} 条（账号：{', '.join(sorted(accounts))}）")

    # ⚠️ **给缺 title 的记录补 title**（2026-12-15 实测）—— recheck 失败时
    # 账本根本没写进去 ⇒ 老记录的 title 是空的 ⇒ 从**成片 meta** 补
    # （成片 meta 才是标题的权威来源）。
    if args.packaged_dir is not None:
        packaged_dirs = [args.packaged_dir]
    else:
        packaged_dirs = sorted(Path("data/sessions").glob("*/clips/_packaged"))
    edited_path = args.edited_ledger or Path("data/ledger/edited.json")
    titles = _titles_from_packaged(packaged_dirs, edited_path)
    if titles:
        print(f"成片 meta 里取到 {len(titles)} 个款号的标题（用于补账本空 title）")

    rows = _read_content_list()
    if not rows:
        print(
            "[error] 读不到作品列表 —— 9222 没连上？或页面没加载完。账本未改动。",
            file=sys.stderr,
        )
        return 2
    print(f"作品列表读到 {len(rows)} 条（19 位 ID + 链接文本）")

    now_dt = datetime.now(UTC)
    now = now_dt.isoformat(timespec="seconds")
    filled: list[tuple[str, str, str]] = []
    unresolved: list[tuple[str, str, str]] = []
    scheduled_wait: list[tuple[str, str]] = []

    for record in pending:
        if args.account and record.account != args.account:
            continue
        title = record.title.strip() or titles.get(record.style_code, "")
        label = f"{record.style_code}（title={title!r}）"
        # ⚠️ **定时预约未到点 ⇒ 跳过**（ADR-042 决策 9）—— 预约视频也会出现在
        # 作品列表里（T27：预约即分配 video_id），命中就标 succeeded = 误标。
        # 预约中 = 派生值（pending + scheduled_at > now），不新增状态、不写账本。
        if _is_scheduled_in_future(record.scheduled_at, now_dt):
            scheduled_wait.append((label, record.scheduled_at))
            continue
        if not title:
            unresolved.append((label, "", "账本里没有 title —— 无法匹配"))
            continue
        hits = _match(title, rows)
        if len(hits) == 1:
            hit = hits[0]
            filled.append((record.style_code, title, hit["id"]))
            if not args.dry_run:
                ledger = ledger.with_record(
                    UploadRecord(
                        style_code=record.style_code,
                        source_sha256=record.source_sha256,
                        account=record.account,
                        status=UploadStatus.SUCCEEDED,
                        platform_video_id=hit["id"],
                        published_sha256=record.published_sha256,
                        scheduled_at=record.scheduled_at,
                        title=title,
                        message=(
                            f"对账回填：作品列表唯一匹配（title={title!r}） ⇒ video_id={hit['id']}"
                        ),
                        updated_at=now,
                    )
                )
        elif not hits:
            unresolved.append((label, "", "作品列表里找不到匹配"))
        else:
            ids = ", ".join(h["id"] for h in hits)
            unresolved.append((label, ids, f"匹配到 {len(hits)} 条（唯一性存疑）"))

    if not args.dry_run:
        ledger.save(args.ledger)

    print()
    if scheduled_wait:
        print(
            f"⏭ 定时预约未到点 {len(scheduled_wait)} 条（保持 PENDING，不标 succeeded；"
            "到点后再跑对账）："
        )
        for label, scheduled_at in scheduled_wait:
            print(f"   {label}  —— 计划发布 {scheduled_at}")
    if filled:
        print(f"✅ 已回填 {len(filled)} 条（款号 ↔ 19 位 ID）：")
        for style_code, title, video_id in filled:
            print(f"   {style_code}  {title}  →  {video_id}")
    if unresolved:
        print(f"⚠️ 未回填 {len(unresolved)} 条 —— **交人处理**（保持 PENDING）：")
        for label, ids, reason in unresolved:
            extra = f" 候选 {ids}" if ids else ""
            print(f"   {label}  —— {reason}{extra}")
    if args.dry_run:
        print("\n（dry-run：账本未改动）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
