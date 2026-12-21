"""TikTok Studio 发布自动化（ADR-042 决策 1/2 + STD-009 机制唯一权威）。

**这一层只管「浏览器里的动作」** —— 幂等账本 / 回读回填在 :mod:`liveclip.upload`，
两边通过 :class:`PublishResult` 交接。

五个动作（机制照 STD-009 §2 逐条实现，**不重新调研**）：

| # | 动作 | 机制 | 本模块入口 |
|---|---|---|---|
| 1 | 选文件 | CDP ``DOM.setFileInputFiles`` 注入隐藏 input | :func:`select_file` |
| 2 | 填 caption | Selection API 全选 → ``Input.insertText`` 覆盖 | :func:`fill_caption` |
| 3 | hashtag 点选 | ``Input.insertText(" #词")`` → 等候选 → **真实鼠标点击** | :func:`fill_caption`（内含） |
| 4 | 定时发布 | 点「预约发布」label → 弹层两个 ``[role=listbox]`` | :func:`set_schedule` |
| 5 | 点发布 | 点 ``button`` innerText 精确「预约发布」 | :func:`click_publish` |

**红线**：

- **不脱浏览器直调业务 API**（ADR-015 决策 7）—— 一切都在页面上做。
- **不负责起 Chrome / 登录**（STD-009 §1）—— 连不上 9222 即报错交人工。
- **写操作零自动重试**（spec §3.4）—— 回读失败 ⇒ ``SUBMITTED_UNVERIFIED``，不重发。
- **上传页不刷新**（2026-12-14 用户指示）—— 刷新会弹「过往编辑的视频未保存」
  模态框挡住一切交互；需要重置状态时**关掉页面重开**，不刷新。

**开关区处置**（STD-009 §4）：「AI 生成的内容」**固定开**（封面是 AI 重绘、文案 LLM 写，
必须披露）；「披露作品内容」**保持关**（自营不发商业合作）；其余保持默认不动。
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from websocket import create_connection

__all__ = [
    "PUBLISH_MODES",
    "PublishError",
    "PublishResult",
    "TikTokPublisher",
    "build_caption",
]

#: CDP 调试端口（Chrome 以 ``--remote-debugging-port=9222`` 启动）
CDP_PORT = 9222

#: TikTok Studio 上传页
UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload?from=creator_center&tab=video"

#: 发布 mode（ADR-042 决策 2）。
#:
#: - ``recheck``（默认）：停在点发布前，回显表单给人看
#: - ``auto``：带 ``--confirm`` 才点发布
PUBLISH_MODES: tuple[str, ...] = ("recheck", "auto")

#: 草稿恢复框的关键字（「过往编辑的视频未保存。继续编辑？」）
DRAFT_KEYWORD = "过往编辑的视频未保存"

#: 二次确认框的关键字（「放弃此次发布？」）—— 点了第一个「放弃」之后才弹
ABANDON_KEYWORD = "放弃此次发布"


class PublishError(RuntimeError):
    """发布环节失败（连不上浏览器 / 页面结构变了 / 回读不到）。"""


@dataclass(slots=True)
class PublishResult:
    """一次发布尝试的结果。

    :param style_code: 款号
    :param title: **发布标题**（caption 首行）—— 对账回填的匹配键
    :param source_sha256: 开拍原片 hash（幂等身份）
    :param published_sha256: 待发布文件 hash（只记不判）
    :param mode: 实际跑的 mode
    :param status: ``succeeded`` / ``submitted_unverified`` / ``failed`` / ``pending``
    :param platform_video_id: 回读到的平台视频 ID
    :param caption: 实际写入的 caption 全文
    :param hashtags: 实际点选成功的话题词
    :param scheduled_at: 实际设置的定时发布时间
    :param location: 实际填入的发布位置（STD-009 §3.3）
    :param screenshot: 发布前截图路径（auto 模式的兜底证据）
    :param message: 描述
    :param readback: 回读原文（留痕）
    """

    style_code: str = ""
    title: str = ""
    source_sha256: str = ""
    published_sha256: str = ""
    mode: str = "recheck"
    status: str = "pending"
    platform_video_id: str = ""
    caption: str = ""
    hashtags: tuple[str, ...] = ()
    scheduled_at: str = ""
    location: str = ""
    screenshot: str = ""
    message: str = ""
    readback: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "style_code": self.style_code,
            "title": self.title,
            "source_sha256": self.source_sha256,
            "published_sha256": self.published_sha256,
            "mode": self.mode,
            "status": self.status,
            "platform_video_id": self.platform_video_id,
            "caption": self.caption,
            "hashtags": list(self.hashtags),
            "scheduled_at": self.scheduled_at,
            "location": self.location,
            "screenshot": self.screenshot,
            "message": self.message,
            "readback": dict(self.readback),
        }


def build_caption(title: str, description: str, hashtags: list[str] | None = None) -> str:
    """拼 caption 正文（**不含 hashtag** —— hashtag 走点选，不能拼进正文）。

    :param title: 主标题（**非空是硬校验**，ADR-015 决策 4）
    :param description: 描述正文
    :param hashtags: 话题词 —— **只走 hashtag 点选通道**，**不拼进正文**；
        这里只做「非空列表」的形状校验，正文里一个字都不加。
    :raises PublishError: title 为空
    """
    if hashtags is not None and not isinstance(hashtags, list):
        raise PublishError(f"hashtags 必须是列表，得到 {type(hashtags).__name__}")
    title = title.strip()
    if not title:
        raise PublishError("title 为空 —— **不编造文案**（ADR-015 决策 4）")
    parts = [title]
    desc = description.strip()
    if desc:
        parts.append(desc)
    return "\n\n".join(parts)


def _round_to_schedule_slot(when: datetime) -> datetime:
    """把目标时间取整到**页面定时槽**（分钟向下取整到 5 的倍数，秒/微秒归零）。

    页面时间 picker 的分钟档步长 5（STD-009 §2.4）⇒ ``--at 20:03`` 页面上
    实际只能选到 20:00。返回值必须用取整后的时间 —— 否则账本记 20:03、
    页面/实际发布是 20:00（2026-12-21 发现的账本不一致）。保留 ``tzinfo``。
    """
    minute = (when.minute // 5) * 5
    return when.replace(minute=minute, second=0, microsecond=0)


class TikTokPublisher:
    """TikTok Studio 发布器（CDP）。

    ⚠️ **不负责起 Chrome / 登录**（STD-009 §1）—— 连不上 9222 即报错交人工。
    """

    def __init__(
        self,
        *,
        port: int = CDP_PORT,
        timeout: float = 30.0,
        hashtag_wait: float = 2.5,
    ) -> None:
        """
        :param port: CDP 端口
        :param timeout: 单条 CDP 命令超时（秒）
        :param hashtag_wait: hashtag 候选异步加载等待（秒）——
            STD-009 §2.3 实测「约 2.5s」
        """
        self.port = port
        self.timeout = timeout
        self.hashtag_wait = hashtag_wait
        self._ws: Any = None
        self._msg_id = 0
        self._tab_id = ""
        self._discard_draft = True

    # ── 连接 ──────────────────────────────────────────────────────────

    def open_tab(self, *, url: str = UPLOAD_URL, discard_draft: bool = True) -> str:
        """开一个新的上传页 tab 并连上。

        ⚠️ **不刷新已有页面**（2026-12-14 用户指示）—— 刷新会弹
        「过往编辑的视频未保存」模态框挡住一切交互 ⇒ 需要重置就**关掉重开**。

        ⚠️ **「过往编辑的视频未保存」模态框每次都会弹**（只要账号里有草稿）——
        它会**吃掉焦点**（编辑器失焦 ⇒ hashtag 候选不触发），
        叠加 Draft.js 失焦下的反复 insertText ⇒ **React state 崩**
        （页面显示「出错了请重试」）。⇒ **开 tab 后必须先点「放弃」**。

        :param discard_draft: True = 自动点「放弃」丢弃上次未保存的草稿。
            False = 遇到草稿模态框就报错停（**不毁掉人正在编辑的草稿**）。
        :return: tab id
        :raises PublishError: 连不上 9222 / 建 tab 失败
        """
        self._ensure_browser()
        try:
            request = urllib.request.Request(
                f"http://localhost:{self.port}/json/new?{url}",
                method="PUT",
            )
            with urllib.request.urlopen(request, timeout=10) as resp:
                payload = json.load(resp)
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            raise PublishError(f"新建上传页失败 —— {exc}") from exc
        self._tab_id = str(payload.get("id", ""))
        self._connect(str(payload.get("webSocketDebuggerUrl", "")))
        self._discard_draft = discard_draft
        # ⚠️ **清草稿失败即停**（2026-12-15）—— 返回值不能丢：
        # 清不干净还往下跑 ⇒ 焦点被模态框吃掉 ⇒ selectAll 选中 body 全文
        # ⇒ 正文写不进去 ⇒ 重试又开新 tab ⇒ 草稿框越堆越多 ⇒ 死循环。
        if not self.dismiss_draft_modal(discard=discard_draft):
            raise PublishError(
                "清草稿超时 —— 页面还有模态框残留，报错停，不继续（避免越开越多 tab）"
            )
        return self._tab_id

    def dismiss_draft_modal(self, *, discard: bool = True, timeout: float = 20.0) -> bool:
        """**清草稿**（幂等收敛）：点掉「草稿恢复框」+「二次确认框」，直到页面干净。

        ⚠️ **这里有两个框，不是一个**（2026-12-15 实测钉死）：
        点完「过往编辑的视频未保存。继续编辑？→ 放弃」之后，TikTok **还会再弹**
        一个「放弃此次发布？」二次确认框。第二个框没人管 ⇒ 一直挡在页面上。

        后果链（现场实锤：5 个 upload tab 全卡在这个框上）：

        1. 二次确认框吃掉焦点 ⇒ ``activeElement`` 一直是 ``TUXModal``；
        2. ``execCommand('selectAll')`` 全选的是 **body 全文**（710 字符），
           不是编辑器内容（38 字符）；
        3. ``insertText`` 全落空 ⇒ ``set_caption`` 回读仍是文件名；
        4. 上层重试又开新 tab ⇒ 草稿框越堆越多 ⇒ **死循环**。

        ✅ **三条硬约束**（本方法的实现目标）：

        1. **幂等收敛** —— 返回时页面必须干净（两个关键字都不在 body 里）；
        2. **有界重试** —— 所有点「放弃」循环都有 ``deadline``，超时 ``return False``；
        3. **失败即停** —— 返回 False 时**上层必须报错停**（不重试开新 tab）。

        :param discard: True = 点「放弃」（丢弃旧草稿）；False = 报错停
        :param timeout: 总超时（秒）
        :return: True = 页面已干净；False = 超时（页面仍有模态框残留）
        :raises PublishError: ``discard=False`` 且模态框在（**不自动毁草稿**）
        """
        # ⚠️ **必须先等页面加载完**（2026-12-15 实测）——
        # 刚建 tab 时 body 还是空的，此时判断「模态框不在」是**假阴性**：
        # 模态框是页面渲染完才弹的 ⇒ 直接返回 ⇒ 模态框留在页面上。
        self._wait_page_ready(timeout=30.0)
        deadline = time.time() + timeout
        while time.time() < deadline:
            body = self.evaluate("document.body ? document.body.innerText : ''")
            body = body if isinstance(body, str) else ""
            has_draft = DRAFT_KEYWORD in body
            has_abandon = ABANDON_KEYWORD in body
            if not has_draft and not has_abandon:
                return True  # 两个判据都消失 ⇒ 干净，收敛成功

            if not discard:
                raise PublishError(
                    "页面弹着草稿/二次确认模态框 —— "
                    "**不自动丢弃你的草稿**（--discard-draft 才丢）。"
                    "请人工处理，或显式授权丢弃"
                )

            # 优先点【当前挡路】的框：二次确认框在最上层，先处理它；
            # 否则处理草稿恢复框。
            keyword = ABANDON_KEYWORD if has_abandon else DRAFT_KEYWORD
            pos = self._find_discard_button_in_modal(keyword)
            if pos is None or float(pos.get("w", 0)) <= 0:
                time.sleep(0.5)
                continue
            self.click(float(pos["x"]), float(pos["y"]))
            time.sleep(1.0)
            # ⚠️ **不 return** —— 回到循环顶部重新评估，直到两个框都消失
        return False  # 超时（有界重试的边界）

    def _find_discard_button_in_modal(self, keyword: str) -> dict[str, Any] | None:
        """在**指定关键字的那个框内**找「放弃」按钮（**不能全局 find**）。

        ⚠️ **两个框都有「放弃」按钮** —— 全局
        ``querySelectorAll('button').find(innerText==='放弃')`` 会选中**第一个**
        （草稿恢复框的）⇒ 点错框 ⇒ 二次确认框消不掉 ⇒ 继续死循环。

        :param keyword: 框上的关键字（「放弃此次发布」/「过往编辑的视频未保存」）
        :return: ``{"x":…, "y":…, "w":…, "h":…}``；找不到返回 None
        """
        raw = self.evaluate(
            "(() => {"
            " const KEY = " + json.dumps(keyword, ensure_ascii=False) + ";"
            " const cands = [...document.querySelectorAll("
            '   \'.TUXModal, [class*="modal"], [role="dialog"]\')];'
            " let scope = cands.find(m => (m.innerText || '').includes(KEY));"
            " if (!scope) {"
            "   const bs = [...document.querySelectorAll('button')]"
            "     .filter(b => (b.innerText || '').trim() === '放弃');"
            "   for (const b of bs) {"
            "     let el = b, k = 0;"
            "     while (el && k < 8) {"
            "       if ((el.innerText || '').includes(KEY)) { scope = el; break; }"
            "       el = el.parentElement; k++;"
            "     }"
            "     if (scope) break;"
            "   }"
            " }"
            " if (!scope) return '';"
            " const bs = [...scope.querySelectorAll('button')];"
            " const b = bs.find(x => (x.innerText || '').trim() === '放弃')"
            "   || bs.find(x => (x.innerText || '').trim().includes('放弃'));"
            " if (!b) return '';"
            " const r = b.getBoundingClientRect();"
            " return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,"
            "   w: r.width, h: r.height});"
            "})()"
        )
        if not isinstance(raw, str) or not raw:
            return None
        return cast("dict[str, Any]", json.loads(raw))

    def _wait_page_ready(self, *, timeout: float = 30.0) -> None:
        """等页面**真的加载完**（``document.readyState == complete`` 且 body 非空）。

        ⚠️ **必须有这一步** —— 刚建 tab 时页面还是白屏，
        此时对 DOM 的任何判断都是**假阴性**（草稿模态框会被漏掉）。
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw = self.evaluate(
                "(() => {"
                " const b = document.body ? document.body.innerText : '';"
                " return JSON.stringify({rs: document.readyState, len: b.length});"
                "})()"
            )
            data = json.loads(raw) if isinstance(raw, str) else {}
            if data.get("rs") == "complete" and int(data.get("len", 0)) > 0:
                return
            time.sleep(0.5)
        raise PublishError(f"页面加载超时（{timeout:.0f}s）—— readyState 没到 complete")

    @property
    def tab_id(self) -> str:
        """当前 tab 的 CDP target id（空 = 没连上）。"""
        return self._tab_id

    def close_tab(self) -> None:
        """关掉当前 tab（**代替刷新**做状态重置）。"""
        self._close_ws()
        if self._tab_id:
            self.close_tab_by_id(self._tab_id)

    def close_tab_by_id(self, tab_id: str) -> None:
        """按 CDP target id 关 tab（**不管它是不是当前 tab**）。

        :param tab_id: ``/json/list`` 里的 target id
        """
        if not tab_id:
            return
        try:
            request = urllib.request.Request(
                f"http://localhost:{self.port}/json/close/{tab_id}",
                method="PUT",
            )
            with urllib.request.urlopen(request, timeout=5):
                pass
        except (urllib.error.URLError, OSError):
            pass
        if self._tab_id == tab_id:
            self._tab_id = ""

    def list_upload_tabs(self) -> list[tuple[str, str]]:
        """列出浏览器里**所有** TikTok Studio 上传页 tab。

        :return: ``[(tab_id, url), …]``；连不上浏览器返回空列表
        """
        try:
            with urllib.request.urlopen(
                f"http://localhost:{self.port}/json/list", timeout=5
            ) as resp:
                payload = json.load(resp)
        except (urllib.error.URLError, OSError, json.JSONDecodeError):
            return []
        out: list[tuple[str, str]] = []
        for entry in payload if isinstance(payload, list) else []:
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url") or "")
            if "tiktokstudio/upload" not in url:
                continue
            tab_id = str(entry.get("id") or "")
            if tab_id:
                out.append((tab_id, url))
        return out

    def _ensure_browser(self) -> None:
        """确认 9222 活着（不负责起 Chrome）。"""
        try:
            with urllib.request.urlopen(
                f"http://localhost:{self.port}/json/version", timeout=5
            ) as resp:
                resp.read()
        except (urllib.error.URLError, OSError) as exc:
            raise PublishError(
                f"连不上 Chrome 调试端口 {self.port}（{exc}）。\n"
                "**本模块不负责起 Chrome / 登录**（STD-009 §1）——\n"
                "请先手动启动 Chrome 并登录 Seller Center：\n"
                '  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \\\n'
                '    --remote-debugging-port=9222 --user-data-dir="$HOME/chrome-automation" '
                "--restore-last-session"
            ) from exc

    def _connect(self, ws_url: str) -> None:
        """连 CDP WebSocket。

        ⚠️ ``suppress_origin=True`` 是硬要求：Chrome 136+ 校验 Origin，
        不抑制会 403（RES-009 §2.1）。
        """
        self._close_ws()
        try:
            self._ws = create_connection(ws_url, timeout=self.timeout, suppress_origin=True)
        except OSError as exc:
            raise PublishError(f"连 CDP WebSocket 失败 —— {exc}") from exc

    def _close_ws(self) -> None:
        if self._ws is not None:
            with contextlib.suppress(OSError):
                self._ws.close()
            self._ws = None

    # ── CDP 原语 ──────────────────────────────────────────────────────

    def _send(self, method: str, params: dict[str, Any]) -> int:
        if self._ws is None:
            raise PublishError("还没连上 CDP —— 先调 open_tab()")
        self._msg_id += 1
        self._ws.send(json.dumps({"id": self._msg_id, "method": method, "params": params}))
        return self._msg_id

    def _await(self, msg_id: int, timeout: float | None = None) -> dict[str, Any]:
        if self._ws is None:
            raise PublishError("还没连上 CDP —— 先调 open_tab()")
        self._ws.settimeout(timeout if timeout is not None else self.timeout)
        while True:
            try:
                msg = json.loads(self._ws.recv())
            except Exception as exc:  # 断线/超时统一当失败
                raise PublishError(f"CDP 命令无响应（{exc}）") from exc
            if msg.get("id") == msg_id:
                return cast("dict[str, Any]", msg)

    def _call(self, method: str, params: dict[str, Any], timeout: float | None = None) -> Any:
        """发一条 CDP 命令并取回结果。**有 error 就抛异常**（不静默吞）。"""
        resp = self._await(self._send(method, params), timeout=timeout)
        if resp.get("error"):
            raise PublishError(f"CDP {method} 失败：{resp['error']}")
        return resp.get("result", {})

    def evaluate(self, expression: str) -> Any:
        """在页面里执行 JS 并取回 ``returnByValue`` 结果。"""
        result = self._call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True},
        ).get("result", {})
        if result.get("subtype") == "error":
            raise PublishError(f"页面 JS 报错：{result.get('description', '')}")
        return result.get("value")

    def click(self, x: float, y: float, *, settle: float = 0.35) -> None:
        """**真实鼠标点击**（CDP 合成点击过不了 user activation，RES-005 §3.1）。

        ⚠️ **JS ``.click()`` 无效** —— hashtag 候选 / 开关都必须真实鼠标。
        """
        for event_type in ("mousePressed", "mouseReleased"):
            self._call(
                "Input.dispatchMouseEvent",
                {
                    "type": event_type,
                    "x": x,
                    "y": y,
                    "button": "left",
                    "clickCount": 1,
                },
            )
        time.sleep(settle)

    def insert_text(self, text: str) -> None:
        """插入/覆盖文本（**CDP ``Input.insertText`` 通道**，v3 根因复盘）。

        ⚠️ **只用于填正文**（title + description）。

        ⚠️ **不能用来输含 ``#`` 的 hashtag** —— 实测两种都不行：
        - ``Input.insertText`` 含 ``#`` → 只插纯文本，**不触发联想**（不是话题）；
        - ``execCommand('insertText')`` 含 ``#`` → **崩 React「出错了请重试」**。

        ⇒ hashtag 走 :meth:`add_hashtag` 的三通道（``#`` 用 keyEvent、中文词用
        execCommand、点选用真实鼠标）。
        """
        self._call("Input.insertText", {"text": text})

    def _exec_insert_text(self, text: str) -> None:
        """``execCommand('insertText')`` 通道（**只用于追加 hashtag 的中文词**）。

        ⚠️ **绝不能用它做「覆盖」**（2026-12-15 实测）：这条通道不替换选区 ——
        选中内容被清掉，但新文本插在**光标处**，结果就是「标题消失 + 正文重复」。

        ⇒ 覆盖只走 :meth:`insert_text`（CDP ``Input.insertText``，实测正确）；
        这条通道只用于 hashtag 追加中文词（要的就是「在光标处追加」）。
        """
        self.evaluate(
            "document.execCommand('insertText', false, "
            + json.dumps(text, ensure_ascii=False)
            + ")"
        )

    def screenshot(self, path: Path, *, timeout: float = 10.0) -> Path:
        """截图留档（auto 模式的兜底证据，ADR-042 决策 4 第 3 条）。

        ⚠️ **超时收窄为 10s**（默认 30s 会把整条 recheck 拖崩）—— 2026-12-17
        实测 Chrome 窗口不可见/最小化（或锁屏）时 ``Page.captureScreenshot``
        不返回帧（30s 必超时），但表单其实已全部填好。截图只是留档证据 ⇒
        调用方（run）必须按**尽力而为**处理，不能让它判整条失败。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        result = self._call("Page.captureScreenshot", {"format": "png"}, timeout=timeout)
        path.write_bytes(base64.b64decode(result["data"]))
        return path

    # ── 动作 1：选文件 ────────────────────────────────────────────────

    def _file_already_on_page(self, video: Path) -> bool:
        """这个文件是不是**已经在页面上**（已注入 / 在传 / 已上传）。

        判据：页面 body 里出现了**文件名** —— 注入成功后上传页会显示文件名。
        """
        name = json.dumps(video.name, ensure_ascii=False)
        return bool(
            self.evaluate(
                "(() => {"
                " const b = document.body ? document.body.innerText : '';"
                f" return b.includes({name});"
                "})()"
            )
        )

    def select_file(self, video: Path, *, timeout: float = 60.0) -> None:
        """注入待发布视频（CDP ``DOM.setFileInputFiles``）。

        **绕过 user activation 校验**（RES-009 §0）—— 不点按钮、不弹对话框。

        ⚠️ **注入后 input 被销毁是「已接收」信号，不是错误**（RES-009 §2.3）——
        所以这里不校验 input 是否还在。

        ⚠️ **nodeId 会因页面重渲染失效** —— 上传页 React 重渲染会把 input 换掉，
        「查 nodeId → 注入」之间一失效就报 ``Could not find node with given id``。
        ⇒ **每次重试都重新取根节点 + 重新 querySelector**。

        ⚠️ **注入必须幂等**（2026-12-15）—— 「重试 → nodeId 失效 → 再注入」
        会把同一个视频**重复注入、重复上传 18MB**。判据：注入成功后页面
        会显示文件名 ⇒ 已在传/已上传就**直接返回**，不再 ``setFileInputFiles``。

        :param video: 待发布视频（绝对路径）
        :param timeout: 等 input 出现的超时（秒）
        :raises PublishError: 文件不存在 / 找不到 input / 注入失败
        """
        if not video.exists():
            raise PublishError(f"待发布视频不存在：{video}")

        deadline = time.time() + timeout
        last_error = ""
        attempt = 0
        while time.time() < deadline:
            attempt += 1
            # 幂等判据（循环外语义：已注入就直接返回，不重复上传）
            if self._file_already_on_page(video):
                return
            try:
                self._call("DOM.enable", {})
                root = self._call("DOM.getDocument", {}).get("root", {}).get("nodeId")
                if root is None:
                    raise PublishError("取不到 DOM 根节点")
                node_id = self._call(
                    "DOM.querySelector",
                    {"nodeId": root, "selector": 'input[type="file"]'},
                ).get("nodeId")
                if node_id is None:
                    last_error = "页面上还没有 input[type=file]"
                    time.sleep(1.0)
                    continue
                self._call(
                    "DOM.setFileInputFiles",
                    {"files": [str(video.resolve())], "nodeId": node_id},
                )
                return
            except PublishError as exc:
                last_error = str(exc)
                time.sleep(1.0)
        raise PublishError(f"选文件失败（{attempt} 次尝试，{timeout:.0f}s）：{last_error}")

    def wait_for_form(self, *, timeout: float = 180.0, interval: float = 3.0) -> None:
        """等上传完成 + caption 编辑器出现。

        :raises PublishError: 超时 / 页面报错
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = self.evaluate(
                "(() => {"
                " const body = document.body ? document.body.innerText : '';"
                " const ce = document.querySelector('[contenteditable=true]');"
                " return JSON.stringify({"
                "   hasEditor: !!ce,"
                "   text: ce ? (ce.innerText || '') : '',"
                "   body: body,"
                "   error: /出错了/.test(body),"
                "   uploading: /上传中|正在上传/.test(body)"
                " });})()"
            )
            data = json.loads(state) if isinstance(state, str) else {}
            if data.get("error"):
                raise PublishError(
                    "页面报错「出错了请重试」—— 需要人工处理（刷新会弹模态框，**关页重开**）"
                )
            # ⚠️ 草稿框 / 二次确认框可能在**上传阶段**才真正弹出来（渲染时机不定）——
            # 留到这一步再收敛一次；**清不干净就报错停**（不重试开新 tab）。
            if re.search(DRAFT_KEYWORD, data.get("body", "")) or re.search(
                ABANDON_KEYWORD, data.get("body", "")
            ):
                if not self.dismiss_draft_modal(discard=self._discard_draft):
                    raise PublishError(
                        "清草稿超时 —— 表单阶段还有模态框残留，报错停，不重试开新 tab"
                    )
                continue
            if data.get("hasEditor") and not data.get("uploading"):
                return
            time.sleep(interval)
        raise PublishError(f"等表单出现超时（{timeout:.0f}s）—— 上传没完成或页面结构变了")

    # ── 动作 2：填 caption（正文通道）─────────────────────────────────

    def _select_all(self) -> bool:
        """Draft.js 全选（**execCommand 通道**，v3 根因复盘）。

        ⚠️ **不能用裸 DOM Selection API**（``selectNodeContents``）——
        EditorState 与 DOM selection 不同步 ⇒ **React 崩**。

        :return: True = 全选成功（空编辑器时也是 True —— 空内容全选无副作用）
        """
        return bool(self.evaluate("document.execCommand('selectAll')"))

    def _focus_editor(self) -> None:
        """**真实鼠标点击** caption 编辑器聚焦（后续 insertText 的前提）。

        ⚠️ 必须是**真实鼠标**（CDP ``Input.dispatchMouseEvent``）——
        JS ``.click()`` 不会给编辑器焦点。
        """
        raw = self.evaluate(
            "(() => {"
            " const ce = document.querySelector('[contenteditable=true]');"
            " if (!ce) return JSON.stringify({ok: false});"
            " ce.scrollIntoView({block: 'center'});"
            " const r = ce.getBoundingClientRect();"
            " return JSON.stringify({ok: true, x: r.x + r.width / 2, y: r.y + 12,"
            "   w: r.width, h: r.height});"
            "})()"
        )
        data = json.loads(raw) if isinstance(raw, str) else {}
        if not data.get("ok"):
            raise PublishError("找不到 caption 编辑器（``[contenteditable=true]``）")
        if float(data.get("w", 0)) <= 0:
            raise PublishError("caption 编辑器尺寸为 0 —— 页面可能还没渲染好")
        self.click(float(data["x"]), float(data["y"]))

    def _editor_text(self) -> str:
        """回读 caption 编辑器当前文本（轻量，不跑整套 read_form）。"""
        raw = self.evaluate(
            "(() => {"
            " const ce = document.querySelector('[contenteditable=true]');"
            " return ce ? (ce.innerText || '') : '';"
            "})()"
        )
        return raw if isinstance(raw, str) else ""

    @staticmethod
    def _norm_text(text: str) -> str:
        """归一化换行（Draft.js 段落渲染会多出空行，**不是内容差异**）。

        ⇒ ``\\n{2,}`` 折成 ``\\n\\n``。**丢字仍然会被抓出来**（字符数变了）。
        """
        return re.sub(r"\n{2,}", "\n\n", text.strip())

    def set_caption(self, caption: str) -> None:
        """**清空 + 覆盖** caption 正文（**只含 title + description，不含 hashtag**）。

        ✅ **正确序列**（v3 根因复盘 + 2026-12-15 真跑校准）：
        **真实鼠标聚焦 → ``execCommand('selectAll')`` → CDP ``Input.insertText`` → 回读逐字校验**。

        ⚠️ **只有 ``Input.insertText`` 能做覆盖**（2026-12-15 实测）——
        ``execCommand('insertText')`` 会清掉选区但把新文本插在**光标处**
        （实测出现「标题消失 + 正文重复」）⇒ **不能拿它当兜底**。

        ⚠️ **写入会偶发丢字**（实测有一次少了一个「一」）⇒ **必须回读逐字校验**；
        不一致就**整体重写一次**（重写两遍仍不一致 ⇒ **报错停**，宁可不发布，
        也不发布缺字的文案）。

        :raises PublishError: 找不到编辑器 / 尺寸为 0 / 两遍都写不进
        """
        for _attempt in (1, 2):
            self._focus_editor()
            self._select_all()
            self.insert_text(caption)
            time.sleep(0.6)
            current = self._editor_text()
            if self._norm_text(current) == self._norm_text(caption):
                return
        raise PublishError(f"caption 写入失败 —— 重写两遍回读都不等于目标。回读={current[:60]!r}")

    # ── 动作 3：hashtag 点选（三通道，v3 根因复盘）────────────────────

    def add_hashtag(self, tag: str, *, first: bool = False) -> bool:
        """插入一个 hashtag 并**真实鼠标点击**候选（STD-009 §2.3）。

        ✅ **三通道分工**（v3 实测钉死，缺一不可）：

        1. ``#`` → CDP ``Input.dispatchKeyEvent {type:"char", text:"#"}``
           （**真实键盘路径**，才会弹 hashtag 联想候选）；
        2. 中文词 → ``execCommand('insertText')``（更新 editorState ⇒ 候选过滤）；
        3. 点选 → CDP **真实鼠标**点击候选（生成 ``<span class="mention">``）。

        ⚠️ **已证伪，别用**：
        - ``Input.insertText`` 含 ``#`` → 只插纯文本，不触发联想（不是话题）；
        - ``execCommand('insertText')`` 含 ``#`` → **崩 React**；
        - ``dispatchKeyEvent`` 逐字输中文 → char 事件对中文无效，候选变 0。

        ⚠️ **空格规则**：只有**第一个** hashtag 前需要手动补空格
        （正文末尾无空格）；点选后 TikTok 会自动补空格，后续 hashtag
        **不再补**（否则会出现双空格）。

        :param tag: 话题词（**不带 #**）
        :param first: 是否第一个 hashtag（True ⇒ 先补一个空格）
        :return: True = 点选成功（``span.mention`` 数 +1）
        :raises PublishError: 找不到精确匹配的候选
        """
        before = int(self._mention_count())
        if first:
            # 正文末尾没有空格 ⇒ 第一个 hashtag 前手动补一个
            self._call("Input.dispatchKeyEvent", {"type": "char", "text": " "})
            time.sleep(0.4)

        # 0. 光标归位到正文末尾 —— 点选 mention 后光标可能落在
        #    mention 内部，联想不触发（实测：候选 0 个）
        self._focus_at_end()

        # 1. 输 #（真实键盘路径，弹候选）
        self._call("Input.dispatchKeyEvent", {"type": "char", "text": "#"})
        time.sleep(1.8)

        # 2. 输中文词（execCommand，触发候选过滤）
        self._exec_insert_text(tag)
        time.sleep(2.2)

        # 3. 找精确匹配候选 → 真实鼠标点它
        cand = self._wait_hashtag_candidate(tag, timeout=8.0)
        if cand is None:
            raise PublishError(
                f"hashtag「{tag}」无精确匹配候选 —— 不点发布。现场：{self._diag_state()}"
            )
        self.click(cand["x"], cand["y"])
        time.sleep(1.2)

        after = int(self._mention_count())
        if after <= before:
            raise PublishError(
                f"hashtag「{tag}」点了候选但 mention 数没增加（{before} → {after}）—— 不点发布。"
                f"现场：{self._diag_state()}"
            )
        return True

    def _focus_at_end(self) -> None:
        """把光标归位到编辑器**正文末尾**。

        ⚠️ 点选 mention 之后光标可能落在 mention **内部** ⇒ 输 ``#`` 不触发
        联想（实测：候选 0 个）。⇒ 全选 + 右箭头折叠到末尾。

        ⚠️ **不改内容** —— 全选只是建立选区，右箭头只折叠选区。
        """
        self._focus_editor()
        self._select_all()
        for event_type in ("keyDown", "keyUp"):
            self._call(
                "Input.dispatchKeyEvent",
                {
                    "type": event_type,
                    "key": "ArrowRight",
                    "code": "ArrowRight",
                    "windowsVirtualKeyCode": 39,
                },
            )
        time.sleep(0.2)

    def _diag_state(self) -> str:
        """失败现场的简短描述（候选列表 / 焦点 / 编辑器尾部 / 是否崩）。"""
        raw = self.evaluate(
            "(() => {"
            " const items = [...document.querySelectorAll('div.hashtag-suggestion-item')];"
            " const ce = document.querySelector('[contenteditable=true]');"
            " const act = document.activeElement;"
            " const b = document.body ? document.body.innerText : '';"
            " return JSON.stringify({"
            "   n: items.length,"
            "   names: items.slice(0, 5).map(e => (e.innerText || '').split('\\n')[0].trim()),"
            "   active: act ? (act.tagName + '.' + String(act.className).slice(0, 30)) : '',"
            "   tail: ce ? (ce.innerText || '').slice(-40) : '',"
            "   crashed: /出错了/.test(b)"
            " });})()"
        )
        if not isinstance(raw, str) or not raw:
            return "(页面无响应)"
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return raw[:200]
        return (
            f"候选 {data.get('n')} 个 {data.get('names')}｜焦点 {data.get('active')}"
            f"｜尾部 {data.get('tail')!r}｜崩 {data.get('crashed')}"
        )

    def _find_exact_candidate(self, tag: str) -> dict[str, float] | None:
        """找**精确匹配**的 hashtag 候选（name 去掉 # 前缀后与 tag 全等）。

        ⚠️ 不能只取第一个候选 —— 联想列表里第一个可能是「热门词」不是我们要的。

        :return: ``{"x":…, "y":…}`` 候选中心坐标；没有则 None
        """
        raw = self.evaluate(
            "(() => {"
            " const items = [...document.querySelectorAll('div.hashtag-suggestion-item')];"
            " const want = " + json.dumps(tag, ensure_ascii=False) + ";"
            " for (const el of items) {"
            "   const lines = (el.innerText || '').split('\\n');"
            "   const name = (lines[0] || '').trim().replace(/^#/, '');"
            "   if (name !== want) continue;"
            "   const r = el.getBoundingClientRect();"
            "   return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,"
            "     w: r.width, h: r.height, name: name});"
            " }"
            " return '';"
            "})()"
        )
        if not isinstance(raw, str) or not raw:
            return None
        data = json.loads(raw)
        if float(data.get("w", 0)) <= 0:
            return None
        return {"x": float(data["x"]), "y": float(data["y"])}

    def _wait_hashtag_candidate(self, tag: str, *, timeout: float = 8.0) -> dict[str, float] | None:
        """等**精确匹配**的 hashtag 候选出现（候选异步加载，v3 实测约 2.5s）。

        :return: 候选中心坐标；超时没有则 None
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            cand = self._find_exact_candidate(tag)
            if cand is not None:
                return cand
            time.sleep(0.4)
        return None

    def _mention_count(self) -> int:
        """编辑器里 ``mention`` 结构数（**tag 结构的判据**，ADR-015 决策 4）。"""
        result = self.evaluate(
            "(() => {"
            " const ce = document.querySelector('[contenteditable=true]');"
            " if (!ce) return 0;"
            " return (ce.querySelectorAll('span.mention').length"
            '   || (ce.innerHTML.match(/class="mention"/g) || []).length);'
            "})()"
        )
        return int(result) if isinstance(result, (int, float)) else 0

    # ── 动作 3.5：位置字段 ───────────────────────────────────────────

    def set_location(self, name: str, *, expect: str = "") -> str:
        """设置**发布位置**（STD-009 §3.3）。

        流程：``input[placeholder="搜索位置"]``（combobox）→ 聚焦 → **清空** →
        输入地名 → 候选 ``div.Select__item`` → **真实鼠标点选** → 回读验证。

        ⚠️ **候选是「增量前缀匹配」，且英文别名召不出中文名实体**
        （2026-12-15 实测根因）：
        - 输入英文 ``"Marina Bay"`` ⇒ 候选全是 POI 名（「滨海湾金沙酒店」/
          「Marina Bay Sands Garden Park」…），**「滨海湾」这个区域名压根不出现**；
        - 输入中文 ``"滨海湾"`` ⇒ **首条就是「滨海湾」**，候选集干净
          （实测连测 5 轮，**5/5 稳定命中首位**）。
        ⇒ **查询串用中文目标名**，别用英文别名。

        ⚠️ **必须先清空输入框**：框里留着上一次内容 ⇒ 查询串被污染 ⇒ 候选集变样。
        ⚠️ **清空必须用 JS setter，退格无效**（实测：退格只删光标处一个字，
        而光标留在开头 ⇒ 退 4 轮只少 1 个字符）。

        ⚠️ **候选必须按文本精确匹配，不取第一条**（2026-12-15 实测）：
        候选顺序会随相关性/热度变 ⇒ 「取第一条」是**不确定落点**。
        ⇒ 按 ``expect``（期望显示文本）精确匹配；**匹配不上 ⇒ 留空不填**
        （⚠️ 绝不静默退化成第一条 —— 那等于填了个不确定的位置）。

        ⚠️ **位置是「尽力而为」，任何一步失败都留空不卡发布**
        （2026-12-15 用户口径：「如果找不到固定的，就留空」）——
        位置字段本身可选，**不值得为它把整条发布卡死**。
        （⚠️ 与「AI 生成的内容」开关不同：那个不披露就是红线，必须报错停。）

        ⚠️ **找不到候选 = 报错停**（不静默）—— 与「AI 生成的内容」开关同一红线：
        位置填不进去就不能当作填好了。

        :param name: 搜索用的地名（如 ``"Marina Bay"``）
        :param expect: **期望选中的候选显示文本**（如 ``"滨海湾"``）。
            空 = 退回「取第一条」（不推荐，顺序会飘）。
        :return: 回读到的位置文本（字段里显示的值）；**留空时返回空串**
        """
        # ① 聚焦输入框（真实鼠标）
        raw = self.evaluate(
            "(() => {"
            " const el = document.querySelector('input[placeholder=\"搜索位置\"]');"
            " if (!el) return JSON.stringify({ok: false});"
            " el.scrollIntoView({block: 'center'});"
            " const r = el.getBoundingClientRect();"
            " return JSON.stringify({ok: true, x: r.x + r.width / 2,"
            "   y: r.y + r.height / 2, w: r.width, h: r.height});"
            "})()"
        )
        data = json.loads(raw) if isinstance(raw, str) else {}
        if not data.get("ok"):
            # ⚠️ **尽力而为**（2026-12-15 用户口径）—— 找不到就留空，不卡发布。
            print("  ⚠️ 找不到位置输入框 → **留空不填**（位置字段可选，不卡发布）")
            return ""
        if float(data.get("w", 0)) <= 0 or float(data.get("h", 0)) <= 0:
            print("  ⚠️ 位置输入框尺寸为 0 → **留空不填**（位置字段可选，不卡发布）")
            return ""
        self.click(float(data["x"]), float(data["y"]))

        # ② 清空既有值（**退格到空 + 回读校验**）——
        #    框里有残留 ⇒ 查询串被污染 ⇒ 候选集变样。
        #    ⚠️ 清不掉就**直接不填**（留空），不硬来（硬来只会填错位置）。
        self._clear_location_input()
        if self.read_location():
            print(
                f"  ⚠️ 位置输入框清空失败（当前 {self.read_location()!r}）"
                f" → **留空不填**（位置字段可选，不卡发布）"
            )
            return ""

        # ③ 输入查询串（**光标先归位到末尾** —— ``Input.insertText`` 是插在
        #    光标处，光标留在开头会把词插反）
        self._focus_location_end()
        self.insert_text(name)
        time.sleep(2.6)

        # ④ 等候选 → 真实鼠标点选（按文本精确匹配优先）
        # ⚠️ **尽力而为，失败留空**（2026-12-15 用户口径：「如果找不到固定的，
        #    就留空」）—— 位置字段本身可选，**不值得为它把整条发布卡死**。
        cand = self._wait_location_candidate(expect=expect, timeout=8.0)
        if cand is None:
            print(
                f"  ⚠️ 位置「{name}」没匹配到候选 → **留空不填**"
                f"（位置字段可选，不卡发布）。现场：{self._diag_location_state()}"
            )
            return ""
        self.click(cand["x"], cand["y"])
        time.sleep(1.0)

        # ⑤ 回读验证（字段里得真的有东西）
        actual = self.read_location()
        if not actual.strip():
            print("  ⚠️ 位置点选后回读为空 → **留空不填**（位置字段可选，不卡发布）")
            return ""
        return actual

    def _clear_location_input(self) -> None:
        """清空位置输入框（**JS setter + input 事件**，回读校验）。

        ⚠️ **退格无效**（2026-12-15 实测）：退格只删**光标处那一个字** ——
        而光标一直留在**开头**（``Input.insertText`` 是插在光标处，不是末尾）
        ⇒ 退 N 次只删掉开头 N 个字，尾部残留。
        实测一个 59 字的脏值退了 4 轮只少了 1 个字符。

        ⇒ 改用 **JS 原生 setter + ``input``/``change`` 事件**（React 受控
        input 的标准做法）：``value`` setter 绕开 React 的值追踪，
        再手工派发事件让 React 收到变更。实测**一次清空成功**。
        """
        self.evaluate(
            "(() => {"
            " const el = document.querySelector('input[placeholder=\"搜索位置\"]');"
            " if (!el) return '';"
            " const setter = Object.getOwnPropertyDescriptor("
            "   window.HTMLInputElement.prototype, 'value').set;"
            " setter.call(el, '');"
            " el.dispatchEvent(new Event('input', {bubbles: true}));"
            " el.dispatchEvent(new Event('change', {bubbles: true}));"
            " return 'ok';"
            "})()"
        )
        time.sleep(0.3)

    def _focus_location_end(self) -> None:
        """把光标移到位置输入框**末尾**（``Input.insertText`` 插在光标处）。

        ⚠️ **必须归位**（2026-12-15 实测）：光标留在开头 ⇒ 词插到前面 ⇒
        查询串变成乱序（「Marina Bay xMaMarina Bay…」），候选集直接失真。
        """
        self.evaluate(
            "(() => {"
            " const el = document.querySelector('input[placeholder=\"搜索位置\"]');"
            " if (!el) return '';"
            " el.focus();"
            " const n = (el.value || '').length;"
            " el.setSelectionRange(n, n);"
            " return String(n);"
            "})()"
        )
        time.sleep(0.15)

    def _wait_location_candidate(
        self, *, expect: str = "", timeout: float = 8.0
    ) -> dict[str, float] | None:
        """等位置候选出现并返回坐标。

        ⚠️ **按 ``expect`` 精确匹配优先**（2026-12-15 实测）：候选顺序会变
        （「取第一条」落点会飘）⇒ 必须按**显示文本**锁定目标。
        ``expect`` 为空才退回第一条（不推荐）。

        ⚠️ **匹配首行** —— 候选文本是「显示名\\n地址」两行，只比首行。

        :return: 候选中心坐标；超时没有则 None
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            cand = self.evaluate(
                "(() => {"
                " const items = [...document.querySelectorAll('div.Select__item')];"
                " if (!items.length) return '';"
                " const EXPECT = " + json.dumps(expect, ensure_ascii=False) + ";"
                " let hit = null;"
                " if (EXPECT) {"
                "   hit = items.find(e => ((e.innerText || '').split('\\n')[0] || '').trim()"
                "                    === EXPECT);"
                "   /* 匹配不上就返回空 —— 绝不静默退化成第一条 */"
                "   if (!hit) return '';"
                " } else {"
                "   hit = items[0];"
                " }"
                " const r = hit.getBoundingClientRect();"
                " if (r.width <= 0 || r.height <= 0) return '';"
                " return JSON.stringify({x: r.x + r.width / 2,"
                "   y: r.y + r.height / 2});"
                "})()"
            )
            if isinstance(cand, str) and cand:
                return cast("dict[str, float]", json.loads(cand))
            time.sleep(0.4)
        return None

    def read_location(self) -> str:
        """回读位置字段当前显示的文本（轻量，不跑整套 read_form）。"""
        raw = self.evaluate(
            "(() => {"
            " const el = document.querySelector('input[placeholder=\"搜索位置\"]');"
            " if (!el) return '';"
            " return (el.value || '').trim();"
            "})()"
        )
        return str(raw) if isinstance(raw, str) else ""

    def _diag_location_state(self) -> str:
        """位置失败现场的简短描述（候选数 / 候选文本 / 字段当前值）。"""
        raw = self.evaluate(
            "(() => {"
            " const items = [...document.querySelectorAll('div.Select__item')];"
            " const el = document.querySelector('input[placeholder=\"搜索位置\"]');"
            " const b = document.body ? document.body.innerText : '';"
            " return JSON.stringify({"
            "   n: items.length,"
            "   names: items.slice(0, 5).map(e => (e.innerText || '').trim()),"
            "   value: el ? (el.value || '') : '',"
            "   crashed: /出错了/.test(b)"
            "});"
            "})()"
        )
        if not isinstance(raw, str) or not raw:
            return "（现场读不到）"
        data = json.loads(raw)
        return (
            f"候选 {data.get('n', 0)} 个"
            f"{data.get('names') or []}｜字段值 {data.get('value', '')!r}"
            f"｜崩 {data.get('crashed', False)}"
        )

    # ── 动作 4：定时发布 ──────────────────────────────────────────────

    def set_schedule(self, when: datetime) -> str:
        """设置定时发布时间。

        流程（STD-009 §2.4）：点「预约发布」label（radio）→ 点**时间** picker
        → 弹层（floating-ui portal，挂在 body 下）里两个 ``[role=listbox]``
        （小时 24 档 + 分钟 12 档，步长 5）→ 各点一个 option → Escape 关弹层
        → **回读比对目标 HH:MM**（不一致重滚重点重试一次，仍不一致抛错）。

        ⚠️ **弹层不在 trigger 附近** —— 必须按 ``[role=listbox]`` 全局找，
        别在 picker 的父容器里找。

        ⚠️ **页面上的实际时间可能不是目标**（2026-12-21 实测：目标 20:00，页面
        停在默认 15:25 = 当前 + 15min）⇒ 回读必须跟目标比对，不能静默接受。

        :param when: 目标时间（本地时区）
        :return: **取整后的 ISO 串**（``_round_to_schedule_slot(when).isoformat(timespec="minutes")``）
            —— 页面分钟档步长 5 ⇒ 20:03 实际设 20:00，账本必须记取整值
            （写账本 ``scheduled_at`` 用，历史口径是 ISO，不是页面中文回读串）
        :raises PublishError: 找不到 radio / 弹层 / 目标选项 / 回读不一致
        """
        self._click_radio("预约发布")
        time.sleep(0.8)

        rounded = _round_to_schedule_slot(when)
        hour = rounded.hour
        minute = rounded.minute
        target_hm = (hour, minute)

        got = ""
        for attempt in (1, 2):
            self._pick_schedule_time(hour, minute)
            got = self.read_schedule_text()
            if self._schedule_hm(got) == target_hm:
                return rounded.isoformat(timespec="minutes")
            if attempt == 1:
                # 回读不一致 ⇒ 重滚重点重试一次（重新点开 picker）
                time.sleep(0.5)

        raise PublishError(
            f"定时回读不一致（重试 1 次后仍不符）：页面显示 {got!r}"
            f"（解析到 HH:MM={self._schedule_hm(got)}），"
            f"目标 {hour:02d}:{minute:02d}（--at {when.isoformat(timespec='minutes')}）"
        )

    @staticmethod
    def _schedule_hm(text: str) -> tuple[int, int] | None:
        """从定时回读串解析 HH:MM（如「2026年12月21日 20:00」→ ``(20, 0)``）。"""
        match = re.search(r"(\d{1,2}):(\d{2})", text or "")
        if not match:
            return None
        return int(match.group(1)), int(match.group(2))

    def _pick_schedule_time(self, hour: int, minute: int) -> None:
        """打开时间 picker → 选小时/分钟（滚 listbox）→ Escape 关弹层。

        拆出来是为了让 :meth:`set_schedule` 回读不一致时可以**重滚重点**。
        """
        # 打开时间 picker
        trigger = self.evaluate(
            "(() => {"
            " const ps = [...document.querySelectorAll('.Picker__root.schedule-picker')];"
            " const p = ps.find(x => /\\d{1,2}:\\d{2}/.test(x.innerText || ''));"
            " if (!p) return '';"
            " const r = p.getBoundingClientRect();"
            " return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});"
            "})()"
        )
        if not trigger:
            raise PublishError("找不到定时时间 picker —— 页面结构变了")
        pos = json.loads(trigger)
        self.click(pos["x"], pos["y"])
        time.sleep(0.9)

        # 弹层里两个 listbox：先小时后分钟（STD-009 §2.4）
        boxes = self._schedule_listboxes()
        if len(boxes) < 2:
            raise PublishError(f"定时弹层里只找到 {len(boxes)} 个 listbox（要 2 个：小时 + 分钟）")

        self._pick_listbox_option(boxes[0], f"{hour:02d}", box_index=0)
        time.sleep(0.4)
        # 选完小时后弹层可能重绘 —— 重新取分钟 listbox
        boxes2 = self._schedule_listboxes()
        if len(boxes2) < 2:
            raise PublishError("选完小时后弹层没了 —— 分钟选不了")
        self._pick_listbox_option(boxes2[1], f"{minute:02d}", box_index=1)
        time.sleep(0.4)

        # Escape 关弹层
        self._call(
            "Input.dispatchKeyEvent",
            {
                "type": "keyDown",
                "key": "Escape",
                "code": "Escape",
                "windowsVirtualKeyCode": 27,
            },
        )
        self._call(
            "Input.dispatchKeyEvent",
            {
                "type": "keyUp",
                "key": "Escape",
                "code": "Escape",
                "windowsVirtualKeyCode": 27,
            },
        )
        time.sleep(0.5)

    def _schedule_listboxes(self) -> list[list[dict[str, Any]]]:
        """取定时弹层里的 listbox 选项（每个非空 listbox 一个数组：t/x/y/w/h）。"""
        listboxes = self.evaluate(
            "(() => {"
            " const lbs = [...document.querySelectorAll('[role=listbox]')];"
            " return JSON.stringify(lbs.map(l => {"
            "   const opts = [...l.querySelectorAll('[role=option]')];"
            "   return opts.map(o => { const r = o.getBoundingClientRect();"
            "     return {t: (o.innerText || '').trim(),"
            "       x: r.x + r.width / 2, y: r.y + r.height / 2,"
            "       w: r.width, h: r.height}; });"
            " }));"
            "})()"
        )
        boxes = json.loads(listboxes) if isinstance(listboxes, str) else []
        return [b for b in boxes if b]

    def _listbox_option_probe(self, box_index: int, text: str) -> dict[str, Any] | None:
        """取 listbox #box_index 里 option ``text`` 的实时中心坐标 + 是否在 listbox 可视矩形内。

        ⚠️ 可见性判据 = option 矩形是否落在**它所属 listbox 的
        ``getBoundingClientRect`` 内**（``top >= listbox.top`` 且
        ``bottom <= listbox.bottom``）—— **不是**「视口 0..900」。listbox 是
        ``overflow`` 裁切容器：option 的 y 可以在视口内却在裁切区外
        （2026-12-21 实测小时列 rect y=104..356，选项 20 的 y=392 ⇒ 直接点
        落在页面别处的元素上）。

        :return: ``{cx, cy, visible, ...}``；找不到 listbox / option 返回 None
        """
        raw = self.evaluate(
            "(() => {"
            " const lbs = [...document.querySelectorAll('[role=listbox]')]"
            "   .filter(l => l.querySelectorAll('[role=option]').length > 0);"
            " const l = lbs[__IDX__];"
            " if (!l) return '';"
            " const o = [...l.querySelectorAll('[role=option]')]"
            "   .find(x => (x.innerText || '').trim() === __ARG__);"
            " if (!o) return '';"
            " const lr = l.getBoundingClientRect();"
            " const orr = o.getBoundingClientRect();"
            " return JSON.stringify({"
            "   cx: orr.x + orr.width / 2, cy: orr.y + orr.height / 2,"
            "   visible: orr.top >= lr.top - 0.5 && orr.bottom <= lr.bottom + 0.5,"
            "   ltop: lr.top, lbottom: lr.bottom,"
            "   otop: orr.top, obottom: orr.bottom});"
            "})()".replace("__IDX__", str(box_index)).replace(
                "__ARG__", json.dumps(text, ensure_ascii=False)
            )
        )
        if not isinstance(raw, str) or not raw:
            return None
        return cast("dict[str, Any]", json.loads(raw))

    def _scroll_listbox_to(self, box_index: int, text: str) -> bool:
        """改 ``listbox.scrollTop`` 把目标 option 滚到 listbox 可视区中部。

        ⚠️ **不用 ``scrollIntoView``**（对 overflow 容器不可靠 / 实测无效）。
        """
        raw = self.evaluate(
            "(() => {"
            " const lbs = [...document.querySelectorAll('[role=listbox]')]"
            "   .filter(l => l.querySelectorAll('[role=option]').length > 0);"
            " const l = lbs[__IDX__];"
            " if (!l) return '';"
            " const o = [...l.querySelectorAll('[role=option]')]"
            "   .find(x => (x.innerText || '').trim() === __ARG__);"
            " if (!o) return '';"
            " const lr = l.getBoundingClientRect();"
            " const orr = o.getBoundingClientRect();"
            " l.scrollTop += (orr.top + orr.height / 2) - (lr.top + lr.height / 2);"
            " return 'ok';"
            "})()".replace("__IDX__", str(box_index)).replace(
                "__ARG__", json.dumps(text, ensure_ascii=False)
            )
        )
        return bool(raw == "ok")

    def _pick_listbox_option(
        self,
        options: list[dict[str, Any]],
        text: str,
        *,
        box_index: int = 0,
    ) -> None:
        """在 listbox #box_index 里点一个 option（不在 listbox 可视区就先滚再点）。"""
        target = next((o for o in options if str(o.get("t", "")) == text), None)
        if target is None:
            raise PublishError(f"定时弹层里没有选项 {text!r}")
        if float(target.get("w", 0)) <= 0:
            raise PublishError(f"定时选项 {text!r} 尺寸为 0 —— 不可点")

        probe = self._listbox_option_probe(box_index, text)
        if probe is None:
            raise PublishError(f"定时弹层 listbox#{box_index} 里找不到选项 {text!r}")
        if not probe["visible"]:
            # 不在 listbox 可视矩形内 ⇒ 直接改 listbox.scrollTop 滚到中部
            if not self._scroll_listbox_to(box_index, text):
                raise PublishError(f"定时选项 {text!r} 滚不动（listbox#{box_index} 找不到）")
            time.sleep(0.4)
            probe = self._listbox_option_probe(box_index, text)
            if probe is None or not probe["visible"]:
                raise PublishError(
                    f"定时选项 {text!r} 滚不进 listbox 可视区"
                    f"（listbox top={probe['ltop'] if probe else '?'}, "
                    f"bottom={probe['lbottom'] if probe else '?'}）"
                )
        self.click(probe["cx"], probe["cy"])

    def _click_radio(self, label_text: str) -> None:
        """点某个 radio（用 label 文字定位，**真实鼠标**）。"""
        pos = self.evaluate(
            "(() => {"
            " const ls = [...document.querySelectorAll('label')]"
            "   .filter(l => (l.innerText || '').trim() === __ARG__);"
            " if (!ls.length) return '';"
            " ls[0].scrollIntoView({block: 'center'});"
            " const r = ls[0].getBoundingClientRect();"
            " return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});"
            "})()".replace("__ARG__", json.dumps(label_text, ensure_ascii=False))
        )
        if not pos:
            raise PublishError(f"找不到 radio「{label_text}」")
        p = json.loads(pos)
        self.click(p["x"], p["y"])
        time.sleep(0.5)

    def read_schedule_text(self) -> str:
        """回读定时区显示的时间串（日期 + 时间两个 picker）。"""
        result = self.evaluate(
            "(() => {"
            " const ps = [...document.querySelectorAll('.Picker__root.schedule-picker')];"
            " return JSON.stringify(ps.map(p => (p.innerText || '').trim()));"
            "})()"
        )
        values = json.loads(result) if isinstance(result, str) else []
        return " ".join(v for v in values if v)

    # ── 开关区（STD-009 §4）──────────────────────────────────────────

    def set_switch(self, label: str, *, on: bool) -> bool:
        """设置某个开关（**真实鼠标点击**，JS ``.click()`` 无效）。

        ⚠️ **状态判定看父容器的 class** —— ``Switch__content--checked-true/false``，
        **不是** ``aria-checked``（实测 ``aria-checked`` 是 null）。

        :param label: 开关文字（如「AI 生成的内容」）
        :param on: 目标状态
        :return: True = 已经是目标状态（点过或本来就是）
        """
        current = self._switch_state(label)
        if current is None:
            raise PublishError(f"找不到开关「{label}」—— 页面结构变了")
        if current == on:
            return True
        if not self._switch_visible(label):
            raise PublishError(
                f"开关「{label}」当前**不可见**（父容器尺寸为 0）—— "
                "**不披露 AI 就发是红线**，报错停"
            )

        pos = self._switch_position(label)
        if pos is None:
            raise PublishError(f"开关「{label}」不可见（尺寸 0）—— 可能被模态框挡住")
        self.click(pos["x"], pos["y"])
        time.sleep(0.6)
        return self._switch_state(label) == on

    def _switch_position(self, label: str) -> dict[str, float] | None:
        """找开关的**可见中心坐标**（找不到/尺寸 0 返回 None）。

        ⚠️ 文案查找要上溯 **8 层**、文本上限 **120 字** —— 「AI 生成的内容」
        的标签层级比「高清上传」深（实测 5 层找不到 ⇒ 误报「页面结构变了」）。

        :param label: 开关文字
        :return: ``{"x":…, "y":…, "w":…, "h":…}``；不可见返回 None
        """
        raw = self.evaluate(
            "(() => {"
            " const sw = [...document.querySelectorAll('[role=switch]')];"
            " for (const s of sw) {"
            "   let el = s, txt = '';"
            "   for (let k = 0; k < 8 && el; k++) {"
            "     const t = (el.innerText || '').trim();"
            "     if (t && t.length < 120) { txt = t; break; }"
            "     el = el.parentElement;"
            "   }"
            "   if (txt === __ARG__) {"
            "     const box = s.parentElement || s;"
            "     box.scrollIntoView({block: 'center'});"
            "     const r = box.getBoundingClientRect();"
            "     return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,"
            "       w: r.width, h: r.height});"
            "   }"
            " }"
            " return '';"
            "})()".replace("__ARG__", json.dumps(label, ensure_ascii=False))
        )
        if not isinstance(raw, str) or not raw:
            return None
        data = json.loads(raw)
        if float(data.get("w", 0)) <= 0:
            return None
        return {"x": float(data["x"]), "y": float(data["y"])}

    def _switch_state(self, label: str) -> bool | None:
        """读开关当前状态（**None = 找不到**）。"""
        result = self.evaluate(
            "(() => {"
            " const sw = [...document.querySelectorAll('[role=switch]')];"
            " for (const s of sw) {"
            "   let el = s, txt = '';"
            "   for (let k = 0; k < 8 && el; k++) {"
            "     const t = (el.innerText || '').trim();"
            "     if (t && t.length < 120) { txt = t; break; }"
            "     el = el.parentElement;"
            "   }"
            "   if (txt === __ARG__) {"
            "     const pc = s.parentElement ? (s.parentElement.className || '') : '';"
            "     return JSON.stringify({checked: /checked-true/.test(pc)});"
            "   }"
            " }"
            " return '';"
            "})()".replace("__ARG__", json.dumps(label, ensure_ascii=False))
        )
        if not result:
            return None
        return bool(json.loads(result)["checked"])

    def _switch_visible(self, label: str) -> bool:
        """这个开关**当前是否可见**（判据 = **父容器**的 rect）。

        ⚠️ **几何必须取父容器，不能取 ``[role=switch]`` 的 input**（2026-12-15
        实测）：TikTok 把 aria 绑定和视觉渲染**分离** ——「AI 生成的内容」的
        ``<input>`` 带内联 ``style="height:0; overflow:hidden"``（纯无障碍
        实现），**真实可点的开关是父容器 ``Switch__content``**（实测 28×16）。

        ⇒ 用 input 的 rect 判可见性 ⇒ 恒得 height=0 ⇒ 误判「不可见」⇒
        走「展开折叠区」分支 ⇒ 找不到入口 ⇒ **绕圈**。

        :param label: 开关文字
        :return: True = 可见
        """
        result = self.evaluate(
            "(() => {"
            " const sw = [...document.querySelectorAll('[role=switch]')];"
            " for (const s of sw) {"
            "   let el = s, txt = '';"
            "   for (let k = 0; k < 8 && el; k++) {"
            "     const t = (el.innerText || '').trim();"
            "     if (t && t.length < 120) { txt = t; break; }"
            "     el = el.parentElement;"
            "   }"
            "   if (txt === __ARG__) {"
            "     const box = s.parentElement || s;"
            "     const r = box.getBoundingClientRect();"
            "     return JSON.stringify({vis: r.height > 0 && r.width > 0});"
            "   }"
            " }"
            " return '';"
            "})()".replace("__ARG__", json.dumps(label, ensure_ascii=False))
        )
        if not result:
            return False
        return bool(json.loads(result)["vis"])

    def expand_more_section(self) -> bool:
        """展开「显示更多」折叠区（**AI 声明 / 披露作品内容 在里面**）。

        ⚠️ **实测结论**（2026-12-15，两轮真跑对照）：

        - 折叠态：``AI 生成的内容`` / ``披露作品内容`` / ``观众控制`` 三项的
          **祖先 ``options-form`` 是 ``display:none``** ⇒ 整棵子树 rect 全是
          ``0×0``（**不只是 input**，父容器 ``Switch__content`` 也是 0）
          ⇒ 不展开点不到；
        - 展开后：input 与父容器同为 ``28×16``（input 的内联样式只有
          ``appearance:none``，**没有** ``height:0``）；
        - **DOM 里的 ``[role=switch]`` 数量不变（一直 6）** ⇒ **不能用「switch
          数增加」当判据**，要看**可见性**（父容器 rect 的 w/h > 0）；
        - 折叠入口文案是「**显示更多**」（class ``more-btn``），展开后变「**收起**」。

        :return: True = 已展开（AI 声明开关可见）
        :raises PublishError: 找不到「显示更多」/ 点了仍不可见
        """
        if self._switch_visible("AI 生成的内容"):
            return True  # 已展开

        pos = self.evaluate(
            "(() => {"
            " const cands = [...document.querySelectorAll('div,button,span')];"
            " const b = cands.find(x => {"
            "   const t = (x.innerText || '').trim();"
            "   if (t !== '显示更多' && t !== 'Show more') return false;"
            "   const r = x.getBoundingClientRect();"
            "   return r.width > 0 && r.height > 0;"
            " });"
            " if (!b) return '';"
            " b.scrollIntoView({block: 'center'});"
            " const r = b.getBoundingClientRect();"
            " return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,"
            "   w: r.width, h: r.height});"
            "})()"
        )
        if not pos:
            raise PublishError(
                "找不到「显示更多」折叠入口 —— **AI 声明开关在里面**，"
                "展开不了就等于不披露就发（红线）"
            )
        p = json.loads(pos)
        if float(p.get("w", 0)) <= 0:
            raise PublishError("「显示更多」入口尺寸为 0 —— 不可点")
        self.click(float(p["x"]), float(p["y"]), settle=1.0)
        time.sleep(1.0)

        if not self._switch_visible("AI 生成的内容"):
            raise PublishError(
                "点了「显示更多」但「AI 生成的内容」仍不可见 —— **不披露 AI 就发是红线**，报错停"
            )
        return True

    def apply_switch_policy(self) -> dict[str, bool]:
        """按 STD-009 §4 的处置表设置开关。

        | 开关 | 目标 |
        |---|---|
        | **AI 生成的内容** | **开**（封面 AI 重绘、文案 LLM 写，必须披露） |
        | **披露作品内容** | **关**（自营不发商业合作） |

        其余开关（高清上传 / 评论 / 复用内容 / 观众控制 / 音乐版权检查 /
        内容快速检查）**保持默认不动**。

        ⚠️ **AI 声明开不了就报错停**（不静默跳过）—— 静默跳过 = 不披露 AI
        就停在点发布前，违反「必须披露」的拍板（STD-009 §4.2 红线）。

        ⚠️ **几何判据一律取父容器 ``Switch__content``**（2026-12-15 实测）——
        input 的 rect 不可靠（视觉渲染与 aria 绑定分离），父容器才是真实可点
        的开关本体（展开后 28×16）。

        ⚠️ **AI 声明 / 披露作品内容 / 观众控制在「显示更多」折叠区里**
        （折叠态祖先 ``options-form`` 是 ``display:none``）⇒ 需先展开。

        :return: 开关名 → 最终状态
        :raises PublishError: 找不到「显示更多」/ 找不到开关 / 开关不可见 / 状态没到位
        """
        # 前置：AI 声明在「显示更多」折叠区里，不展开点不到
        self.expand_more_section()

        states: dict[str, bool] = {}
        for label, target in (("AI 生成的内容", True), ("披露作品内容", False)):
            if not self._switch_visible(label):
                raise PublishError(
                    f"开关「{label}」不可见（父容器尺寸为 0）—— 报错停，不静默跳过"
                    "（AI 声明没开 = 不披露就发，违反红线）"
                )
            states[label] = self.set_switch(label, on=target)

        # 终检：AI 声明必须是「开」
        ai_state = self._switch_state("AI 生成的内容")
        if ai_state is not True:
            raise PublishError(
                f"「AI 生成的内容」最终状态 = {ai_state}（应为 True）—— "
                "**披露红线**，报错停，不点发布"
            )
        return states

    # ── 动作 5：点发布 ────────────────────────────────────────────────

    def click_publish(self) -> None:
        """点「预约发布」按钮（**定时模式下按钮文字是「预约发布」**）。

        ⚠️ 与同名的 ``label``（radio）区分 —— 这里只找 ``button``。

        :raises PublishError: 找不到按钮
        """
        pos = self.evaluate(
            "(() => {"
            " const bs = [...document.querySelectorAll('button')]"
            "   .filter(b => (b.innerText || '').trim() === '预约发布');"
            " if (!bs.length) return '';"
            " bs[0].scrollIntoView({block: 'center'});"
            " const r = bs[0].getBoundingClientRect();"
            " return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,"
            "   w: r.width, h: r.height});"
            "})()"
        )
        if not pos:
            raise PublishError("找不到「预约发布」按钮 —— 可能是「现在发布」模式或页面结构变了")
        p = json.loads(pos)
        if float(p.get("w", 0)) <= 0:
            raise PublishError("「预约发布」按钮尺寸为 0 —— 不可点")
        self.click(p["x"], p["y"], settle=0.8)

    # ── 回读 ─────────────────────────────────────────────────────────

    def read_form(self) -> dict[str, Any]:
        """回读表单内容（**回读验证的判据来源**，ADR-015 决策 4）。

        :return: ``{caption, mentions, hashtags, schedule, location, switches,
            switch_visible, submit_label}``

        ⚠️ ``switches`` 是**开关名 → 是否开启**；
        ``switch_visible`` 是**开关名 → 当前是否可见**（折叠区里的开关在 DOM 里
        但 ``height=0`` ⇒ 回读得到状态却点不到 ⇒ 必须一起看，2026-12-15 实测）。
        """
        result = self.evaluate(
            "(() => {"
            " const ce = document.querySelector('[contenteditable=true]');"
            " const sw = [...document.querySelectorAll('[role=switch]')];"
            " const switches = {};"
            " const visible = {};"
            " for (const s of sw) {"
            "   let el = s, txt = '';"
            "   for (let k = 0; k < 8 && el; k++) {"
            "     const t = (el.innerText || '').trim();"
            "     if (t && t.length < 120) { txt = t; break; }"
            "     el = el.parentElement;"
            "   }"
            "   if (!txt) continue;"
            "   const pc = s.parentElement ? (s.parentElement.className || '') : '';"
            "   switches[txt] = /checked-true/.test(pc);"
            "   const r = s.getBoundingClientRect();"
            "   visible[txt] = r.height > 0 && r.width > 0;"
            " }"
            " const ps = [...document.querySelectorAll('.Picker__root.schedule-picker')];"
            " const loc = document.querySelector('input[placeholder=\"搜索位置\"]');"
            " const bs = [...document.querySelectorAll('button')]"
            "   .map(b => (b.innerText || '').trim()).filter(Boolean);"
            " return JSON.stringify({"
            "   caption: ce ? (ce.innerText || '') : '',"
            "   mentions: ce ? ce.querySelectorAll('span.mention').length : 0,"
            "   hashtags: ce ? [...ce.querySelectorAll('span.mention')]"
            "     .map(m => (m.innerText || '').trim()) : [],"
            "   schedule: ps.map(p => (p.innerText || '').trim()),"
            "   location: loc ? (loc.value || '').trim() : '',"
            "   switches: switches,"
            "   switch_visible: visible,"
            "   submit_label: bs.find(t => t === '预约发布' || t === '发布') || ''"
            " });"
            "})()"
        )
        if not isinstance(result, str):
            return {}
        return cast("dict[str, Any]", json.loads(result))

    def read_video_id(self, *, timeout: float = 30.0, interval: float = 3.0) -> str:
        """回读 ``platform_video_id``。

        ⚠️ **预约发布是「预约即分配 ID」** —— 点完发布后 ID 可能立刻出现在
        作品列表/页面 URL 上。若回读不到 ⇒ **不重试**（ADR-015 决策 6），
        由上层记 ``SUBMITTED_UNVERIFIED``。

        :return: 视频 ID；回读不到返回空串
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            result = self.evaluate(
                "(() => {"
                " const url = location.href || '';"
                " const m = url.match(/[?&]video_id=(\\d+)/) || url.match(/\\/video\\/(\\d+)/);"
                " if (m) return m[1];"
                " const el = document.querySelector('[data-video-id], [data-item-id]');"
                " if (el) {"
                "   const v = el.getAttribute('data-video-id') || el.getAttribute('data-item-id');"
                "   if (v) return v;"
                " }"
                " const a = [...document.querySelectorAll('a[href*=\"video_id=\"]')];"
                " if (a.length) {"
                "   const mm = a[0].getAttribute('href').match(/video_id=(\\d+)/);"
                "   if (mm) return mm[1];"
                " }"
                " return '';"
                "})()"
            )
            if isinstance(result, str) and result.strip():
                return result.strip()
            time.sleep(interval)
        return ""

    # ── 全流程 ────────────────────────────────────────────────────────

    def run(
        self,
        *,
        video: Path,
        title: str,
        description: str,
        hashtags: list[str],
        scheduled_at: datetime | None = None,
        apply_switches: bool = True,
        location: str = "",
        location_expect: str = "",
        work_dir: Path | None = None,
    ) -> PublishResult:
        """跑「选文件 → 填表 → 定时 →（开关）」，**停在点发布前**。

        :param video: 待发布视频
        :param title: 主标题
        :param description: 描述正文
        :param hashtags: 话题词（逐个点选）
        :param scheduled_at: 定时发布时间（None = 不定时）
        :param apply_switches: 是否按 STD-009 §4 设置开关
        :param location: **发布位置**（STD-009 §3.3）。**空 = 不填**
            （位置字段本身可选）；非空 ⇒ 填表时填，失败报错停。
        :param location_expect: 位置候选的期望显示文本（按文本锁定落点）
        :param work_dir: 中间产物目录（截图等）
        :return: :class:`PublishResult`（``status="pending"`` = 停在点发布前）
        """
        caption = build_caption(title, description, hashtags)
        result = PublishResult(caption=caption)

        self.select_file(video)
        self.wait_for_form()

        self.set_caption(caption)
        picked: list[str] = []
        for index, tag in enumerate(hashtags):
            if self.add_hashtag(tag, first=(index == 0)):
                picked.append(tag)
        result.hashtags = tuple(picked)

        # ⚠️ **mention 数必须等于 hashtag 数** —— 纯文本 `#词` 不算话题，
        # 只有 ``<span class="mention">`` 才是真话题（ADR-015 决策 4）。
        mention_count = int(self._mention_count())
        if mention_count != len(hashtags):
            raise PublishError(
                f"mention 数 {mention_count} ≠ hashtag 数 {len(hashtags)} —— 不点发布"
            )

        if scheduled_at is not None:
            result.scheduled_at = self.set_schedule(scheduled_at)

        # ⚠️ **位置在 hashtag 之后、开关之前**（STD-009 §3.3）——
        # 位置是独立字段，与正文/话题/开关互不影响。
        # 空值 ⇒ **跳过不填**（字段本身可选），不报错。
        if location.strip():
            result.location = self.set_location(location, expect=location_expect)

        if apply_switches:
            self.apply_switch_policy()

        result.readback = self.read_form()
        if work_dir is not None:
            # ⚠️ **截图尽力而为**（2026-12-17 真跑实锤）—— Chrome 窗口不可见时
            # ``Page.captureScreenshot`` 不返回帧；表单已经填好了（对发布而言
            # 截图只是留档证据）⇒ 失败只告警、不判该条失败。
            try:
                result.screenshot = str(self.screenshot(work_dir / "before_publish.png"))
            except PublishError as exc:
                print(
                    f"  ⚠️ 发布前截图失败（不阻塞发布准备，仅少一张留档）：{exc}",
                    file=sys.stderr,
                )
        return result

    def close(self) -> None:
        """收尾（关 WS，不关 tab —— tab 由调用方决定）。"""
        self._close_ws()
