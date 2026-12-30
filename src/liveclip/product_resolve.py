"""商品反查：``resolve_product(product_id, title) → ProductInfo | Unknown``（ADR-061 决策 5）。

**纯查询能力，代码零店铺分支**：

- 数据源 = ``config.toml`` 里 ``platform == "kuaishou"`` 的账号段（每段 = 一个源，
  谁先命中用谁，结果带 ``source`` 作 provenance）。**加源 = 加一段配置**。
- **不按 ID 尾号/前缀判断归属、不维护 product → shop 路由表、不出现任何店铺分支**。
- 查询顺序：先按 ``product_id`` **精确**轮询全部源 → 全落空再按 ``title`` **精确**轮询
  → 仍落空 = ``Unknown``（**不是错误**，不阻断链路）。
- **标题只认精确匹配**（去首尾空白后全等）—— 模糊/近似一律不认（取证：近似名会错配到别的款）。
- **款号两级后果（ADR-061 决策 5）**：**款号查不到 → 入口 gate 淘汰该回放**
  （理由「商品详情查不到」，不下载、不组 unit_id、不硬剪 —— 由 ``kuaishou.gate_record``
  消费本模块的 ``Unknown``）；**仅销量查不到 → 照常剪**，销量信号降「未知」不参与排序。
- **销量三态（有 / 零 / 未知）**：销量通道**尚未取证** ⇒ 恒为「未知」——
  ⚠️「未知」绝不写成 ``0``；销量信号不参与，只用内容质量，并记录已试过哪些源。
- **缓存**（含「已知查不到」的 product_id）：``data/cache/product_resolve_cache.json``
  —— N 源 × 561 商品最坏要 N×561 次调用，别每次重试白跑。
- **SKU 编码解析**（实测口径，勿猜）：``<款号>-<颜色>-<尺码>``，款号本身可含 ``-``
  （``991-88K2196`` / ``708-X1580-1``）⇒ **从右切两段**（最后 = 码、倒数第二 = 色、
  其余 = 款号），**不能取第一段**。异常格式（单规格/套装/无码）解析失败 ⇒ 款号为空，
  入口 gate 按「款号不可反查」淘汰（不硬猜）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

from liveclip.core.config import SkuLayout

__all__ = [
    "KuaishouProductSource",
    "ProductInfo",
    "ProductSource",
    "ProductSourceError",
    "SkuParts",
    "Unknown",
    "format_sku_no",
    "load_kuaishou_sources",
    "load_resolve_cache",
    "parse_sku_no",
    "product_style_code",
    "resolve_product",
    "save_resolve_cache",
    "suggest_style_code",
]

#: 销量通道状态（本轮未取证 ⇒ 恒未知，绝不写 0）
SALES_UNKNOWN_NOTE = "销量通道待取证"

# ── 快手小店只读接口（取证：kuaishou_goods_sku.md）──────────────────────────
KS_RENDER_URL = "https://s.kwaixiaodian.com/rest/pc/product/manage/item/publish/render?caver=2"
KS_QUERY_LIST_URL = "https://s.kwaixiaodian.com/rest/pc/product/manage/kcf/item/manager/queryList"


class ProductSourceError(RuntimeError):
    """某个数据源本次查不了（cookie 缺失 / 网络错误）—— 记入 tried，不阻断其它源。"""


@dataclass(frozen=True, slots=True)
class SkuParts:
    """``skuNo`` 从右切两段的解析结果。"""

    sku_no: str
    style_code: str
    color: str
    size: str


def parse_sku_no(sku_no: str, layout: SkuLayout | None = None) -> SkuParts | None:
    """``<款号>-<颜色>-<尺码>`` → :class:`SkuParts`（**从右切尾部段**，ADR-063）。

    ``layout`` 缺省（``None``）= 默认 :class:`SkuLayout`（``-`` 分隔，从右
    依次 ``size`` / ``color``）—— 与历史行为完全等价。款号本身可含 ``-`` / ``/``
    （``708-X1580-1-黑色-L`` → 款号 ``708-X1580-1``）。
    段数不足 / 款号或尾部字段为空 → ``None``（异常格式不硬猜）。
    """
    lay = layout if layout is not None else SkuLayout()
    raw = (sku_no or "").strip()
    if not raw:
        return None
    parts = raw.split(lay.separator)
    n_tail = len(lay.trailing)
    if len(parts) < n_tail + 1:
        return None
    size = ""
    color = ""
    for i, field_name in enumerate(lay.trailing):
        value = parts[-(i + 1)].strip()
        if field_name == "size":
            size = value
        elif field_name == "color":
            color = value
    head = parts[:-n_tail] if n_tail else parts
    style_code = lay.separator.join(head).strip()
    if not style_code or not color or not size:
        return None
    return SkuParts(sku_no=raw, style_code=style_code, color=color, size=size)


def format_sku_no(style_code: str, color: str, size: str) -> str:
    """组装 ``skuNo``（测试/展示用）。"""
    return f"{style_code}-{color}-{size}"


@dataclass(frozen=True, slots=True)
class ProductInfo:
    """反查命中（某源查到）。"""

    product_id: str
    title: str
    style_code: str
    sku_codes: tuple[str, ...] = ()
    colors: tuple[str, ...] = ()
    sizes: tuple[str, ...] = ()
    unparsed_skus: tuple[str, ...] = ()
    source: str = ""
    matched_by: str = "product_id"  # product_id / title

    def to_dict(self) -> dict[str, object]:
        return {
            "status": "found",
            "product_id": self.product_id,
            "title": self.title,
            "style_code": self.style_code,
            "sku_codes": list(self.sku_codes),
            "colors": list(self.colors),
            "sizes": list(self.sizes),
            "unparsed_skus": list(self.unparsed_skus),
            "source": self.source,
            "matched_by": self.matched_by,
        }


@dataclass(frozen=True, slots=True)
class Unknown:
    """反查全落空（纯查询结果，不是异常）。

    入口 gate 把它判「商品详情查不到」→ **淘汰该回放**（ADR-061 决策 5）；
    单独跑 ``product_resolve`` 步骤时按硬失败报（款号是出片硬前提）。
    """

    product_id: str
    title: str
    reason: str
    tried_sources: tuple[str, ...] = ()
    tried_keys: tuple[str, ...] = ()
    source_errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "status": "unknown",
            "product_id": self.product_id,
            "title": self.title,
            "reason": self.reason,
            "tried_sources": list(self.tried_sources),
            "tried_keys": list(self.tried_keys),
            "source_errors": list(self.source_errors),
        }


def sales_unknown_block(tried_sources: Sequence[str]) -> dict[str, object]:
    """销量三态里的「未知」块（通道待取证 ⇒ 恒未知；**不写 0**）。"""
    return {
        "state": "unknown",
        "value": None,
        "tried_sources": list(tried_sources),
        "note": SALES_UNKNOWN_NOTE,
    }


class ProductSource(Protocol):
    """商品数据源协议（每个配置账号段 = 一个实现）。"""

    name: str

    def query_by_item_id(self, item_id: str) -> dict[str, Any] | None: ...

    def query_by_title(self, title: str) -> dict[str, Any] | None: ...


class KuaishouProductSource:
    """快手小店商品数据源（只读接口 + 浏览器登录态 cookie）。

    - ``query_by_item_id``：``publish/render``（model=detail）；``result=1`` 命中，
      ``result=5110001``（商品不存在）⇒ miss；其余结果抛 :class:`ProductSourceError`。
    - ``query_by_title``：``queryList`` 的 ``titleLikeQuery`` → 取**标题完全相等**的那条
      （近似一律不认），返回其 itemId；后续再按 itemId 取详情。
    """

    def __init__(
        self,
        name: str,
        *,
        cookies: Mapping[str, str] | None = None,
        port: int = 9222,
        client: httpx.Client | None = None,
    ) -> None:
        self.name = name
        self._port = port
        self._cookies = cookies
        self._client = client

    def _headers(self) -> dict[str, str]:
        if self._cookies is None:
            from liveclip.kuaishou import load_browser_cookies

            self._cookies = load_browser_cookies(port=self._port)
        cookie = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        csrf = self._cookies.get("KS-CSRF-Token", "")
        # 照抄真实浏览器 headers（2026-12-30 CDP 抓包）。缺 KS-CSRF-Token /
        # kpn / kpf / 完整 UA 指纹会被快手风控识别为脚本请求，返回 400002。
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Cookie": cookie,
            "Referer": "https://s.kwaixiaodian.com/zone/goods/v1/list",
            "Origin": "https://s.kwaixiaodian.com",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
            "kpn": "KWAIXIAODIAN",
            "kpf": "PC_WEB",
            "KS-CSRF-Token": csrf,
            "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"macOS"',
        }

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=30.0)
        return self._client

    def query_by_item_id(self, item_id: str) -> dict[str, Any] | None:
        try:
            resp = self._http().post(
                KS_RENDER_URL,
                json={
                    "step": 1,
                    "model": "detail",
                    "itemId": str(item_id),
                    "isCopy": False,
                    "profileBiz": None,
                    "profileTopicId": None,
                },
                headers=self._headers(),
            )
        except Exception as exc:
            raise ProductSourceError(f"{self.name}: 详情接口请求失败：{exc}") from exc
        if resp.status_code != 200:
            raise ProductSourceError(f"{self.name}: 详情接口 HTTP {resp.status_code}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ProductSourceError(f"{self.name}: 详情接口返回非 JSON：{exc}") from exc
        result = payload.get("result")
        if result == 1:
            return {"item_id": str(item_id), "skus": _collect_sku_nos(payload)}
        if result == 5110001:
            return None  # 商品不存在（含另一店商品：该源查不到）
        raise ProductSourceError(
            f"{self.name}: 详情接口 result={result}（{payload.get('error_msg', '')}）"
        )

    def query_by_title(self, title: str) -> dict[str, Any] | None:
        target = (title or "").strip()
        if not target:
            return None
        try:
            resp = self._http().post(
                KS_QUERY_LIST_URL,
                json={
                    "managerTab": "ON_SALE",
                    "pagination": {"curPage": 1, "pageSize": 50},
                    "queryForm": {
                        "soldQuantityPeriodQuery": "",
                        "itemProfileQuery": "normal",
                        "titleLikeQuery": target,
                    },
                    "tableSort": {"volumeFilter": ""},
                },
                headers=self._headers(),
            )
        except Exception as exc:
            raise ProductSourceError(f"{self.name}: 列表接口请求失败：{exc}") from exc
        if resp.status_code != 200:
            raise ProductSourceError(f"{self.name}: 列表接口 HTTP {resp.status_code}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ProductSourceError(f"{self.name}: 列表接口返回非 JSON：{exc}") from exc
        if payload.get("result") != 1:
            raise ProductSourceError(
                f"{self.name}: 列表接口 result={payload.get('result')}（{payload.get('error_msg', '')}）"
            )
        rows = ((payload.get("data") or {}).get("dataSource")) or []
        for row in rows:
            if not isinstance(row, dict):
                continue
            row_title = str(
                ((row.get("itemDesc") or {}).get("title") or {}).get("text", "") or ""
            ).strip()
            if row_title != target:  # ⚠️ 只认精确匹配
                continue
            item_id = str(row.get("itemId", "") or "")
            if not item_id:
                continue
            detail = self.query_by_item_id(item_id)
            if detail is not None:
                return {**detail, "title": row_title}
        return None


def _collect_sku_nos(payload: Any) -> list[str]:
    """从详情响应里收集所有 ``skuNo``（去重保序）—— 不绑死深层路径。"""
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            sku_no = node.get("skuNo")
            if isinstance(sku_no, str) and sku_no.strip() and sku_no not in found:
                found.append(sku_no.strip())
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return found


def build_product_info(
    *,
    product_id: str,
    title: str,
    sku_nos: Sequence[str],
    source: str,
    matched_by: str,
    layout: SkuLayout | None = None,
) -> ProductInfo:
    """``skuNo`` 列表 → :class:`ProductInfo`（款号取众数/首个解析成功的；解析失败留痕）。"""
    parsed: list[SkuParts] = []
    unparsed: list[str] = []
    for sku_no in sku_nos:
        parts = parse_sku_no(sku_no, layout)
        if parts is None:
            unparsed.append(sku_no)
        else:
            parsed.append(parts)
    if not parsed:
        return ProductInfo(
            product_id=product_id,
            title=title,
            style_code="",
            sku_codes=tuple(sku_nos),
            unparsed_skus=tuple(unparsed),
            source=source,
            matched_by=matched_by,
        )
    # 款号：出现次数最多的（并列取最先出现的）；单款正常时只有 1 个
    counts: dict[str, int] = {}
    for parts in parsed:
        counts[parts.style_code] = counts.get(parts.style_code, 0) + 1
    style_code = max(
        counts, key=lambda code: (counts[code], -[p.style_code for p in parsed].index(code))
    )
    colors = tuple(dict.fromkeys(p.color for p in parsed))
    sizes = tuple(dict.fromkeys(p.size for p in parsed))
    return ProductInfo(
        product_id=product_id,
        title=title,
        style_code=style_code,
        sku_codes=tuple(sku_nos),
        colors=colors,
        sizes=sizes,
        unparsed_skus=tuple(unparsed),
        source=source,
        matched_by=matched_by,
    )


def load_kuaishou_sources(
    config_path: Path | None = None,
    *,
    cookies: Mapping[str, str] | None = None,
    client: httpx.Client | None = None,
) -> list[KuaishouProductSource]:
    """按 ``config.toml`` 的账号段造数据源列表（``platform == "kuaishou"`` 的段）。

    顺序 = 配置文件里出现的顺序（**谁先命中用谁**）。未配任何快手账号段 ⇒ 空列表
    （``resolve_product`` 会得到 ``Unknown``，tried_sources=[]）。
    """
    path = config_path if config_path is not None else Path("config.toml")
    accounts: dict[str, Any] = {}
    if path.exists():
        try:
            import tomllib

            payload = tomllib.loads(path.read_text(encoding="utf-8"))
            raw_accounts = payload.get("accounts")
            if isinstance(raw_accounts, dict):
                accounts = raw_accounts
        except Exception:
            accounts = {}
    sources: list[KuaishouProductSource] = []
    for name, raw in accounts.items():
        if not isinstance(raw, dict):
            continue
        if str(raw.get("platform", "")) != "kuaishou":
            continue
        port = int(raw.get("cdp_port", 9222))
        sources.append(KuaishouProductSource(name, cookies=cookies, port=port, client=client))
    return sources


# ══════════════════════════════════════════════════════════════════════════
# 缓存（含「已知查不到」）
# ══════════════════════════════════════════════════════════════════════════


def _cache_path(root: Path) -> Path:
    return root / "cache" / "product_resolve_cache.json"


def load_resolve_cache(root: Path) -> dict[str, Any]:
    """读缓存；缺失/损坏 ⇒ 空缓存（不阻断）。"""
    path = _cache_path(root)
    if not path.exists():
        return {"version": 1, "entries": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "entries": {}}
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), dict):
        return {"version": 1, "entries": {}}
    return payload


def save_resolve_cache(root: Path, cache: dict[str, Any]) -> Path:
    path = _cache_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _source_fingerprint(sources: Sequence[ProductSource]) -> str:
    """数据源名单指纹：``":".join(sorted(name))``（空名单 → 空串）。

    缓存 key 带指纹 ⇒ **数据源名单一变（如加入店 B 账号段）旧缓存自然 miss**，
    不会用「只有店 A 时查不到」的负缓存挡住「店 A + 店 B」的命中（ADR-061 决策 5）。
    """
    return ":".join(sorted(str(source.name) for source in sources))


def _cache_key(
    product_id: str,
    title: str,
    sources: Sequence[ProductSource] = (),
) -> str:
    """反查缓存 key：``id:{pid}@{fp}`` / ``title:{title}@{fp}``（正/负缓存统一带指纹）。"""
    pid = (product_id or "").strip()
    fp = _source_fingerprint(sources)
    base = f"id:{pid}" if pid else f"title:{title.strip()}"
    return f"{base}@{fp}"


def _info_from_dict(payload: Mapping[str, Any]) -> ProductInfo:
    return ProductInfo(
        product_id=str(payload.get("product_id", "")),
        title=str(payload.get("title", "")),
        style_code=str(payload.get("style_code", "")),
        sku_codes=tuple(str(x) for x in payload.get("sku_codes", []) or []),
        colors=tuple(str(x) for x in payload.get("colors", []) or []),
        sizes=tuple(str(x) for x in payload.get("sizes", []) or []),
        unparsed_skus=tuple(str(x) for x in payload.get("unparsed_skus", []) or []),
        source=str(payload.get("source", "")),
        matched_by=str(payload.get("matched_by", "product_id")),
    )


def _unknown_from_dict(product_id: str, title: str, payload: Mapping[str, Any]) -> Unknown:
    return Unknown(
        product_id=product_id,
        title=title,
        reason=str(payload.get("reason", "")),
        tried_sources=tuple(str(x) for x in payload.get("tried_sources", []) or []),
        tried_keys=tuple(str(x) for x in payload.get("tried_keys", []) or []),
        source_errors=tuple(str(x) for x in payload.get("source_errors", []) or []),
    )


# ══════════════════════════════════════════════════════════════════════════
# 反查主入口
# ══════════════════════════════════════════════════════════════════════════


def resolve_product(
    product_id: str,
    title: str,
    *,
    sources: Sequence[ProductSource],
    cache: dict[str, Any] | None = None,
    layout: SkuLayout | None = None,
) -> ProductInfo | Unknown:
    """多源轮询反查商品（先 product_id 精确 → 再 title 精确 → 否则 Unknown）。

    :param product_id: 商品 ID（快手 itemId；可空）
    :param title: 商品标题（product_id 全落空后的第二键；**只认精确匹配**）
    :param sources: 已配置数据源（顺序 = 优先级）
    :param cache: 传入可变缓存 dict（同一对象会被写入；``None`` = 不缓存）
    :return: :class:`ProductInfo` 或 :class:`Unknown`（**不抛业务异常**）
    """
    pid = (product_id or "").strip()
    ttl = (title or "").strip()
    entries: dict[str, Any] | None = None
    if cache is not None:
        raw_entries = cache.setdefault("entries", {})
        if isinstance(raw_entries, dict):
            entries = raw_entries
    key = _cache_key(pid, ttl, sources)

    if entries is not None and key in entries:
        cached = entries[key]
        if isinstance(cached, dict):
            if cached.get("status") == "found":
                return _info_from_dict(cached.get("info") or {})
            if cached.get("status") == "unknown":
                return _unknown_from_dict(pid, ttl, cached)

    tried_sources: list[str] = []
    source_errors: list[str] = []
    tried_keys: list[str] = []

    def _remember_unknown(reason: str) -> Unknown:
        unknown = Unknown(
            product_id=pid,
            title=ttl,
            reason=reason,
            tried_sources=tuple(tried_sources),
            tried_keys=tuple(tried_keys),
            source_errors=tuple(source_errors),
        )
        # ⚠️ **只有「确定查不到」才进负缓存**（数据源报错/频控 400002 属瞬时错误，
        # 缓存成 unknown 会把本来查得到的商品永久判死 —— 实测踩到过）
        if entries is not None and not source_errors:
            entries[key] = {
                "status": "unknown",
                "product_id": pid,
                "title": ttl,
                "reason": reason,
                "tried_sources": list(tried_sources),
                "tried_keys": list(tried_keys),
                "source_errors": [],
                "resolved_at": _now(),
            }
        return unknown

    # ── ① 按 product_id 精确轮询全部源 ─────────────────────────────
    if pid:
        tried_keys.append("product_id")
        for source in sources:
            tried_sources.append(source.name)
            try:
                hit = source.query_by_item_id(pid)
            except ProductSourceError as exc:
                source_errors.append(str(exc))
                continue
            if hit is not None:
                info = build_product_info(
                    product_id=pid,
                    title=ttl or str(hit.get("title", "") or ""),
                    sku_nos=hit.get("skus") or [],
                    source=source.name,
                    matched_by="product_id",
                    layout=layout,
                )
                if entries is not None:
                    entries[key] = {
                        "status": "found",
                        "info": info.to_dict(),
                        "resolved_at": _now(),
                    }
                return info

    # ── ② 全落空 → 按 title 精确轮询 ───────────────────────────────
    if ttl:
        tried_keys.append("title")
        for source in sources:
            if source.name not in tried_sources:
                tried_sources.append(source.name)
            try:
                hit = source.query_by_title(ttl)
            except ProductSourceError as exc:
                source_errors.append(str(exc))
                continue
            if hit is not None:
                info = build_product_info(
                    product_id=str(hit.get("item_id", "") or pid),
                    title=str(hit.get("title", "") or ttl),
                    sku_nos=hit.get("skus") or [],
                    source=source.name,
                    matched_by="title",
                    layout=layout,
                )
                if entries is not None:
                    entries[key] = {
                        "status": "found",
                        "info": info.to_dict(),
                        "resolved_at": _now(),
                    }
                return info

    if not sources:
        reason = "未配置任何商品数据源（config.toml 无 platform=kuaishou 的账号段）"
    elif not pid and not ttl:
        reason = "product_id 与 title 均为空"
    else:
        reason = f"全部 {len(sources)} 个数据源按 product_id/title 精确匹配均未命中"
    return _remember_unknown(reason)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ══════════════════════════════════════════════════════════════════════════
# 单元级产物读取（package / cover 款号回绑）
# ══════════════════════════════════════════════════════════════════════════

#: 商品反查产物相对 ``work/<unit_id>/`` 的路径（= recut 下）
PRODUCT_RESOLVE_REL = "recut/product/product_resolve.json"


def product_style_code(work_dir: Path) -> str:
    """读单元的商品反查结果 → 款号（未反查到/解析失败 ⇒ ``""``）。

    供 package / cover 在 kuaishou 链路回绑款号（match 退役，款号走商品反查）。
    """
    path = work_dir / PRODUCT_RESOLVE_REL
    if not path.exists():
        return ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("style_code", "") or "")


def suggest_style_code(work_dir: Path) -> str:
    """package / cover 用款号：**有**商品反查产物才回绑（快手链路）。

    - 反查产物存在且款号非空 → 款号；
    - 产物存在但款号为空/未知 → ``""``（款号查不到的回放已在入口 gate 淘汰，
      正常不会进链路；这里不造「待映射」占位）；
    - **产物不存在**（TikTok 链路 / 未跑本步骤）→ ``""``（保持原口径，不改 tt 行为）。
    """
    if not (work_dir / PRODUCT_RESOLVE_REL).exists():
        return ""
    return product_style_code(work_dir)
