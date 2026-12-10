"""步骤：款图库同步（plan §6.4 / ADR-007 决策 4）。

**本地优先缓存**：先查 ``cache/feishu_img/``，仅缺失的款才调飞书拉取。
飞书读取**只读**，不写回、不上传。

**图库同步是独立步骤，失败不影响匹配用已有缓存跑**（ADR-007 决策 4）。

**无图款只提示、不阻断**（spec §6「无图款」）：匹配时跳过，
运行报告列出"这 N 款无主图，未参与匹配"。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from liveclip.core.config import GalleryConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.feishu import Product

__all__ = ["run"]


def run(ws: Workspace, cfg: GalleryConfig, report: ReportWriter) -> StepOutcome:
    """同步款图到本地缓存。

    :param ws: 落盘根
    :param cfg: 本步骤配置
    :param report: 报告写入器
    """
    from liveclip.feishu import (
        FeishuError,
        download_image,
        fetch_products,
        save_gallery_index,
    )

    try:
        products = fetch_products(cfg.base_id, cfg.table_id)
    except FeishuError as exc:
        raise HardFailure(f"飞书选品表读取失败: {exc}") from exc

    report.success("gallery", "feishu", f"只读拉取 {len(products)} 款")

    cache_dir = ws.feishu_img
    cache_dir.mkdir(parents=True, exist_ok=True)

    downloaded = 0
    cached = 0
    no_image: list[str] = []

    for product in products:
        if not product.has_image:
            no_image.append(product.sku)
            continue

        # 本地优先：已有同名文件就跳过（ADR-007 决策 4）
        existing = _existing(cache_dir, product.sku)
        if existing:
            cached += 1
            continue

        token = product.image_tokens[0]
        safe_sku = product.sku.replace("/", "_").replace("\\", "_")
        dest = cache_dir / f"{safe_sku}.jpg"
        try:
            download_image(token, dest, table_id=cfg.table_id)
        except FeishuError as exc:
            report.warning("gallery", product.sku, f"主图下载失败（跳过该款）: {exc}")
            continue
        downloaded += 1

    if no_image:
        report.warning(
            "gallery",
            "无主图款",
            f"共 {len(no_image)} 款无主图，未参与匹配（只提示、不阻断）",
            count=len(no_image),
            skus=no_image[:20],
        )

    index_path = save_gallery_index(_with_paths(products, cache_dir), ws.cache)

    return StepOutcome(
        status="warn" if no_image else "ok",
        exit_code=0,
        artifacts=(index_path,),
        message=(
            f"款图缓存：共 {len(products)} 款，"
            f"新下载 {downloaded}，命中缓存 {cached}，无主图 {len(no_image)}"
        ),
    )


def _existing(cache_dir: Path, sku: str) -> Path | None:
    """找该款已缓存的图片。"""
    safe_sku = sku.replace("/", "_").replace("\\", "_")
    candidate = cache_dir / f"{safe_sku}.jpg"
    if candidate.exists() and candidate.stat().st_size > 0:
        return candidate
    return None


def _with_paths(products: Sequence[Product], cache_dir: Path) -> list[Product]:
    """给产品补上已缓存的图片路径（供索引落盘）。"""
    from dataclasses import replace

    out: list[Product] = []
    for product in products:
        safe_sku = product.sku.replace("/", "_").replace("\\", "_")
        candidate = cache_dir / f"{safe_sku}.jpg"
        paths = (candidate,) if candidate.exists() else ()
        out.append(replace(product, image_paths=paths))
    return out
