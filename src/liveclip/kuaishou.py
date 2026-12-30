"""快手运营后台「讲解回放」素材入口（3.0 包 A，ADR-058 / ADR-060 / ADR-061）。

**纯接口抓取，不做浏览器自动化**（取证结论，2026-12-29）::

    POST https://zs.kwaixiaodian.com/rest/pc/live/assistant/shopCar/getItemVideoRecordList
    Content-Type: application/json
    Cookie: <快手小店登录会话>       ← 必需（无 cookie → result=109）

- **无额外签名 header**：带 ``Content-Type`` + cookie 即可（页面上下文实测重放成功）。
- **没有批量导出** ⇒ 只能分页（``pageSize`` 实测 10/50/100 均可）。
- 响应每条带 ``photoInfo`` = **无签名、无 query 的 mp4 直链**（curl Range 实测 206）
  ⇒ 复用 :func:`liveclip.download.fetch_replay`（分片 + 断点续传 + 幂等跳过）。

流程（:func:`ingest_window`）::

    time window (毫秒时间戳) → 分页拉列表
      → **入口 gate 三条（快手私有判据，ADR-058 决策 7，任一不过 → 淘汰留痕不下载）**：
          ① quality == 1
          ② itemId 存在（非空非 0）
          ③ 款号可反查（resolve_product 查到款号；查不到 = 「商品详情查不到」淘汰）
      → unit_id = ks_<itemId>_<videoId> → fetch_replay 下载
      → data/raw/ks_<itemId>/<videoId>/ks_<itemId>_<videoId>.mp4（两层目录，ADR-058 决策 2）
      → data/raw/ks_<itemId>/<videoId>/meta.json（write_unit_meta）
      → data/raw/kuaishou_manifest_<时间窗>.json（全部条目 + 淘汰理由 + 下载结果 + 失败原因）

⚠️ **只读**：不发布、不点任何页面按钮、不改后台数据。
⚠️ **cookie 只用于本次请求** —— 不落盘、不写进 manifest / 日志。
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from liveclip.core.config import SkuLayout, load_sku_layout
from liveclip.core.meta import UnitMeta, read_unit_meta, write_unit_meta
from liveclip.core.workspace import Workspace, make_unit_id
from liveclip.download import DownloadError, fetch_replay
from liveclip.product_resolve import (
    ProductInfo,
    ProductSource,
    Unknown,
    load_kuaishou_sources,
    load_resolve_cache,
    resolve_product,
    save_resolve_cache,
)

__all__ = [
    "API_LIST_URL",
    "DEFAULT_PAGE_INTERVAL_SECONDS",
    "DEFAULT_PAGE_SIZE",
    "INGEST_QUALITY_OK",
    "GateDecision",
    "IngestSummary",
    "KuaishouError",
    "fetch_record_list",
    "gate_record",
    "ingest_window",
    "load_browser_cookies",
    "manifest_path",
    "parse_duration_zh",
    "window_label",
]

#: 讲解回放列表接口（XHR JSON）
API_LIST_URL = "https://zs.kwaixiaodian.com/rest/pc/live/assistant/shopCar/getItemVideoRecordList"
#: 路由/接口所在域名（cookie 取值用）
API_HOST = "zs.kwaixiaodian.com"
#: 从浏览器取 cookie 时要的域后缀（快手小店 cookie 分布在 kwaixiaodian.com 各子域）
COOKIE_DOMAINS: tuple[str, ...] = ("kwaixiaodian.com", "kuaishou.com")

#: 默认每页条数（实测 100 可）
DEFAULT_PAGE_SIZE = 100
#: 翻页间隔（秒）—— 频控未验证，翻页之间留间隔（prompt §1.5 ≥0.5s）
DEFAULT_PAGE_INTERVAL_SECONDS = 0.5

#: 第一层筛：质量标签「合格」对应 ``quality == 1``
INGEST_QUALITY_OK = 1

#: 请求体默认值（取证实测；``queryTimeStart/End`` 与 ``pageNum/pageSize`` 由调用方填）
_BASE_BODY: dict[str, Any] = {
    "type": 10,  # 「全部」Tab
    "videoId": 0,
    "itemId": 0,
    "publishStatus": 0,
    "dataIntervalStart": 0,
    "dataIntervalEnd": 0,
    "publishType": 0,
    "itemRecordDisplay": 0,
    "isAsc": True,
}

#: 没登录时接口返回的 result（取证实测）
_RESULT_NOT_LOGIN = 109


class KuaishouError(RuntimeError):
    """快手入口抓取失败（未登录 / 频控 / 响应异常）。"""


# ══════════════════════════════════════════════════════════════════════════
# Cookie：从已登录的 Chrome（CDP 9222）取，只用于本次请求，不落盘
# ══════════════════════════════════════════════════════════════════════════


def load_browser_cookies(
    *,
    port: int = 9222,
    domains: Iterable[str] = COOKIE_DOMAINS,
    timeout: float = 10.0,
) -> dict[str, str]:
    """从 Chrome（CDP）读 kuaishou 域 cookie → ``{name: value}``。

    ⚠️ **只取内存里的会话 cookie，不写盘、不打印值**（安全红线）。
    走 browser 级 websocket（``/json/version`` 的 ``webSocketDebuggerUrl``）调
    ``Storage.getCookies`` —— 页面级只能看当前 URL 的 cookie，拿不全多域会话。

    :raises KuaishouError: CDP 连不上 / 取不到 kwaixiaodian cookie（如实报测不到）
    """
    import websocket  # websocket-client（已在依赖里，publish.py 同款）

    suffixes = tuple(d.lower().lstrip(".") for d in domains)
    try:
        version = httpx.get(f"http://127.0.0.1:{port}/json/version", timeout=timeout).json()
    except Exception as exc:
        raise KuaishouError(
            f"连不上本机 Chrome 调试端口 {port}（需以 --remote-debugging-port 启动并已登录快手小店）：{exc}"
        ) from exc
    ws_url = version.get("webSocketDebuggerUrl", "")
    if not ws_url:
        raise KuaishouError(f"Chrome 调试端口 {port} 未返回 webSocketDebuggerUrl")

    try:
        conn = websocket.create_connection(ws_url, timeout=timeout)
    except Exception as exc:
        raise KuaishouError(f"连接 Chrome CDP 失败：{exc}") from exc
    try:
        conn.send(json.dumps({"id": 1, "method": "Storage.getCookies", "params": {}}))
        while True:
            message = json.loads(conn.recv())
            if message.get("id") == 1:
                break
    except Exception as exc:
        raise KuaishouError(f"读取 Chrome cookie 失败：{exc}") from exc
    finally:
        with contextlib.suppress(Exception):
            conn.close()

    if "error" in message:
        raise KuaishouError(f"Storage.getCookies 报错：{message['error']}")

    jar: dict[str, str] = {}
    for cookie in (message.get("result") or {}).get("cookies", []) or []:
        host = str(cookie.get("domain", "")).lower().lstrip(".")
        if not host.endswith(suffixes):
            continue
        name = str(cookie.get("name", "") or "")
        value = str(cookie.get("value", "") or "")
        if name:
            jar[name] = value

    if not jar:
        # 这里只判「有没有拿到 cookie」，不判「cookie 是否有效」——
        # 有效性由接口 result==109 兜底报告（不猜登录态）。
        raise KuaishouError(
            f"Chrome 里没有快手域（{'/'.join(suffixes)}）的 cookie —— 请先在 Chrome 登录快手小店后台"
        )
    return jar


def _cookie_header(jar: Mapping[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in jar.items())


# ══════════════════════════════════════════════════════════════════════════
# 列表抓取
# ══════════════════════════════════════════════════════════════════════════


def _build_body(
    *,
    time_start_ms: int,
    time_end_ms: int,
    page_num: int,
    page_size: int,
) -> dict[str, Any]:
    return {
        **_BASE_BODY,
        "queryTimeStart": int(time_start_ms),
        "queryTimeEnd": int(time_end_ms),
        "pageNum": int(page_num),
        "pageSize": int(page_size),
    }


def fetch_record_list(
    cookies: Mapping[str, str],
    *,
    time_start_ms: int,
    time_end_ms: int,
    page_size: int = DEFAULT_PAGE_SIZE,
    page_interval_seconds: float = DEFAULT_PAGE_INTERVAL_SECONDS,
    client: httpx.Client | None = None,
    max_pages: int | None = None,
    progress: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """在时间窗内分页拉全讲解回放记录。

    :param cookies: 快手域 cookie（:func:`load_browser_cookies` 的返回）
    :param time_start_ms: 录制时间窗起点（**毫秒时间戳**）
    :param time_end_ms: 终点（毫秒时间戳）
    :param page_size: 每页条数（默认 100）
    :param page_interval_seconds: 翻页间隔（防频控；遇 429 立即停不重试硬闯）
    :param client: 测试注入口（默认自建 httpx.Client）
    :param max_pages: 最多翻几页（防呆；``None`` = 不限）
    :param progress: 可选回调 ``(page_num, got, total) -> None``（打日志用）
    :return: ``(records, meta)`` —— records 按 videoId 去重；meta 含 total/pages 等
    :raises KuaishouError: 未登录（result=109）/ 429 / 响应异常
    """
    if time_start_ms <= 0 or time_end_ms <= 0:
        raise KuaishouError("时间窗必须给正的毫秒时间戳（--time-start/--time-end，不写死默认值）")
    if time_end_ms <= time_start_ms:
        raise KuaishouError(f"时间窗非法：time_end({time_end_ms}) <= time_start({time_start_ms})")

    own_client = client is None
    http = client or httpx.Client(timeout=30.0)
    headers = {
        "Content-Type": "application/json",
        "Cookie": _cookie_header(cookies),
        "Referer": "https://zs.kwaixiaodian.com/page/record-playback",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
        ),
    }
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    total = 0
    page = 0
    try:
        while True:
            page += 1
            if max_pages is not None and page > max_pages:
                break
            if page > 1 and page_interval_seconds > 0:
                time.sleep(page_interval_seconds)
            resp = http.post(
                API_LIST_URL,
                json=_build_body(
                    time_start_ms=time_start_ms,
                    time_end_ms=time_end_ms,
                    page_num=page,
                    page_size=page_size,
                ),
                headers=headers,
            )
            if resp.status_code == 429:
                raise KuaishouError(
                    f"列表接口返回 429（频控）—— 第 {page} 页停手，已拉到 {len(records)} 条；不重试硬闯"
                )
            if resp.status_code != 200:
                raise KuaishouError(f"列表接口 HTTP {resp.status_code}（第 {page} 页）")
            try:
                payload = resp.json()
            except ValueError as exc:
                raise KuaishouError(f"列表接口返回非 JSON（第 {page} 页）：{exc}") from exc
            result = payload.get("result")
            if result == _RESULT_NOT_LOGIN:
                raise KuaishouError(
                    "日志登录态失效（result=109）—— 请在 Chrome 重新登录快手小店后台后再跑"
                )
            if result != 1:
                raise KuaishouError(
                    f"列表接口 result={result}（{payload.get('error_msg', '')}）页面 {page}"
                )
            data = payload.get("data") or {}
            total = int(data.get("total", 0) or 0)
            rows = data.get("itemVideoRecordList") or []
            if progress is not None:
                progress(page, len(rows), total)
            if not rows:
                break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                key = str(row.get("videoId", ""))
                if key in seen:
                    continue
                seen.add(key)
                records.append(row)
            if len(records) >= total or len(rows) < page_size:
                break
    finally:
        if own_client:
            http.close()
    meta = {
        "total": total,
        "fetched": len(records),
        "pages": page,
        "page_size": page_size,
    }
    return records, meta


# ══════════════════════════════════════════════════════════════════════════
# 小工具
# ══════════════════════════════════════════════════════════════════════════


def parse_duration_zh(text: str) -> float | None:
    """中文时长串 → 秒（取证样本形态：``"7分38秒"`` / ``"20分7秒"`` / ``"18秒"``）。

    解析不了返回 ``None``（不硬猜）。
    """
    raw = (text or "").strip()
    if not raw:
        return None
    match = re.fullmatch(r"(?:(\d+)\s*(?:小时|时))?\s*(?:(\d+)\s*分)?\s*(?:(\d+)\s*秒)?", raw)
    if not match or not any(match.groups()):
        # 纯数字（秒数）也认
        try:
            return float(raw)
        except ValueError:
            return None
    hours, minutes, seconds = (int(g) if g else 0 for g in match.groups())
    return float(hours * 3600 + minutes * 60 + seconds)


def window_label(time_start_ms: int, time_end_ms: int) -> str:
    """时间窗 → 文件名片段（毫秒时间戳原样，避免本地时区歧义）。"""
    return f"{int(time_start_ms)}-{int(time_end_ms)}"


def manifest_path(root: Path, time_start_ms: int, time_end_ms: int) -> Path:
    """manifest 落盘路径：``<root>/raw/kuaishou_manifest_<窗>.json``。"""
    return root / "raw" / f"kuaishou_manifest_{window_label(time_start_ms, time_end_ms)}.json"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


#: manifest 每条保留的记录字段（取证 23 字段里的消费用子集 + 数据字段）
_RECORD_FIELDS: tuple[str, ...] = (
    "videoId",
    "itemId",
    "itemTitle",
    "photoInfo",
    "coverInfo",
    "duration",
    "videoTime",
    "liveStreamId",
    "quality",
    "videoType",
    "amountGmv",
    "shortVideoGmv",
    "itemShowCnt",
    "itemClickCnt",
    "showVideoBuyerNum",
)


def _pick_record(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in _RECORD_FIELDS}


# ══════════════════════════════════════════════════════════════════════════
# 入口 gate（快手私有判据，ADR-058 决策 7）+ 入口编排
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class GateDecision:
    """快手入口 gate 判定结果（三条之一不过 → 淘汰）。

    | 条件 | 不过时的 ``reason`` |
    |---|---|
    | ``quality == 1`` | ``quality=<q>（非合格…）`` |
    | ``itemId`` 存在（非空非 0） | 缺商品 ID |
    | 款号可反查（``resolve_product`` 查到非空款号） | 商品详情查不到（款号不可反查） |
    """

    passed: bool
    reason: str
    video_id: str
    item_id: str
    unit_id: str
    style_code: str = ""
    product_source: str = ""
    matched_by: str = ""
    product_title: str = ""
    #: 反查因数据源报错/频控未完成判定（**不是「查不到」**，不记「不适用」）
    transient_error: bool = False


@dataclass(frozen=True, slots=True)
class IngestSummary:
    """一次时间窗入库的汇总（CLI 打印 / 报告用）。"""

    manifest_path: Path
    fetched: int
    quality_ok: int
    skipped_quality: int
    skipped_missing_item: int
    skipped_product: int
    gate_errors: int
    gate_passed: int
    downloaded: int
    already_present: int
    failed: int
    capped: int
    gate_reused: int = 0


def _clean_item_id(value: Any) -> str:
    """itemId → 字符串；空 / 0 视为「缺商品 ID」（返回空串）。"""
    text = str(value if value is not None else "").strip()
    if not text or text == "0":
        return ""
    return text


#: 反查瞬时错误（频控 400002 / 网络）时的重试退避（秒）
GATE_RETRY_BACKOFF: tuple[float, ...] = (5.0, 10.0)
#: 入口 gate 逐条反查的间隔（秒，防频控 400002）
DEFAULT_GATE_INTERVAL_SECONDS = 3.0


def _resolve_with_retry(
    item_id: str,
    title: str,
    *,
    sources: Sequence[ProductSource],
    cache: dict[str, Any] | None,
    layout: SkuLayout | None = None,
) -> ProductInfo | Unknown:
    """``resolve_product`` + 瞬时错误退避重试（频控 400002 实测会偶发）。"""
    result: ProductInfo | Unknown = resolve_product(
        item_id, title, sources=sources, cache=cache, layout=layout
    )
    for backoff in GATE_RETRY_BACKOFF:
        if isinstance(result, ProductInfo) and result.style_code:
            return result
        if isinstance(result, Unknown) and not result.source_errors:
            return result  # 确定查不到（不是瞬时错误）
        time.sleep(backoff)
        result = resolve_product(item_id, title, sources=sources, cache=cache, layout=layout)
    return result


def gate_record(
    row: Mapping[str, Any],
    *,
    sources: Sequence[ProductSource],
    cache: dict[str, Any] | None = None,
    layout: SkuLayout | None = None,
) -> GateDecision:
    """快手入口 gate：**三条任一不过 → 淘汰**（``passed=False`` + 理由）。

    1. ``quality == 1``（合格）
    2. ``itemId`` 存在（非空非 0）
    3. **款号可反查**（``resolve_product(itemId, title)`` 命中且款号非空；
       查不到 → 理由「商品详情查不到」）

    这三条是**快手 source 的私有判据**（收敛在本模块，不写进通用编排）。
    """
    video_id = str(row.get("videoId", "") or "").strip()
    quality = row.get("quality")
    if quality != INGEST_QUALITY_OK:
        return GateDecision(
            passed=False,
            reason=f"quality={quality}（非合格，第一层筛不下载）",
            video_id=video_id,
            item_id=_clean_item_id(row.get("itemId")),
            unit_id="",
        )
    item_id = _clean_item_id(row.get("itemId"))
    if not item_id:
        return GateDecision(
            passed=False,
            reason="缺商品ID（itemId 为空/0，无法组 unit_id 与反查款号）",
            video_id=video_id,
            item_id="",
            unit_id="",
        )
    if not video_id:
        return GateDecision(
            passed=False,
            reason="缺 videoId（无法组 unit_id）",
            video_id="",
            item_id=item_id,
            unit_id="",
        )
    unit_id = make_unit_id("kuaishou", video_id, item_id=item_id)
    title = str(row.get("itemTitle", "") or "")
    result: ProductInfo | Unknown = _resolve_with_retry(
        item_id, title, sources=sources, cache=cache, layout=layout
    )
    if isinstance(result, Unknown):
        if result.source_errors:
            return GateDecision(
                passed=False,
                reason=(
                    "商品反查未完成（数据源报错/频控，不是「查不到」）："
                    + "；".join(result.source_errors[:2])
                ),
                video_id=video_id,
                item_id=item_id,
                unit_id=unit_id,
                transient_error=True,
            )
        return GateDecision(
            passed=False,
            reason=f"商品详情查不到（款号不可反查：{result.reason}）",
            video_id=video_id,
            item_id=item_id,
            unit_id=unit_id,
        )
    if not result.style_code:
        return GateDecision(
            passed=False,
            reason="商品详情查不到（已命中商品但 SKU 解析不出款号）",
            video_id=video_id,
            item_id=item_id,
            unit_id=unit_id,
            product_source=result.source,
            matched_by=result.matched_by,
            product_title=result.title,
        )
    return GateDecision(
        passed=True,
        reason="",
        video_id=video_id,
        item_id=item_id,
        unit_id=unit_id,
        style_code=result.style_code,
        product_source=result.source,
        matched_by=result.matched_by,
        product_title=result.title,
    )


def ingest_window(
    root: Path,
    *,
    cookies: Mapping[str, str],
    time_start_ms: int,
    time_end_ms: int,
    page_size: int = DEFAULT_PAGE_SIZE,
    page_interval_seconds: float = DEFAULT_PAGE_INTERVAL_SECONDS,
    max_downloads: int = 10,
    download: bool = True,
    client: httpx.Client | None = None,
    progress: Any = None,
    config_path: Path | None = None,
    sources: Sequence[ProductSource] | None = None,
    gate_interval_seconds: float = DEFAULT_GATE_INTERVAL_SECONDS,
) -> tuple[IngestSummary, dict[str, Any]]:
    """把一个时间窗的讲解回放抓下来入库（读列表 → gate 三条 → 下载 → meta → manifest）。

    :param root: 数据根（``data/``）
    :param cookies: 快手域 cookie（仅用于直播回放列表抓取；商品反查源各自
        按账号段 ``cdp_port`` 独立取 cookie）
    :param time_start_ms / time_end_ms: **录制时间窗**（毫秒时间戳）
    :param max_downloads: 本次最多下载几条（开发期小批量上限；超出留痕不下载）
    :param download: ``False`` = 只抓列表 + gate + 写 manifest（dry-run，不下载）
    :param config_path: 读 ``platform == "kuaishou"`` 的账号段作商品反查数据源
        （默认 ``config.toml``）
    :param sources: 测试注入口（默认按 ``config_path`` 造）
    :param gate_interval_seconds: 逐条款号反查的间隔（秒，防频控；已缓存的 itemId 不等待）
    :return: ``(summary, manifest_payload)``
    """
    records, list_meta = fetch_record_list(
        cookies,
        time_start_ms=time_start_ms,
        time_end_ms=time_end_ms,
        page_size=page_size,
        page_interval_seconds=page_interval_seconds,
        client=client,
        progress=progress,
    )

    if sources is None:
        sources = load_kuaishou_sources(
            config_path if config_path is not None else Path("config.toml"),
        )
    layout_path = config_path if config_path is not None else Path("config.toml")
    layout = load_sku_layout(layout_path) if layout_path.exists() else SkuLayout()
    cache = load_resolve_cache(root)

    entries: list[dict[str, Any]] = []
    quality_ok = 0
    skipped_quality = 0
    skipped_missing_item = 0
    skipped_product = 0
    gate_errors = 0
    gate_passed = 0
    gate_reused = 0
    seen_item_ids: set[str] = set()
    # 本次运行内的**按 itemId 去重**：同 itemId 的多条回放只反查一次 ——
    # 结果（含「频控/报错未判定」）在本次运行内复用，不再重复打接口
    # （负缓存只记「确定查不到」，瞬时错误不进缓存 ⇒ 只在本次 memo）。
    decision_memo: dict[str, GateDecision] = {}
    downloaded = 0
    already_present = 0
    failed = 0
    capped = 0
    attempts = 0

    for row in records:
        entry = _pick_record(row)
        video_id = str(row.get("videoId", "") or "")
        entry["unit_id"] = None
        entry["status"] = "pending"
        entry["applicable"] = None
        entry["skipped_reason"] = None
        entry["style_code"] = None
        entry["product_source"] = None
        entry["matched_by"] = None
        entry["sales"] = {"state": "unknown", "value": None, "note": "销量通道待取证"}
        entry["dest"] = None
        entry["sha256"] = None
        entry["error"] = None

        probe_item = _clean_item_id(row.get("itemId"))
        if (
            gate_interval_seconds > 0
            and probe_item
            and row.get("quality") == INGEST_QUALITY_OK
            and probe_item not in seen_item_ids
        ):
            time.sleep(gate_interval_seconds)
        if probe_item:
            seen_item_ids.add(probe_item)
        reuse_key = f"{probe_item}|{row.get('quality')}"
        if probe_item and row.get("quality") == INGEST_QUALITY_OK and reuse_key in decision_memo:
            cached_decision = decision_memo[reuse_key]
            decision = dataclasses.replace(
                cached_decision,
                video_id=video_id,
                unit_id=make_unit_id("kuaishou", video_id, item_id=probe_item),
            )
            gate_reused += 1
        else:
            decision = gate_record(row, sources=sources, cache=cache, layout=layout)
            if probe_item and row.get("quality") == INGEST_QUALITY_OK:
                decision_memo[reuse_key] = decision
        if not decision.passed:
            if decision.transient_error:
                # 反查被频控/报错卡住 ≠ 判「不适用」：单列，不下载、不计淘汰
                gate_errors += 1
                entry["status"] = "gate_error"
                entry["applicable"] = None
                entry["error"] = decision.reason
            else:
                entry["status"] = "skipped"
                entry["applicable"] = False
                entry["skipped_reason"] = decision.reason
                if "quality=" in decision.reason:
                    skipped_quality += 1
                elif "缺商品ID" in decision.reason or "缺 videoId" in decision.reason:
                    skipped_missing_item += 1
                else:
                    skipped_product += 1
            entry["unit_id"] = decision.unit_id or None
            entries.append(entry)
            continue

        quality_ok += 1
        gate_passed += 1
        unit_id = decision.unit_id
        entry["unit_id"] = unit_id
        entry["applicable"] = True
        entry["style_code"] = decision.style_code
        entry["product_source"] = decision.product_source
        entry["matched_by"] = decision.matched_by
        ws = Workspace(root=root, session_id=unit_id)
        dest = ws.raw / f"{unit_id}.mp4"
        meta = UnitMeta(
            unit_id=unit_id,
            platform="kuaishou",
            source_id=video_id,
            video_id=video_id,
            item_id=decision.item_id,
            item_title=str(row.get("itemTitle", "") or ""),
            quality=int(row.get("quality", 0) or 0),
            live_stream_id=str(row.get("liveStreamId", "") or ""),
            video_time=int(row.get("videoTime", 0) or 0),
            photo_info=str(row.get("photoInfo", "") or ""),
            duration=str(row.get("duration", "") or ""),
            duration_seconds=parse_duration_zh(str(row.get("duration", "") or "")) or 0.0,
        )

        if not download:
            entry["status"] = "dry_run"
            entry["dest"] = str(dest)
            entries.append(entry)
            continue

        if attempts >= max_downloads:
            capped += 1
            entry["status"] = "skipped"
            entry["skipped_reason"] = f"超出本次下载上限（max_downloads={max_downloads}）"
            entries.append(entry)
            continue

        url = str(row.get("photoInfo", "") or "")
        if not url:
            failed += 1
            entry["status"] = "download_failed"
            entry["error"] = "缺 photoInfo（mp4 直链）"
            entries.append(entry)
            continue

        attempts += 1
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            existed = dest.exists() and dest.stat().st_size > 0
            result = fetch_replay(url, dest)
            sha = _sha256_file(dest)
            meta = dataclasses.replace(meta, sha256=sha, size_bytes=dest.stat().st_size)
            write_unit_meta(dest.parent, meta)
            entry["dest"] = str(dest)
            entry["sha256"] = sha
            entry["status"] = "already_present" if (existed and result.skipped) else "downloaded"
            entry["bytes"] = result.total_bytes
            if existed and result.skipped:
                already_present += 1
            else:
                downloaded += 1
        except (DownloadError, OSError) as exc:
            failed += 1
            entry["status"] = "download_failed"
            entry["error"] = str(exc)
        entries.append(entry)

    save_resolve_cache(root, cache)
    summary = IngestSummary(
        manifest_path=manifest_path(root, time_start_ms, time_end_ms),
        fetched=list_meta["fetched"],
        quality_ok=quality_ok,
        skipped_quality=skipped_quality,
        skipped_missing_item=skipped_missing_item,
        skipped_product=skipped_product,
        gate_errors=gate_errors,
        gate_passed=gate_passed,
        gate_reused=gate_reused,
        downloaded=downloaded,
        already_present=already_present,
        failed=failed,
        capped=capped,
    )
    payload = {
        "platform": "kuaishou",
        "source": API_LIST_URL,
        "time_start": int(time_start_ms),
        "time_end": int(time_end_ms),
        "time_start_iso": _ms_to_iso(time_start_ms),
        "time_end_iso": _ms_to_iso(time_end_ms),
        "fetched_at": _now_iso(),
        "params": {
            "time_start": int(time_start_ms),
            "time_end": int(time_end_ms),
            "page_size": page_size,
            "page_interval_seconds": page_interval_seconds,
            "max_downloads": max_downloads,
            "download": download,
        },
        "gate": {
            "criteria": [
                "quality == 1",
                "itemId 存在（非空非 0）",
                "款号可反查（resolve_product 查到款号）",
            ],
            "any_fail": "淘汰（判「不适用」+ 理由，不下载；批处理继续下一条）",
        },
        "list_total": list_meta["total"],
        "fetched": list_meta["fetched"],
        "pages": list_meta["pages"],
        "counts": {
            "fetched": list_meta["fetched"],
            "quality_ok": quality_ok,
            "skipped_quality": skipped_quality,
            "skipped_missing_item": skipped_missing_item,
            "skipped_product": skipped_product,
            "gate_errors": gate_errors,
            "gate_passed": gate_passed,
            "gate_reused": gate_reused,
            "unique_item_ids": len(
                {
                    _clean_item_id(r.get("itemId"))
                    for r in records
                    if _clean_item_id(r.get("itemId"))
                }
            ),
            "downloaded": downloaded,
            "already_present": already_present,
            "failed": failed,
            "capped": capped,
        },
        "entries": entries,
    }
    out_path = summary.manifest_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary, payload


def _ms_to_iso(ms: int) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000.0).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return ""


def read_manifest(path: Path) -> dict[str, Any]:
    """读 manifest（测试 / 下游用）。"""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise KuaishouError(f"manifest 根节点不是对象：{path}")
    return payload


def read_unit_product(root: Path, unit_id: str) -> tuple[str, str]:
    """从 ``data/raw/<unit_dir>/meta.json`` 取 ``(item_id, item_title)``（商品反查的入参）。"""
    ws = Workspace(root=root, session_id=unit_id)
    meta = read_unit_meta(ws.raw)
    if meta is None:
        raise KuaishouError(f"缺少单位元数据 {ws.raw / 'meta.json'}")
    return str(meta.item_id), str(meta.item_title)
