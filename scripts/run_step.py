#!/usr/bin/env python
"""流水线 CLI —— **薄壳**（plan §3.1：只做参数解析 + 退出码，不含业务逻辑）。

**编排由人做**（ADR-006 决策 2）：顺序不进 config、不进代码，
步骤间用 shell ``&&`` 串。理由是审核是人工步骤、可隔数天，
加上下载要复用本机 cookie、上传必须 HITL —— 两头都有人工关口，
"一条命令跑全流程"在语义上不成立。

用法::

    # 单跑一步
    uv run python scripts/run_step.py segment --root data --session 20261207
    uv run python scripts/run_step.py cut --root data --session 20261207

    # 串起来（人是编排器）
    uv run python scripts/run_step.py segment --root data --session 20261207 \\
      && uv run python scripts/run_step.py cut --root data --session 20261207

    # 看有哪些步骤
    uv run python scripts/run_step.py --list

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功（含"幂等命中已跳过"）
- 1 = 有硬失败 / 业务失败
- 2 = 参数错误
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from liveclip.core.config import ConfigError, load_step_config
from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE, HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.steps import STEPS, step_config_class


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="直播切片流水线（单步执行）",
    )
    parser.add_argument(
        "step",
        nargs="?",
        choices=sorted(STEPS),
        help="要执行的步骤名",
    )
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument(
        "--config",
        default="config.toml",
        type=Path,
        help="配置文件路径（默认 config.toml）",
    )
    parser.add_argument("--report", default=None, type=Path, help="运行报告输出路径")
    parser.add_argument(
        "--session",
        required=True,
        help="场次 ID（如 20261207）—— 场次内落点全在 data/sessions/<session>/ 下",
    )
    parser.add_argument("--replay", default=None, help="回放 ID（download 步骤用）")
    parser.add_argument("--url", default=None, help="回放直链（download 步骤用）")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将要做什么，不调 LLM、不落盘（仅支持标注 dry_run 的步骤）",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="列出已注册步骤后退出",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.list:
        print("已注册步骤（ADR-006 唯一注册点）：")
        for name in sorted(STEPS):
            print(f"  {name}")
        print("\n编排由人做 —— 用 shell && 串：")
        print("  uv run python scripts/run_step.py segment --root data --session <id> \\")
        print("    && uv run python scripts/run_step.py cut --root data --session <id>")
        return EXIT_OK

    if not args.step:
        print("参数错误：未指定步骤名（用 --list 查看）", file=sys.stderr)
        return EXIT_USAGE

    ws = Workspace(root=args.root, session_id=args.session)

    try:
        config_cls = step_config_class(args.step)
        cfg = load_step_config(args.config, args.step, config_cls)
    except KeyError as exc:
        print(f"参数错误：{exc}", file=sys.stderr)
        return EXIT_USAGE
    except ConfigError as exc:
        print(f"参数错误：配置读取失败 —— {exc}", file=sys.stderr)
        return EXIT_USAGE

    report = ReportWriter(
        run_id=f"{args.step}-{args.root.name}",
        stage=args.step,
        workspace_id=ws.tenant_id,
    )

    try:
        outcome = _dispatch(args, ws, cfg, report)
    except HardFailure as exc:
        report.hard_failure(args.step, args.step, str(exc))
        _write_report(report, args.report)
        print(f"硬失败：{exc}", file=sys.stderr)
        return EXIT_FAILED

    _write_report(report, args.report)

    print(_summary(args.step, outcome, report))
    return outcome.exit_code


def _dispatch(
    args: argparse.Namespace,
    ws: Workspace,
    cfg: object,
    report: ReportWriter,
) -> StepOutcome:
    """调用对应步骤。download 步骤需要额外的 replay/url 参数。"""
    if args.step == "download":
        from liveclip.core.config import DownloadConfig
        from liveclip.steps import download

        assert isinstance(cfg, DownloadConfig)  # 类型收窄，非运行时校验
        return download.run(ws, cfg, report, replay_id=args.replay, url=args.url)
    fn = STEPS[args.step]
    if args.dry_run:
        # ⚠️ 只有支持 dry_run 的步骤才有「不调 LLM、不落盘」的语义 ——
        # 其余步骤忽略该开关（它们本来就是纯本地步骤）。
        from liveclip.steps import subcopy

        if args.step == "subcopy":
            return subcopy.run(ws, cfg, report, dry_run=True)  # type: ignore[arg-type]
    return fn(ws, cfg, report)


def _write_report(report: ReportWriter, path: Path | None) -> None:
    if path is None:
        return
    report.write(path)


def _summary(step: str, outcome: StepOutcome, report: ReportWriter) -> str:
    built = report.build()
    lines = [
        f"[{step}] {outcome.message}",
        (f"  成功 {built.success_count}  警告 {built.warning_count}  失败 {built.failed_count}"),
    ]
    for entry in built.entries:
        if entry.severity.value in ("warning", "local_failure", "hard_failure"):
            mark = {"warning": "!", "local_failure": "✗", "hard_failure": "✗"}[entry.severity.value]
            lines.append(f"  [{mark}] {entry.target}: {entry.message}")
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
