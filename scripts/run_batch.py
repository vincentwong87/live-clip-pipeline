#!/usr/bin/env python
"""串流程薄编排 CLI（ADR-018 决策 1）。

**只做 subprocess 顺序调用** —— 不解析业务数据、不重试、不决策。
顺序**硬编码在本文件里**（ADR-018 决策 1：顺序不进 config）。

链路（ADR-018「串流程链路（1.0 定稿）」）::

    run_step.py download
      → run_step.py segment
      → run_step.py cut
      → run_step.py prescreen     ← A-1 本地预筛（兜底闸门，ADR-032）
      → run_step.py asr           ← A-2a 本地 ASR 转写（ADR-033）
      → run_step.py analyze       ← A-2b LLM 理解（ADR-034）
      → run_step.py entrypoint    ← A-3 切入点选择（ADR-026）
      → run_step.py subclip       ← 续切：按 dense_ranges 精切（ADR-035）
      → run_chat_analysis.py
      → merge_chat_analysis.py
      → resegment_by_styles.py
      → run_preselect.py
      → 【人工关口：预选确认】—— 停下提示
      → run_copy.py
      → run_package.py
      → run_step.py cleanup      ← 中间产出清理（出片完成即删，ADR-035 决策 4）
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

    # 多场批量（2.0）：--session 可给多次，按给定顺序逐场跑
    uv run python scripts/run_batch.py --root data --session 20261207 --session 20261208

退出码（STD-002 §2，**全局统一**）：
- 0 = 全流程跑完（或**停在人工关口**——那是有效的停，不是失败）
- 1 = 硬失败（某步非 0 退出 / 上游产物缺失）
- 2 = 参数错误

**⚠️ 人工关口 = 显式断点**：脚本在该处停下并提示，**不代替人决策**
（ADR-015 决策 3：放行权在人）。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.core.memguard import (
    MemoryGuardError,
    MemTier,
    check_asr_memory,
)

#: 人工关口名
GATE_PRESELECT = "预选确认"
GATE_PUBLISH = "上传点发布"

#: 步骤名常量
STEP_DOWNLOAD = "download"
STEP_SEGMENT = "segment"
STEP_CUT = "cut"
STEP_PRESCREEN = "prescreen"
STEP_ASR = "asr"
STEP_ANALYZE = "analyze"
STEP_ENTRYPOINT = "entrypoint"
STEP_SUBCLIP = "subclip"
STEP_CLEANUP = "cleanup"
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
    parser.add_argument(
        "--session",
        required=True,
        action="append",
        help="场次 ID（如 20261207）。**可给多次** = 多场批量（按给定顺序逐场跑，2.0）",
    )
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
    parser.add_argument(
        "--mem-tier",
        choices=list(MemTier.ALL),
        default=None,
        help=(
            "**内存档位**（覆盖自动探测）—— low/mid/high。"
            "影响 download 并发 / asr 分片长度 / ffmpeg 预设"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    sessions: list[str] = [s.strip() for s in args.session if s.strip()]
    if not sessions:
        print("参数错误：--session 不能为空", file=sys.stderr)
        return EXIT_USAGE
    if len(set(sessions)) != len(sessions):
        print(f"参数错误：--session 有重复（{sessions}）", file=sys.stderr)
        return EXIT_USAGE

    # ── 内存预检（2026-12-15 T56）────────────────────────────────────
    # 跑之前就知道「这台机器扛不扛得住 ASR」⇒ 别跑到一半被 OOM 杀。
    try:
        tier, total_gb = check_asr_memory(cli_tier=args.mem_tier)
        print(f"[memguard] tier={tier} 物理内存 {total_gb:.1f}GB")
    except MemoryGuardError as exc:
        print(f"内存预检拒绝：{exc}", file=sys.stderr)
        return EXIT_FAILED
    except ValueError as exc:
        print(f"参数错误：{exc}", file=sys.stderr)
        return EXIT_USAGE
    except RuntimeError as exc:
        print(f"[memguard] 探测物理内存失败（不阻塞）：{exc}", file=sys.stderr)

    # 多场批量（2.0）：逐场跑。**每场跑到人工关口就停** ——
    # 人工关口是「放行权在人」（ADR-015 决策 3），不该被批量自动跨过。
    occupied_path: Path | None = None
    for index, session in enumerate(sessions):
        if len(sessions) > 1:
            print(
                f"\n{'=' * 60}\n【第 {index + 1}/{len(sessions)} 场】session={session}\n{'=' * 60}"
            )
        args.session = session
        code = _run_session(args, session, occupied_path)
        if code != EXIT_OK:
            return code
        # 收集本场已排的发布时间 ⇒ 下一场避开（多场排期不撞车）
        occupied_path = _write_occupied(args, session, occupied_path)
        if len(sessions) > 1 and index + 1 < len(sessions):
            print(f"\n⏸  第 {index + 1} 场停在人工关口 —— 需人工确认后再跑下一场")
            print(f"   下一场：--resume-from copy --session {sessions[index + 1]}")
            return EXIT_OK

    print("\n✅ 全流程跑完")
    return EXIT_OK


def _write_occupied(args: argparse.Namespace, session: str, previous: Path | None) -> Path | None:
    """把本场已排的 ``scheduled_at`` 汇总成「已占用清单」，供下一场避开。

    ⚠️ **「每天最多 1 个」是账号级约束** —— 多场各自从 now 起排会撞同一槽位。
    ⇒ 本场排完后把自己的槽位写进清单，下一场把它当 ``occupied`` 传进去。

    清单落在 ``data/reports/schedule-occupied-<session>.json``（**全局**，
    不在 session 目录内 —— 它跨场共享）。
    """
    root: Path = args.root
    reports = root / "reports"
    if not reports.exists():
        return previous
    # 本场的 upload-prepare 报告（最新一份）
    reports_here = sorted(reports.glob("upload-prepare-*.json"))
    if not reports_here:
        return previous
    latest = reports_here[-1]
    try:
        payload = json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return previous
    if not isinstance(payload, dict) or payload.get("session") != session:
        return previous

    slots: list[str] = []
    for item in payload.get("items", []):
        if isinstance(item, dict):
            when = item.get("scheduled_at")
            if isinstance(when, str) and when:
                slots.append(when)

    # 合并前面几场已占的
    merged: list[str] = []
    if previous is not None and previous.exists():
        try:
            old = json.loads(previous.read_text(encoding="utf-8"))
            if isinstance(old, list):
                merged.extend(str(x) for x in old)
        except (OSError, json.JSONDecodeError):
            pass
    merged.extend(slots)

    out: Path = reports / f"schedule-occupied-{session}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if slots:
        print(f"  📅 本场已排 {len(slots)} 个发布时间，已记入 {out.name}")
    return out


def _run_session(args: argparse.Namespace, session: str, occupied_path: Path | None = None) -> int:
    """跑一场的完整链路。返回退出码。"""
    steps = _build_steps(args, session, occupied_path)
    steps = _apply_mem_tier(steps, args.mem_tier)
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
            _stop_at_gate(gate_after, args, session)
            return EXIT_OK

    return EXIT_OK


def _build_steps(
    args: argparse.Namespace,
    session: str,
    occupied_path: Path | None = None,
) -> list[tuple[str, list[str], str, list[Path]]]:
    """造步骤序列 —— **顺序硬编码在这里**（ADR-018 决策 1）。

    每项 = ``(步骤名, 命令参数, 跑完后的关口, 上游产物)``。
    关口名非空 ⇒ 该步跑完就**停下提示**。
    """
    root = str(args.root)
    config = str(args.config)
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
    # 多场批量：把前面几场已排的槽位传进来，避免撞同一发布时间
    if occupied_path:
        upload_argv += ["--occupied", str(occupied_path)]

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
            STEP_PRESCREEN,
            [
                "scripts/run_step.py",
                "prescreen",
                "--root",
                root,
                "--config",
                config,
                "--session",
                session,
            ],
            "",
            [segments / "plan.json", clips / "_pending"],
        ),
        (
            STEP_ASR,
            [
                "scripts/run_step.py",
                "asr",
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
            STEP_ANALYZE,
            [
                "scripts/run_step.py",
                "analyze",
                "--root",
                root,
                "--config",
                config,
                "--session",
                session,
            ],
            "",
            [segments / "transcript.json", segments / "prescreen.json"],
        ),
        (
            STEP_ENTRYPOINT,
            [
                "scripts/run_step.py",
                "entrypoint",
                "--root",
                root,
                "--config",
                config,
                "--session",
                session,
            ],
            "",
            [
                segments / "analysis_llm.json",
                segments / "transcript.json",
                segments / "prescreen.json",
            ],
        ),
        (
            STEP_SUBCLIP,
            [
                "scripts/run_step.py",
                "subclip",
                "--root",
                root,
                "--config",
                config,
                "--session",
                session,
            ],
            "",
            [
                segments / "analysis_llm.json",
                segments / "transcript.json",
                segments / "plan.json",
            ],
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
            STEP_CLEANUP,
            [
                "scripts/run_step.py",
                "cleanup",
                "--root",
                root,
                "--config",
                config,
                "--session",
                session,
            ],
            "",
            [packaged],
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


def _apply_mem_tier(
    steps: list[tuple[str, list[str], str, list[Path]]], tier: str | None
) -> list[tuple[str, list[str], str, list[Path]]]:
    """把 ``--mem-tier`` 透传给**所有 run_step 子命令**（2026-12-15 T56）。

    ⚠️ 只透传给 ``run_step.py`` —— 其它脚本（``run_preselect`` /
    ``run_copy`` / ``run_package`` / ``run_cover`` / ``run_upload_prepare``）
    不吃这个参数，硬塞会报「unrecognized arguments」。

    ⚠️ **没显式指定 tier 时不传** ⇒ 子步骤自己探测（保持「子步骤可单独跑」的
    语义 —— 单独跑 ``run_step.py asr`` 不该被 batch 的参数绑死）。
    """
    if not tier:
        return steps
    out: list[tuple[str, list[str], str, list[Path]]] = []
    for name, argv_, gate_after, needs in steps:
        # ⚠️ 用 `any(... in x for x in argv_)` —— argv_ 是**列表**，
        # `"run_step.py" in argv_` 是成员判断（精确等于），永远 False
        # （元素实际是 "scripts/run_step.py"）。
        if any("run_step.py" in part for part in argv_):
            argv_ = [*argv_, "--mem-tier", tier]
        out.append((name, argv_, gate_after, needs))
    return out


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


def _stop_at_gate(gate: str, args: argparse.Namespace, session: str) -> None:
    """人工关口 —— **停下提示**，不代替人决策（ADR-015 决策 3）。"""
    print(f"\n⏸  【人工关口：{gate}】")
    if gate == GATE_PRESELECT:
        print(f"   请人工确认预选名单：{args.root}/sessions/{session}/segments/preselect.json")
        print("   确认后重跑：--resume-from copy")
    else:
        print("   请在平台上传并点「发布」（放行权在人）")
        print("   发布后回读作品列表，再按需记账（scripts/record_upload.py）")
    print("   —— 本脚本不代替人决策，停下。")


if __name__ == "__main__":
    raise SystemExit(main())
