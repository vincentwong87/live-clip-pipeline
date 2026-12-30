#!/usr/bin/env python
"""快手讲解回放素材入口 CLI（3.0 包 A，ADR-058/060/061）。

薄壳：参数解析 + 调用 ``liveclip.kuaishou`` + 退出码。**只读**（不发布、不点页面）。

用法::

    # 抓 12-28 06:00–12:00（录制时间，毫秒时间戳）—— 先看清单不下载
    uv run python scripts/run_kuaishou_fetch.py \\
      --time-start 1798408800000 --time-end 1798430400000 --dry-run

    # 真下载（上限 10 条，够验证包 B 出片）
    uv run python scripts/run_kuaishou_fetch.py \\
      --time-start 1798408800000 --time-end 1798430400000 --max-downloads 10

退出码（STD-002 §2）：
- 0 = 成功
- 1 = 硬失败（未登录 / 频控 / 抓取异常）
- 2 = 参数错误
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from liveclip.kuaishou import (
    DEFAULT_GATE_INTERVAL_SECONDS,
    DEFAULT_PAGE_INTERVAL_SECONDS,
    DEFAULT_PAGE_SIZE,
    KuaishouError,
    ingest_window,
    load_browser_cookies,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="快手讲解回放素材入口（只读抓取 + 下载）")
    parser.add_argument(
        "--time-start",
        type=int,
        required=True,
        help="录制时间窗起点（**毫秒时间戳**，不写死默认值）",
    )
    parser.add_argument(
        "--time-end",
        type=int,
        required=True,
        help="录制时间窗终点（**毫秒时间戳**）",
    )
    parser.add_argument("--root", default=Path("data"), type=Path, help="落盘根目录（默认 data）")
    parser.add_argument(
        "--page-size", type=int, default=DEFAULT_PAGE_SIZE, help="每页条数（默认 100，实测可用）"
    )
    parser.add_argument(
        "--page-interval",
        type=float,
        default=DEFAULT_PAGE_INTERVAL_SECONDS,
        help="翻页间隔秒数（默认 0.5，防频控）",
    )
    parser.add_argument(
        "--gate-interval",
        type=float,
        default=DEFAULT_GATE_INTERVAL_SECONDS,
        help="逐条商品反查的间隔秒数（防频控 400002，默认 3.0）",
    )
    parser.add_argument(
        "--max-downloads",
        type=int,
        default=10,
        help="本次最多下载几条（开发期小批量上限，默认 10；超出留痕不下载）",
    )
    parser.add_argument(
        "--cdp-port", type=int, default=9222, help="已登录 Chrome 的调试端口（默认 9222）"
    )
    parser.add_argument(
        "--config",
        default=Path("config.toml"),
        type=Path,
        help="配置路径（读 platform=kuaishou 的账号段作商品反查数据源，默认 config.toml）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只抓列表 + 写 manifest，不下载（不产生 mp4）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.page_size <= 0:
        print("参数错误：--page-size 必须 > 0", file=sys.stderr)
        return 2
    if args.time_end <= args.time_start:
        print("参数错误：--time-end 必须大于 --time-start（毫秒时间戳）", file=sys.stderr)
        return 2

    try:
        cookies = load_browser_cookies(port=args.cdp_port)
    except KuaishouError as exc:
        print(f"硬失败：{exc}", file=sys.stderr)
        return 1

    def _progress(page: int, got: int, total: int) -> None:
        print(f"  第 {page} 页：拿到 {got} 条（接口 total={total}）", flush=True)

    try:
        summary, payload = ingest_window(
            args.root,
            cookies=cookies,
            time_start_ms=args.time_start,
            time_end_ms=args.time_end,
            page_size=args.page_size,
            page_interval_seconds=args.page_interval,
            max_downloads=args.max_downloads,
            download=not args.dry_run,
            progress=_progress,
            config_path=args.config,
            gate_interval_seconds=args.gate_interval,
        )
    except KuaishouError as exc:
        print(f"硬失败：{exc}", file=sys.stderr)
        return 1

    print("\n═══ 快手讲解回放入口 ═══")
    print(f"时间窗：{payload['time_start_iso']} → {payload['time_end_iso']}")
    print(
        f"抓到 {summary.fetched} 条（total={payload['list_total']}）｜"
        f"gate 通过 {summary.gate_passed} 条｜"
        f"淘汰 {summary.skipped_quality + summary.skipped_missing_item + summary.skipped_product} 条"
        f"（非合格 {summary.skipped_quality}｜缺商品ID {summary.skipped_missing_item}｜"
        f"款号查不到 {summary.skipped_product}）"
        + (f"｜反查报错未判定 {summary.gate_errors} 条" if summary.gate_errors else "")
    )
    if args.dry_run:
        print("dry-run：只写 manifest，未下载")
    else:
        print(
            f"下载成功 {summary.downloaded} ｜已存在跳过 {summary.already_present} ｜"
            f"失败 {summary.failed} ｜超出上限未下载 {summary.capped}"
        )
    print(f"manifest：{summary.manifest_path}")

    # 列出本次条目（精简）
    for entry in payload["entries"]:
        print(
            f"  - {entry.get('videoId')} ｜item {entry.get('itemId')} ｜"
            f"{entry.get('duration', '')!s:>8} ｜{entry.get('itemTitle', '')[:28]} ｜"
            f"{entry.get('status')}"
            + (
                f"（{entry.get('skipped_reason') or entry.get('error')}）"
                if entry.get("skipped_reason") or entry.get("error")
                else ""
            )
        )
    return 0 if summary.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
