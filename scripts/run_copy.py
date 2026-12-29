#!/usr/bin/env python
"""环节 2.6 文案生成 CLI（ADR-016）。

CLI 薄壳：只做参数解析 + 退出码，不含业务逻辑（plan §3.1）。

用法::

    # 生成文案（会调 MiniMax 文本，约 0 豆级）
    uv run python scripts/run_copy.py --root data --session 20261207

    # 只看将要生成什么（不调 LLM、不落盘）
    uv run python scripts/run_copy.py --root data --session 20261207 --dry-run

    # 显式指定语言（覆盖判定链）
    uv run python scripts/run_copy.py --root data --session 20261207 --language en

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功（含「部分款失败」—— 局部失败不阻断全局）
- 1 = 硬失败（缺文件 / 解析失败等）
- 2 = 参数错误

**⚠️ 本步骤 0 豆、只调文本模型** —— 不调开拍，不碰浏览器。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from liveclip.copy import CopyError, run_copy
from liveclip.core.config import ConfigError, CopyConfig, load_step_config
from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace, resolve_unit_id


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="环节 2.6 文案生成")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--config", default="config.toml", type=Path, help="配置文件")
    parser.add_argument("--session", required=True, help="场次 ID（如 20261207）")
    parser.add_argument(
        "--language",
        default=None,
        help="显式指定文案语言（覆盖 config 的 language）",
    )
    parser.add_argument(
        "--smartedit-lang",
        default="",
        help="smartedit 的 lang 参数（语言判定链第 1 级）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将要生成什么，不调 LLM、不落盘",
    )
    parser.add_argument(
        "--report",
        default=None,
        type=Path,
        help="运行报告输出路径（默认 data/reports/copy-<session>.json）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )

    try:
        cfg: CopyConfig = load_step_config(args.config, "copy", CopyConfig)
    except ConfigError as exc:
        print(f"参数错误：配置读取失败 —— {exc}", file=sys.stderr)
        return EXIT_USAGE

    if args.language:
        cfg = CopyConfig(
            language=args.language,
            title_max_chars=cfg.title_max_chars,
            hashtag_base=cfg.hashtag_base,
            hashtag_extra_languages=cfg.hashtag_extra_languages,
            model=cfg.model,
            max_retry=cfg.max_retry,
            reasoning_effort=cfg.reasoning_effort,
        )

    report_path = args.report or (ws.reports / f"copy-{ws.session_id}.json")
    report = ReportWriter(run_id=f"copy-{ws.session_id}", stage="copy")

    try:
        outcome = run_copy(
            ws,
            cfg,
            report,
            session_id=ws.session_id,
            smartedit_lang=args.smartedit_lang,
            dry_run=args.dry_run,
            # ⚠️ **账号级 hashtag 固定格**（ADR-017/048）—— 由 load_step_config
            # 从 [accounts.<active>].hashtag_base 灌进 cfg（active=default_account）。
            hashtag_base=cfg.hashtag_base,
        )
    except CopyError as exc:
        print(f"硬失败：{exc}", file=sys.stderr)
        return EXIT_FAILED
    except Exception as exc:  # 编排层兜底 —— 硬失败不猜
        print(f"硬失败：文案生成未完成 —— {exc}", file=sys.stderr)
        return EXIT_FAILED

    if not args.dry_run:
        report.write(report_path)

    print(f"\n{outcome.message}")
    for entry in report.build().entries:
        print(f"  [{entry.severity.value}] {entry.target}  {entry.message}")

    if outcome.artifacts:
        print(f"\n文案已写入 {outcome.artifacts[0]}")
    if not args.dry_run:
        print(f"运行报告已写入 {report_path}")

    return EXIT_OK if outcome.ok else EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
