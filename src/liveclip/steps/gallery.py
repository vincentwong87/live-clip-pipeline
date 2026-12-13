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

        # **一款多图**（ADR-038 决策 4）：飞书一行可能挂多张附件 = 多个颜色。
        # 全部下载 ⇒ 同款多色进图库 ⇒ 匹配时并排成一个候选单元。
        safe_sku = product.sku.replace("/", "_").replace("\\", "_")
        for order, token in enumerate(product.image_tokens, start=1):
            dest = cache_dir / (f"{safe_sku}.jpg" if order == 1 else f"{safe_sku}_{order}.jpg")
            if dest.exists() and dest.stat().st_size > 0:
                cached += 1
                continue
            try:
                download_image(token, dest, table_id=cfg.table_id)
            except FeishuError as exc:
                report.warning("gallery", product.sku, f"图片下载失败（跳过该图）: {exc}")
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


def _variant_files(cache_dir: Path, sku: str) -> tuple[Path, ...]:
    """该款的**全部**本地图片（多色变体）。

    **命名约定**（ADR-038 决策 4）：

    - ``<sku>.jpg`` —— 主图
    - ``<sku>_<后缀>.jpg`` —— 同一款的其它颜色（``_black`` / ``_2`` / ``_red``…）

    ⚠️ **分隔符是 ``_`` 不是空** —— 否则款号 ``101-25B3`` 会把
    ``101-25B31.jpg`` 误认成自己的变体。款号集合本身来自飞书（权威），
    这里只按「款号 + 下划线」匹配，冲突面很小。

    :param cache_dir: 款图缓存目录
    :param sku: 款号
    """
    safe_sku = sku.replace("/", "_").replace("\\", "_")
    main = cache_dir / f"{safe_sku}.jpg"
    out: list[Path] = []
    if main.exists() and main.stat().st_size > 0:
        out.append(main)
    for extra in sorted(cache_dir.glob(f"{safe_sku}_*.jpg")):
        if extra.stat().st_size > 0 and extra not in out:
            out.append(extra)
    return tuple(out)


def _with_paths(products: Sequence[Product], cache_dir: Path) -> list[Product]:
    """给产品补上已缓存的图片路径（供索引落盘）。

    **一款多图**（ADR-038 决策 4）：多色款的全部变体图都进索引 ⇒
    匹配环节能把它们**并排成一个候选单元**（一个编号 = 一个款号）。
    """
    from dataclasses import replace

    out: list[Product] = []
    for product in products:
        out.append(replace(product, image_paths=_variant_files(cache_dir, product.sku)))
    return out
