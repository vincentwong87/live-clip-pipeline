#!/usr/bin/env python
"""串流程薄编排 CLI（ADR-018 决策 1）。

**只做 subprocess 顺序调用** —— 不解析业务数据、不重试、不决策。
顺序**硬编码在本文件里**（ADR-018 决策 1：顺序不进 config）。

链路（ADR-018「串流程链路（1.0 定稿）」）::

    run_step.py download
      → run_step.py segment
      → run_step.py cut
      → run_chat_analysis.py
      → merge_chat_analysis.py
      → resegment_by_styles.py
      → run_preselect.py
      → 【人工关口：预选确认】—— 停下提示
      → run_copy.py
      → run_package.py
      → run_cover.py
      → run_upload_prepare.py
      → 【人工关口：上传点发布】—— 停下提示

用法::

    # 只打印要执行的命令序列，不真跑
    uv run python scripts/run_batch.py --root data --session 20261207 --dry-run

    # 真跑（到人工关口就停）
    uv run python scripts/run_batch.py --root data --session 20261207 --replay 20261207

    # 人工确认后从某一步继续
    uv run python scripts/run_batch.py --root data --session 20261207 --resume-from copy

    # package 真出片（8 豆/条，不可退）；cover 默认即真跑（15 豆/条）
    uv run python scripts/run_batch.py --root data --session 20261207 --submit

退出码（STD-002 §2，**全局统一**）：
- 0 = 全流程跑完（或**停在人工关口**——那是有效的停，不是失败）
- 1 = 硬失败（某步非 0 退出 / 上游产物缺失）
- 2 = 参数错误

**⚠️ 人工关口 = 显式断点**：脚本在该处停下并提示，**不代替人决策**
（ADR-015 决策 3：放行权在人）。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE

#: 人工关口名
GATE_PRESELECT = "预选确认"
GATE_PUBLISH = "上传点发布"

#: 步骤名常量
STEP_DOWNLOAD = "download"
STEP_SEGMENT = "segment"
STEP_CUT = "cut"
STEP_CHAT_ANALYSIS = "chat_analysis"
STEP_MERGE = "merge"
STEP_RESEGMENT = "resegment"
STEP_PRESELECT = "preselect"
STEP_COPY = "copy"
STEP_PACKAGE = "package"
STEP_COVER = "cover"
STEP_UPLOAD_PREPARE = "upload_prepare"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="串流程薄编排（ADR-018 决策 1）")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--config", default="config.toml", type=Path, help="配置文件")
    parser.add_argument("--session", required=True, help="场次 ID（如 20261207）")
    parser.add_argument("--replay", default=None, help="回放 ID（download 步用）")
    parser.add_argument("--url", default=None, help="回放直链（download 步用）")
    parser.add_argument("--account", default=None, help="目标账号（上传准备步用）")
    parser.add_argument(
        "--resume-from",
        default=None,
        help="从哪一步开始跑（跳过之前的步）—— 人工确认后重跑用",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印要执行的命令序列，**不真跑**",
    )
    parser.add_argument(
        "--submit",
        action="store_true",
        help="package 真出片（8 豆/条，不可退）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    steps = _build_steps(args)
    names = [name for name, _, _, _ in steps]
    if args.resume_from:
        if args.resume_from not in names:
            print(
                f"参数错误：--resume-from 未知步骤 {args.resume_from}（可选：{'、'.join(names)}）",
                file=sys.stderr,
            )
            return EXIT_USAGE
        steps = steps[names.index(args.resume_from) :]

    if args.dry_run:
        _print_plan(steps)
        return EXIT_OK

    for name, argv_, gate_after, needs in steps:
        missing = _missing(needs)
        if missing:
            print(
                f"❌ 缺 {missing}，请先跑上一步",
                file=sys.stderr,
            )
            return EXIT_FAILED

        code = _run(name, argv_)
        if code != EXIT_OK:
            print(
                f"\n❌ 步骤 {name} 失败（退出码 {code}）—— 后续步骤不跑",
                file=sys.stderr,
            )
            return EXIT_FAILED

        if gate_after:
            _stop_at_gate(gate_after, args)
            return EXIT_OK

    print("\n✅ 全流程跑完")
    return EXIT_OK


def _build_steps(args: argparse.Namespace) -> list[tuple[str, list[str], str, list[Path]]]:
    """造步骤序列 —— **顺序硬编码在这里**（ADR-018 决策 1）。

    每项 = ``(步骤名, 命令参数, 跑完后的关口, 上游产物)``。
    关口名非空 ⇒ 该步跑完就**停下提示**。
    """
    root = str(args.root)
    config = str(args.config)
    session = args.session
    # 场次内聚（ADR-018 决策 9 方案 B）：全部落在 data/sessions/<session>/ 下
    session_dir = args.root / "sessions" / session
    segments = session_dir / "segments"
    clips = session_dir / "clips"
    packaged = clips / "_packaged"

    download_argv = [
        "scripts/run_step.py",
        "download",
        "--root",
        root,
        "--config",
        config,
        "--session",
        session,
    ]
    if args.replay:
        download_argv += ["--replay", args.replay]
    if args.url:
        download_argv += ["--url", args.url]

    upload_argv = [
        "scripts/run_upload_prepare.py",
        "--root",
        root,
        "--config",
        config,
        "--session",
        session,
    ]
    if args.account:
        upload_argv += ["--account", args.account]

    # package 默认 dry-run（不产 _packaged/ 真成片）⇒ upload_prepare 会卡 needs。
    # --submit 只透传给 package；cover 默认即真跑扣豆，不另加参数。
    package_argv = [
        "scripts/run_package.py",
        "--root",
        root,
        "--config",
        config,
        "--session",
        session,
    ]
    if args.submit:
        package_argv.append("--submit")

    return [
        (STEP_DOWNLOAD, download_argv, "", []),
        (
            STEP_SEGMENT,
            [
                "scripts/run_step.py",
                "segment",
                "--root",
                root,
                "--config",
                config,
                "--session",
                session,
            ],
            "",
            [session_dir / "raw"],
        ),
        (
            STEP_CUT,
            [
                "scripts/run_step.py",
                "cut",
                "--root",
                root,
                "--config",
                config,
                "--session",
                session,
            ],
            "",
            [segments / "plan.json"],
        ),
        (
            STEP_CHAT_ANALYSIS,
            [
                "scripts/run_chat_analysis.py",
                "--root",
                root,
                "--session",
                session,
            ],
            "",
            [clips / "_pending"],
        ),
        (
            STEP_MERGE,
            [
                "scripts/merge_chat_analysis.py",
                "--root",
                root,
                "--session",
                session,
            ],
            "",
            [segments / "analysis_seg01.json"],
        ),
        (
            STEP_RESEGMENT,
            [
                "scripts/resegment_by_styles.py",
                "--root",
                root,
                "--session",
                session,
            ],
            "",
            [segments / "analysis.json"],
        ),
        (
            STEP_PRESELECT,
            [
                "scripts/run_preselect.py",
                "--root",
                root,
                "--config",
                config,
                "--session",
                session,
            ],
            GATE_PRESELECT,
            [segments / "dense.json"],
        ),
        (
            STEP_COPY,
            ["scripts/run_copy.py", "--root", root, "--config", config, "--session", session],
            "",
            [segments / "preselect.json"],
        ),
        (
            STEP_PACKAGE,
            package_argv,
            "",
            [segments / "copy.json"],
        ),
        (
            STEP_COVER,
            ["scripts/run_cover.py", "--root", root, "--session", session],
            "",
            [segments / "copy.json"],
        ),
        (
            STEP_UPLOAD_PREPARE,
            upload_argv,
            GATE_PUBLISH,
            [packaged],
        ),
    ]


def _missing(needs: list[Path]) -> str:
    """检查上游产物 —— 缺了就报「缺 XXX，请先跑上一步」。"""
    for path in needs:
        if not path.exists():
            return str(path)
    return ""


def _print_plan(steps: list[tuple[str, list[str], str, list[Path]]]) -> None:
    """dry-run：只打印命令序列 + 关口位置。"""
    print("串流程命令序列（dry-run，不执行）：\n")
    for _name, argv_, gate_after, needs in steps:
        print(f"  $ python {' '.join(argv_)}")
        if needs:
            print(f"      上游产物：{'、'.join(str(p) for p in needs)}")
        if gate_after:
            print(f"  ⏸  【人工关口：{gate_after}】—— 停下，等人确认")
    gates = [s[2] for s in steps if s[2]]
    print(f"\n共 {len(steps)} 步 + {len(gates)} 个人工关口")


def _run(name: str, argv_: list[str]) -> int:
    """跑一条命令，打印退出码。"""
    cmd = [sys.executable, *argv_]
    print(f"\n▶ {name}")
    print(f"  $ python {' '.join(argv_)}")
    proc = subprocess.run(cmd, check=False)
    print(f"  退出码：{proc.returncode}")
    return proc.returncode


def _stop_at_gate(gate: str, args: argparse.Namespace) -> None:
    """人工关口 —— **停下提示**，不代替人决策（ADR-015 决策 3）。"""
    print(f"\n⏸  【人工关口：{gate}】")
    if gate == GATE_PRESELECT:
        print(f"   请人工确认预选名单：{args.root}/sessions/{args.session}/segments/preselect.json")
        print("   确认后重跑：--resume-from copy")
    else:
        print("   请在平台上传并点「发布」（放行权在人）")
        print("   发布后回读作品列表，再按需记账（scripts/record_upload.py）")
    print("   —— 本脚本不代替人决策，停下。")


if __name__ == "__main__":
    raise SystemExit(main())
