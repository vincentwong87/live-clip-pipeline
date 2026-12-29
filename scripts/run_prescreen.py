#!/usr/bin/env python
"""A-1 本地预筛 CLI（ADR-024）—— 分级判定 + 软删除 + 淘汰清单。

**纯本地信号，零模型调用、零云端调用、零付费。**

跑在**粗切段之后、A-2（ASR + LLM）之前** —— A-1 前置就能省掉对明显废段的
ASR / LLM 调用（ADR-024 背景、ADR-019 决策 2）。

用法::

    # 预筛（默认会软删除硬淘汰段并写淘汰清单）
    uv run python scripts/run_prescreen.py --root data --session 20261207

    # 只看判定结果，不落盘（dry-run）
    uv run python scripts/run_prescreen.py --root data --session 20261207 --dry-run

    # 覆盖某个阈值（不改 config.toml）
    uv run python scripts/run_prescreen.py --root data --session 20261207 \\
      --reject-static-ratio 0.95

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功（含「全部被淘汰」—— 这是有效结论，不是失败）
- 1 = 硬失败（文件缺失 / 解析失败等）
- 2 = 参数错误

⚠️ **本步骤 0 豆、零外部调用** —— 只读本地文件 + 本地 ffmpeg。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from liveclip.core.config import ConfigError, PrescreenConfig, load_step_config
from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.core.workspace import Workspace, resolve_unit_id


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="A-1 本地预筛（分级判定 + 软删除）")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--config", default="config.toml", type=Path, help="配置文件")
    parser.add_argument("--session", required=True, help="场次 ID（如 20261207）")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印判定结果，**不软删除、不写清单**",
    )
    parser.add_argument(
        "--reject-static-ratio",
        default=None,
        type=float,
        help="覆盖硬淘汰的静止占比阈值",
    )
    parser.add_argument(
        "--reject-low-info-ratio",
        default=None,
        type=float,
        help="覆盖硬淘汰的低信息占比阈值",
    )
    parser.add_argument(
        "--reject-min-seconds",
        default=None,
        type=float,
        help="覆盖硬淘汰的段时长下界（秒）",
    )
    parser.add_argument(
        "--flag-static-ratio",
        default=None,
        type=float,
        help="覆盖软标记的静止占比阈值",
    )
    parser.add_argument(
        "--flag-low-info-ratio",
        default=None,
        type=float,
        help="覆盖软标记的低信息占比阈值",
    )
    parser.add_argument(
        "--flag-min-seconds",
        default=None,
        type=float,
        help="覆盖软标记的段时长下界（秒）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )

    try:
        cfg: PrescreenConfig = load_step_config(args.config, "prescreen", PrescreenConfig)
    except ConfigError as exc:
        print(f"参数错误：配置读取失败 —— {exc}", file=sys.stderr)
        return EXIT_USAGE

    # ── 命令行覆盖阈值（不改 config.toml）─────────────────────────────
    overrides = {
        "reject_static_ratio": args.reject_static_ratio,
        "reject_low_info_ratio": args.reject_low_info_ratio,
        "reject_min_seconds": args.reject_min_seconds,
        "flag_static_ratio": args.flag_static_ratio,
        "flag_low_info_ratio": args.flag_low_info_ratio,
        "flag_min_seconds": args.flag_min_seconds,
    }
    for name, value in overrides.items():
        if value is None:
            continue
        if not 0.0 <= value <= 1.0 and name.endswith("_ratio"):
            print(f"参数错误：--{name.replace('_', '-')} 必须在 0..1 之间", file=sys.stderr)
            return EXIT_USAGE
        if value < 0 and name.endswith("_seconds"):
            print(f"参数错误：--{name.replace('_', '-')} 不能为负", file=sys.stderr)
            return EXIT_USAGE
        cfg = _replace(cfg, **{name: value})

    if not cfg.enabled:
        print("A-1 已关闭（prescreen.enabled=false），跳过")
        return EXIT_OK

    if args.dry_run:
        return _dry_run(ws, cfg)

    from liveclip.core.report import ReportWriter
    from liveclip.steps import prescreen as prescreen_step

    report = ReportWriter(
        run_id=f"prescreen-{args.root.name}",
        stage="prescreen",
        workspace_id=ws.tenant_id,
    )
    try:
        outcome = prescreen_step.run(ws, cfg, report)
    except Exception as exc:  # CLI 层兜住，映射成退出码 1
        print(f"硬失败：{exc}", file=sys.stderr)
        return EXIT_FAILED

    print(f"[prescreen] {outcome.message}")

    out_path = ws.segments / "prescreen.json"
    if out_path.exists():
        _print_summary(out_path)

    return outcome.exit_code


def _replace(cfg: PrescreenConfig, **overrides: float) -> PrescreenConfig:
    """替换配置字段（frozen dataclass ⇒ 重建）。

    ⚠️ 用 ``dataclasses.replace`` 不用 ``object.__setattr__`` —— 后者绕过 frozen
    契约，配置对象的不可变性就名存实亡了。
    """
    import dataclasses
    from typing import Any, cast

    return dataclasses.replace(cfg, **cast("Any", overrides))


def _dry_run(ws: Workspace, cfg: PrescreenConfig) -> int:
    """只看判定结果 —— **不动任何文件**。

    做法：把 ``clips`` 目录临时指向一个不存在的路径，让软删除找不到切片
    （只会记警告，不动文件）。⚠️ 这仍会跑 ffmpeg 采样（耗时），但**零副作用**。
    """
    import dataclasses

    from liveclip.core.report import ReportWriter
    from liveclip.steps import prescreen as prescreen_step

    # 冻结软删除：用不存在的 clips 根 ⇒ _find_clip_dir 返回 None ⇒ 只记清单
    no_clips = dataclasses.replace(ws, root=ws.root / "_dryrun_no_clips")
    report = ReportWriter(
        run_id="prescreen-dry-run",
        stage="prescreen",
        workspace_id=ws.tenant_id,
    )
    try:
        prescreen_step.run(no_clips, cfg, report)
    except Exception as exc:
        print(f"硬失败：{exc}", file=sys.stderr)
        return EXIT_FAILED

    # dry-run 的清单落在 no_clips 下 —— 读它并打印，然后删掉
    out_path = no_clips.segments / "prescreen.json"
    if out_path.exists():
        _print_summary(out_path)
        out_path.unlink()
    return EXIT_OK


def _print_summary(path: Path) -> None:
    """打印淘汰清单摘要 —— **每条带信号值 + 原因编号**（N-13：不许静默丢弃）。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"（清单读取失败：{exc}）", file=sys.stderr)
        return

    summary = payload.get("summary", {})
    print(
        f"\n预筛结果：共 {summary.get('total', 0)} 段 —— "
        f"保留 {summary.get('kept', 0)}、软标记 {summary.get('flagged', 0)}、"
        f"硬淘汰 {summary.get('rejected', 0)}"
        f"（淘汰率 {summary.get('reject_rate', 0):.1%}）"
    )

    counts = summary.get("reason_counts", {})
    if counts:
        print("原因统计：" + "、".join(f"{k}×{v}" for k, v in sorted(counts.items())))

    for item in payload.get("segments", []):
        if item.get("decision") == "kept":
            continue
        signals = item.get("signals", {})
        mark = "✗ 硬淘汰" if item.get("decision") == "rejected" else "! 软标记"
        print(
            f"  {mark} 段{item.get('index'):02d} "
            f"[{item.get('start', 0):.0f}-{item.get('end', 0):.0f}s] "
            f"{item.get('reason_text', '')}"
            f"（静止 {signals.get('static_ratio', 0):.0%}、"
            f"低信息 {signals.get('low_info_ratio', 0):.0%}、"
            f"时长 {signals.get('duration', 0):.0f}s）"
        )


if __name__ == "__main__":
    raise SystemExit(main())
