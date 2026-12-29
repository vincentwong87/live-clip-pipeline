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
from liveclip.core.workspace import resolve_unit_id

#: 人工关口名
GATE_PRESELECT = "预选确认"
GATE_PUBLISH = "上传点发布"
GATE_MATCH_LABEL = "款号标注"

#: 后半段线路（ADR-044 决策 1 / 决策 6）
#:
#: - ``recut``（**默认**）—— 2.0 主链路：recut_candidates → subcopy → scoring
#:   → match → trim15+concat → package --recut-session → cover → upload_prepare
#: - ``preselect`` —— 1.0 兜底线（**保留不删**，ADR-044 决策 6）：
#:   chat_analysis → merge → resegment → preselect【关口1】→ copy → package → cleanup
LINE_RECUT = "recut"
LINE_PRESELECT = "preselect"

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
# ── 2.0 recut 线（ADR-044 决策 1）──────────────────────────────
STEP_RECUT_CANDIDATES = "recut_candidates"
STEP_SUBCOPY = "subcopy"
STEP_SCORING = "scoring"
STEP_MATCH = "match"
STEP_TRIM15CONCAT = "trim15concat"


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
        "--line",
        choices=(LINE_RECUT, LINE_PRESELECT),
        default=LINE_RECUT,
        help=(
            "**后半段走哪条线**（ADR-044）："
            "`recut` = 2.0 主链路（recut_candidates → subcopy → scoring → match "
            "→ trim15+concat → package → cover）；"
            "`preselect` = 1.0 兜底线（保留不删，ADR-044 决策 6）。"
            "**前半段（download → … → subclip）两条线共用**"
        ),
    )
    parser.add_argument(
        "--apply-labels",
        default=None,
        help=(
            '**match 段2 补标**（JSON 字符串，如 \'{"group42": "101-25B31"}\'）—— '
            "manual 档人工标完款号后，**配 `--resume-from match` 续跑**。"
            "llm 档给了会报错（款号由模型判定）"
        ),
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help=(
            "**透传 package 的幂等跳过**：已出片的条目不再重复提交（8 豆/条）——"
            "重跑/续跑时避免重复烧豆"
        ),
    )
    parser.add_argument(
        "--wait-timeout",
        type=float,
        default=None,
        help="**透传 package 的等待超时**（秒）—— smartedit 排队久时可调大（默认 600）",
    )
    parser.add_argument(
        "--max-items",
        default=5,
        type=int,
        help=(
            "**最多出几条最终剪辑**（成本闸门，默认 5 —— prompt-03-v2-wrapup 任务三）——"
            "只透传给 package（8 豆/条），不截过程步骤；cover 跟成片走、不受它截断。"
            "0 = 不限"
        ),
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
    parser.add_argument(
        "--style",
        choices=["original", "dense"],
        default=None,
        help=(
            "**trim15concat / scoring 风格覆盖**（ADR-048 修订 2026-12-18；plan §6.6）"
            "—— original=Top3×15s 滑窗 / 时长适配看组时长；dense=卖点锚定子句精剪 + "
            "硬切快接 / 时长适配看 dense 精剪预估时长。不传 ⇒ 不透传，交给 run_step 读 "
            "config [steps.trim15concat].style / [steps.scoring].style"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    sessions: list[str] = [
        resolve_unit_id(s, config_path=getattr(args, "config", None))
        for s in (x.strip() for x in args.session)
        if s
    ]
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

    # ⚠️ **resume 校验 match_result.mode 一致**（任务九C）——
    # 续跑步骤消费盘上 match_result.json 时，若其 mode 与当前 config.toml
    # 的 match.mode / cover --mode 不一致 ⇒ 报错交人（不静默用错时间轴的数据）。
    mode_err = _check_resume_match_mode(args, session)
    if mode_err:
        print(mode_err, file=sys.stderr)
        return EXIT_USAGE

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
            if gate_after == GATE_PUBLISH:
                # **条件关口**（任务九B / D-2 AI 质检 role）：
                # 上传点发布只有「有 manual 条目（或报告缺失）」才停；全 auto 不停。
                should_stop, auto_keys, _manual_items = _publish_gate_state(args.root, session)
                if not should_stop:
                    print(
                        f"✅ 【条件关口：{GATE_PUBLISH}】全部 {len(auto_keys)} 条"
                        " AI 质检自动放行 —— 不停，继续"
                    )
                    continue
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
    # 3.0 生命周期分层（ADR-060）：raw 在 data/raw/<unit>，过程在 data/work/<unit>，成片在 data/output/<unit>
    raw_dir = args.root / "raw" / session
    work_dir = args.root / "work" / session
    segments = work_dir / "segments"
    clips = work_dir / "clips"
    packaged = args.root / "output" / session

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

    common: list[tuple[str, list[str], str, list[Path]]] = [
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
            [raw_dir],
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
            [raw_dir],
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
    ]

    if args.line == LINE_PRESELECT:
        return common + _preselect_tail(args, session, upload_argv, segments, packaged)

    return common + _recut_tail(args, session, upload_argv, segments, packaged)


def _match_mode(config_path: str) -> str:
    """读 ``config.toml`` 的 ``[steps.match].mode``（读不到 ⇒ ``llm`` 默认档）。"""
    try:
        from liveclip.core.config import MatchConfig, load_step_config

        cfg = load_step_config(Path(config_path), "match", MatchConfig)
        return cfg.mode
    except Exception:
        return "llm"


#: 会**消费盘上 match_result.json** 的步骤（resume 校验 mode 一致用）
_MATCH_CONSUMING_STEPS = (
    STEP_MATCH,
    STEP_TRIM15CONCAT,
    STEP_PACKAGE,
    STEP_COVER,
    STEP_UPLOAD_PREPARE,
)


def _check_resume_match_mode(args: argparse.Namespace, session: str) -> str:
    """resume 时校验 ``match_result.json`` 的 mode 与当前配置一致（任务九C）。

    - ``--resume-from match`` 且**没给** ``--apply-labels`` ⇒ match 会整段重跑并
      覆盖 match_result ⇒ 无需校验（允许切档重跑）。
    - 其余消费盘上 match_result 的续跑（含 manual 段2 ``--apply-labels``）⇒
      读 ``match_result.json.params.mode``，与当前 ``config.toml [steps.match].mode``
      不一致（或缺失）⇒ 返回报错文案交人。
    - cover 的 ``--mode`` 由 :func:`_match_mode` 透传，恒等于 match.mode ⇒
      二者不一致的根因就是这里校验的这一项。
    """
    resume_from = getattr(args, "resume_from", None)
    if not resume_from or resume_from not in _MATCH_CONSUMING_STEPS:
        return ""
    if resume_from == STEP_MATCH and not getattr(args, "apply_labels", None):
        return ""
    match_result = args.root / "work" / session / "recut" / "match" / "match_result.json"
    if not match_result.exists():
        return ""
    try:
        payload = json.loads(match_result.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return f"resume 校验失败：match_result.json 无法读取 —— {exc}"
    recorded = ""
    if isinstance(payload, dict):
        params = payload.get("params")
        if isinstance(params, dict):
            recorded = str(params.get("mode", "") or "")
    if not recorded:
        return (
            f"resume 校验失败：{match_result} 缺 params.mode —— "
            "无法确认时间轴来源（请 --resume-from match 重跑 match）"
        )
    current = _match_mode(str(args.config))
    if recorded != current:
        return (
            f"resume 校验失败：盘上 match_result.json 的 mode={recorded!r} 与当前 "
            f"config [steps.match].mode={current!r} 不一致（cover --mode 跟随 match.mode）。\n"
            "  ⇒ 不静默用错时间轴的数据：请对齐 mode，或 --resume-from match 重跑 match。"
        )
    return ""


def _latest_upload_report(root: Path, session: str) -> dict[str, object] | None:
    """找最近一份属于该场次的 ``upload-prepare-*.json`` 报告。"""
    reports_dir = root / "reports"
    if not reports_dir.exists():
        return None
    candidates = sorted(
        reports_dir.glob("upload-prepare-*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for path in candidates:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and str(payload.get("session", "")) == session:
            return payload
    return None


def _publish_gate_state(
    root: Path, session: str
) -> tuple[bool, list[str], list[dict[str, object]]]:
    """读上传准备报告 ⇒ ``(是否停关口, 自动放行 keys, 需人看条目)``。

    报告缺失 / 无条目 / 条 missing release 标记 ⇒ 保守停关口（不自动放行）。
    """
    report = _latest_upload_report(root, session)
    if report is None:
        return True, [], []
    items = report.get("items")
    if not isinstance(items, list) or not items:
        return True, [], []
    auto_keys: list[str] = []
    manual_items: list[dict[str, object]] = []
    for item in items:
        if not isinstance(item, dict):
            manual_items.append({"key": "(非法条目)"})
            continue
        if item.get("release") == "auto":
            auto_keys.append(str(item.get("key", "")))
        else:
            manual_items.append(item)
    return bool(manual_items), auto_keys, manual_items


def _recut_tail(
    args: argparse.Namespace,
    session: str,
    upload_argv: list[str],
    segments: Path,
    packaged: Path,
) -> list[tuple[str, list[str], str, list[Path]]]:
    """**2.0 recut 选片线**（ADR-044 决策 1 —— **顺序不可改**）。

    ``recut_candidates`` → ``subcopy`` → ``scoring`` → ``match``
    → ``trim15+concat`` → ``package --recut-session`` → ``cover --vision``（品类自适应）
    → ``upload_prepare``【关口2】

    ⚠️ **match 的两档编排**（ADR-044 决策 4）：

    - **llm 档**：一次跑完（模型判定款号 + 出画面描述），**无额外关口**。
    - **manual 档**：段1 出待标注清单后**停在关口1**（人标款号）⇒ 段2 用
      ``--resume-from match`` + ``--apply-labels '<JSON>'`` 续跑。

    ⇒ 「是否停在 match 关口」由 **档位 + 有没有给 --apply-labels** 共同决定：
    给了 ``--apply-labels`` 说明人已经标完 ⇒ 直接跑段2，不该再停一次。
    """
    root = str(args.root)
    config = str(args.config)
    recut = args.root / "work" / session / "recut"

    package_argv = [
        "scripts/run_package.py",
        "--root",
        root,
        "--config",
        config,
        "--session",
        session,
        "--recut-session",
        session,
    ]
    if args.submit:
        package_argv.append("--submit")
    package_argv += ["--max-items", str(args.max_items)]
    if getattr(args, "skip_existing", False):
        package_argv.append("--skip-existing")
    if getattr(args, "wait_timeout", None):
        package_argv += ["--wait-timeout", str(args.wait_timeout)]

    cover_argv = [
        "scripts/run_cover.py",
        "--root",
        root,
        "--session",
        session,
        "--config",
        config,
        "--recut-session",
        session,
        "--vision",
        # ⚠️ **--mode 必须跟 match 档走**（T46 / 2026-12-15 实测）：
        # 不传 ⇒ cover 默认 manual ⇒ 拿 match（llm 档）按**粗剪素材**帧号
        # 换算的 cover_sec 去**精剪成片**抽帧 ⇒ 越界/张冠李戴。
        "--mode",
        _match_mode(str(args.config)),
    ]
    # ⚠️ cover 不再吃 --max-items（跟成片走 —— 任务三）
    # ⚠️ **不再传 --category**（任务八 / ADR-041 决策 2）—— 品类 = M4 视觉自判
    #    （三档全列 + 画面语义 hint），整场单一品类会把下装按上装字段识别。

    match_argv = [
        "scripts/run_step.py",
        "match",
        "--root",
        root,
        "--config",
        config,
        "--session",
        session,
    ]
    if args.apply_labels:
        match_argv += ["--apply-labels", args.apply_labels]

    match_gate = ""
    if _match_mode(args.config) == "manual" and not args.apply_labels:
        match_gate = GATE_MATCH_LABEL

    trim15_argv = [
        "scripts/run_step.py",
        "trim15concat",
        "--root",
        root,
        "--config",
        config,
        "--session",
        session,
    ]
    # --style 只在显式传了才透传（不带参 ⇒ 交给 run_step 读 config）
    if getattr(args, "style", None):
        trim15_argv += ["--style", args.style]

    # scoring 也吃 --style（plan §6.6 A 方案：dense 时 duration_fit 看精剪预估时长）
    scoring_argv = [
        "scripts/run_step.py",
        "scoring",
        "--root",
        root,
        "--config",
        config,
        "--session",
        session,
    ]
    if getattr(args, "style", None):
        scoring_argv += ["--style", args.style]

    return [
        (
            STEP_RECUT_CANDIDATES,
            [
                "scripts/run_recut_candidates.py",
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
                segments / "plan.json",
                segments / "transcript.json",
            ],
        ),
        (
            STEP_SUBCOPY,
            [
                "scripts/run_step.py",
                "subcopy",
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
            STEP_SCORING,
            scoring_argv,
            "",
            [recut / "quality_checklist.json"],
        ),
        (
            STEP_MATCH,
            match_argv,
            match_gate,
            [recut / "scoring" / "quality_score.json"],
        ),
        (
            STEP_TRIM15CONCAT,
            trim15_argv,
            "",
            [
                segments / "analysis_llm.json",
                segments / "transcript.json",
                segments / "plan.json",
            ],
        ),
        (
            STEP_PACKAGE,
            package_argv,
            "",
            [
                segments / "copy.json",
                recut / "match" / "match_result.json",
            ],
        ),
        (
            STEP_COVER,
            cover_argv,
            "",
            [
                segments / "copy.json",
                recut / "match" / "match_result.json",
            ],
        ),
        (
            STEP_UPLOAD_PREPARE,
            upload_argv,
            GATE_PUBLISH,
            [packaged],
        ),
    ]


def _preselect_tail(
    args: argparse.Namespace,
    session: str,
    upload_argv: list[str],
    segments: Path,
    packaged: Path,
) -> list[tuple[str, list[str], str, list[Path]]]:
    """**1.0 preselect 线**（ADR-044 决策 6 —— 保留不删，作为兜底）。

    顺序：chat_analysis → merge → resegment → preselect【关口1】→ copy
    → package（1.0 款级口径）→ cleanup → cover → upload_prepare【关口2】
    """
    root = str(args.root)
    config = str(args.config)
    clips = args.root / "work" / session / "clips"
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
    package_argv += ["--max-items", str(args.max_items)]
    if getattr(args, "skip_existing", False):
        package_argv.append("--skip-existing")
    if getattr(args, "wait_timeout", None):
        package_argv += ["--wait-timeout", str(args.wait_timeout)]

    cover_argv = ["scripts/run_cover.py", "--root", root, "--session", session]
    cover_argv += ["--mode", _match_mode(str(args.config))]

    return [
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
            cover_argv,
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
    elif gate == GATE_MATCH_LABEL:
        print(f"   请人工标注款号：{args.root}/recut/{session}/match/manual_pending.json")
        print('   标完重跑：--resume-from match --apply-labels \'{"group01": "款号", ...}\'')
        print("   （款号由对话层问你得到，**用户不碰文件**）")
    elif gate == GATE_PUBLISH:
        _stop, auto_keys, manual_items = _publish_gate_state(args.root, session)
        if auto_keys:
            print(f"   已自动放行 {len(auto_keys)} 条：{'、'.join(auto_keys)}")
        if manual_items:
            print(f"   ⚠️ 需人看 {len(manual_items)} 条（AI 质检未全过，停关口交人）：")
            for item in manual_items:
                raw_reasons = item.get("release_reasons")
                reasons = raw_reasons if isinstance(raw_reasons, list) else []
                reason_text = "；".join(str(r) for r in reasons) if reasons else "未自动放行"
                print(f"     ⏹ {item.get('key', '')} —— {reason_text}")
        print("   人工核对后按需在平台上传并点「发布」（放行权在人）")
        print("   发布后回读作品列表，再按需记账（scripts/record_upload.py）")
    else:
        print("   请在平台上传并点「发布」（放行权在人）")
        print("   发布后回读作品列表，再按需记账（scripts/record_upload.py）")
    print("   —— 本脚本不代替人决策，停下。")


if __name__ == "__main__":
    raise SystemExit(main())
