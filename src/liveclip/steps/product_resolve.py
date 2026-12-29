"""步骤：快手商品反查（ADR-061 决策 5，3.0 包 B）。

**位置**（快手链路）：算完组之后、出片之前 —— 款号从「商品 ID 反查」得到
（match 视觉匹配在快手链路退役，``match.py`` 保留不动）。

::

    data/raw/<unit_id>/meta.json                    ← item_id / item_title（入口写入）
      │ resolve_product(item_id, title) → 多源轮询（config 里 platform=kuaishou 的账号段）
      ▼
    data/work/<unit_id>/recut/product/product_resolve.json   ← 本步骤产出
        status=found   → style_code / sku_codes / colors / sizes / source / matched_by
        status=unknown → reason / tried_sources / tried_keys（**不是错误**，不阻断链路）

- **结果三态**：销量通道本轮未取证 ⇒ ``sales.state = "unknown"``（**绝不写 0**）、
  销量信号不参与；出片/报告显式标记「销量未知」。
- **款号缺失**（Unknown 或 SKU 解析失败）⇒ 「待映射」占位，不硬猜、不阻断。
- 缓存 ``data/cache/product_resolve_cache.json`` 含「已知查不到」。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from liveclip.core.config import ProductResolveConfig
from liveclip.core.errors import HardFailure
from liveclip.core.meta import read_unit_meta
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.product_resolve import (
    PRODUCT_RESOLVE_REL,
    ProductInfo,
    Unknown,
    load_kuaishou_sources,
    load_resolve_cache,
    resolve_product,
    sales_unknown_block,
    save_resolve_cache,
)

__all__ = ["run"]


def run(ws: Workspace, cfg: ProductResolveConfig, report: ReportWriter) -> StepOutcome:
    """跑商品反查（纯查询 + 缓存），写 ``recut/product/product_resolve.json``。"""
    out_path = ws.work_dir / PRODUCT_RESOLVE_REL

    if not cfg.enabled:
        report.warning("product_resolve", ws.session_id, "商品反查已关闭（enabled=false）—— 跳过")
        return StepOutcome(status="ok", exit_code=0, message="商品反查已关闭")

    meta = read_unit_meta(ws.raw)
    if meta is None:
        raise HardFailure(
            f"缺少单位元数据 {ws.raw / 'meta.json'} —— 请先跑快手入口抓取（run_kuaishou_fetch）"
        )
    item_id = str(meta.item_id or "")
    item_title = str(meta.item_title or "")
    if not item_id:
        raise HardFailure(f"{ws.raw / 'meta.json'} 没有 item_id（快手入口才写这个字段）")

    sources = load_kuaishou_sources(Path(cfg.accounts_config))
    cache = load_resolve_cache(ws.root)
    result: ProductInfo | Unknown = resolve_product(
        item_id, item_title, sources=sources, cache=cache
    )
    save_resolve_cache(ws.root, cache)

    if isinstance(result, ProductInfo):
        payload: dict[str, Any] = {
            "unit_id": ws.session_id,
            **result.to_dict(),
            "style_code": result.style_code,
            "style_code_resolved": result.style_code or "待映射",
            "sales": sales_unknown_block([result.source]),
            "resolved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        report.success(
            "product_resolve",
            ws.session_id,
            f"商品反查命中：款号 {result.style_code or '待映射'}（SKU {len(result.sku_codes)} 个，"
            f"来源 {result.source}，键 {result.matched_by}）｜销量未知（{sales_unknown_block([])['note']}）",
            style_code=result.style_code,
            source=result.source,
            matched_by=result.matched_by,
            sku_count=len(result.sku_codes),
            unparsed_skus=list(result.unparsed_skus),
            sales_state="unknown",
        )
        return StepOutcome(
            status="ok",
            exit_code=0,
            artifacts=(out_path,),
            message=(
                f"商品反查命中：款号 {result.style_code or '待映射'}（{len(result.sku_codes)} SKU，"
                f"来源 {result.source}）"
            ),
        )

    payload = {
        "unit_id": ws.session_id,
        **result.to_dict(),
        "style_code": "",
        "style_code_resolved": "待映射",
        "sales": sales_unknown_block(result.tried_sources),
        "resolved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report.warning(
        "product_resolve",
        ws.session_id,
        f"商品反查未知（**不是错误**，不阻断链路）：{result.reason}"
        f"｜已试源 {list(result.tried_sources)}｜已试键 {list(result.tried_keys)}"
        f"｜款号记「待映射」｜销量未知（{sales_unknown_block([])['note']}）",
        tried_sources=list(result.tried_sources),
        tried_keys=list(result.tried_keys),
        source_errors=list(result.source_errors),
        sales_state="unknown",
    )
    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=(out_path,),
        message=f"商品反查未知（{result.reason}）—— 款号记「待映射」，销量未知，不阻断链路",
    )
