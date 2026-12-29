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
from dataclasses import replace
from pathlib import Path
from typing import Any

from liveclip.core.config import (
    ConfigError,
    MatchConfig,
    SubCopyConfig,
    load_step_config,
)
from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE, HardFailure
from liveclip.core.memguard import (
    MemoryGuardError,
    MemTier,
    check_asr_memory,
    tier_settings,
)
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace, resolve_unit_id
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
        help="场次 ID（如 20261207）—— 场次内落点全在 data/work/<unit_id>/ 下",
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
    parser.add_argument(
        "--only-styles",
        default=None,
        help=(
            "只跑选中的组（逗号分隔，如 42,15,3,22,18）。"
            "**支持 subcopy 与 match 步骤**。组号口径 = style_index == "
            "quality_score.json 的 group_id（不重排、不转 0-based）"
        ),
    )
    parser.add_argument(
        "--apply-labels",
        default=None,
        help=(
            "**match 步骤专用**：交互标注的款号映射（JSON），"
            '如 \'{"group42": "101-25B31"}\'。'
            "值可以是款号字符串，也可以是对象 "
            '\'{"sku": "...", "cover_sec": 25.0}\'（含人工挑定的封面帧秒数）。'
            "带此参数 = 段2（补标回填）；不带 = 段1（出待标注清单）。"
            '键兼容 "42" 与 "group42"'
        ),
    )
    parser.add_argument(
        "--candidate-frames",
        type=int,
        default=6,
        help=("**match 段1 专用**：每组抽多少张候选帧（等间隔覆盖全片，不做质量判断）。默认 6"),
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
        "--account",
        default=None,
        help=(
            "账号名（[accounts.<name>] 的 key）—— 只影响账号级注入字段"
            "（hashtag 固定格 / 词库路径）。不传 = default_account。"
            "快手来源步骤传 --account kuaishou_xys"
        ),
    )
    parser.add_argument(
        "--style",
        choices=["original", "dense"],
        default=None,
        help=(
            "**trim15concat / scoring 步骤专用**：剪辑 / 打分风格覆盖"
            "（ADR-048 修订 2026-12-18；plan §6.6 A 方案 2026-12-19）—— "
            "original=Top3×15s 滑窗 / 时长适配看组时长；dense=卖点锚定子句精剪+硬切快接 / "
            "时长适配看 dense 精剪预估时长。不传 ⇒ 读 config 的 "
            "[steps.trim15concat].style / [steps.scoring].style"
        ),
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

    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )

    # ── 内存预检（2026-12-15 T56）────────────────────────────────────
    # ASR 是唯一真会被 OOM 杀的步骤 ⇒ **跑前**就拒绝，别跑到一半被杀。
    # ⚠️ 探测失败**不阻塞**（探测不到内存 ≠ 内存不够）—— 但要在 stderr 留痕。
    tier: str | None = None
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

    try:
        config_cls = step_config_class(args.step)
        cfg: Any = load_step_config(args.config, args.step, config_cls, account=args.account)
    except KeyError as exc:
        print(f"参数错误：{exc}", file=sys.stderr)
        return EXIT_USAGE
    except ConfigError as exc:
        print(f"参数错误：配置读取失败 —— {exc}", file=sys.stderr)
        return EXIT_USAGE

    # ── --style 覆盖（trim15concat / scoring；不传 ⇒ 读 config）────────
    if args.step in ("trim15concat", "scoring") and args.style is not None:
        cfg = replace(cfg, style=args.style)

    # ── tier 覆盖旋钮（CLI > 环境变量 > 自动探测 > config）──────────
    # config.toml 的现有值作为 mid/high 基线；low 档才降 ASR 片长 + 换预设。
    if tier is not None:
        try:
            settings = tier_settings(tier)
        except ValueError:
            settings = None
        if settings is not None:
            if args.step == "asr":
                cfg = replace(cfg, chunk_seconds=settings.asr_chunk_seconds)
            if args.step == "download":
                cfg = replace(cfg, concurrency=settings.download_concurrency)
            if args.step in {"cut", "subclip"}:
                cfg = replace(cfg, preset=settings.ffmpeg_preset)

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

    # ⚠️ **--only-styles 只对 subcopy / match 生效**（prompt §31.2 / §32）——
    # 其它步骤忽略该参数（不静默接受 ⇒ 传了没效果会让人以为筛过了）。
    only_styles = _parse_only_styles(args.only_styles)
    if only_styles is not None and args.step not in ("subcopy", "match"):
        raise HardFailure(f"--only-styles 只支持 subcopy / match 步骤（当前步骤 = {args.step}）")

    # ⚠️ **--apply-labels 只对 match 生效**（manual 档段2 补标入口）。
    if args.apply_labels is not None and args.step != "match":
        raise HardFailure(f"--apply-labels 只支持 match 步骤（当前步骤 = {args.step}）")

    fn = STEPS[args.step]
    if args.dry_run:
        # ⚠️ 只有支持 dry_run 的步骤才有「不调 LLM、不落盘」的语义 ——
        # 其余步骤忽略该开关（它们本来就是纯本地步骤）。
        from liveclip.steps import subcopy

        if args.step == "subcopy":
            assert isinstance(cfg, SubCopyConfig)  # 类型收窄，非运行时校验
            return subcopy.run(
                ws,
                cfg,
                report,
                dry_run=True,
                only_styles=only_styles,
                hashtag_base=cfg.hashtag_base,
            )
    if args.step == "subcopy":
        from liveclip.steps import subcopy

        assert isinstance(cfg, SubCopyConfig)  # 类型收窄，非运行时校验
        return subcopy.run(
            ws,
            cfg,
            report,
            only_styles=only_styles,
            # ⚠️ **账号级 hashtag 固定格**（ADR-017/048）—— 由 load_step_config
            # 从 [accounts.<active>].hashtag_base 灌进 cfg（active=default_account）。
            hashtag_base=cfg.hashtag_base,
        )
    if args.step == "match":
        from liveclip.steps import match as match_step

        assert isinstance(cfg, MatchConfig)  # 类型收窄，非运行时校验
        labels = None
        if args.apply_labels is not None:
            labels = match_step.parse_labels(args.apply_labels)
        return match_step.run(
            ws,
            cfg,
            report,
            only_styles=only_styles,
            labels=labels,
            frame_count=args.candidate_frames,
        )
    return fn(ws, cfg, report)


def _parse_only_styles(raw: str | None) -> list[int] | None:
    """``--only-styles "42,15,3"`` → ``[42, 15, 3]``。

    ⚠️ **不做 0-based 转换、不重排、不去重** —— 组号口径 =
    ``style_index`` **==** 打分 ``quality_score.json`` 的 ``group_id``
    （prompt §31.2）。只去重（同一个组号写两遍不该跑两次）。

    :param raw: 逗号分隔字符串；``None``/空 ⇒ ``None``（不筛）
    :raises HardFailure: 存在非整数项
    """
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    out: list[int] = []
    for piece in text.split(","):
        token = piece.strip()
        if not token:
            continue
        try:
            value = int(token)
        except ValueError as exc:
            raise HardFailure(
                f"--only-styles 的 {token!r} 不是整数（格式：逗号分隔的组号，如 42,15,3,22,18）"
            ) from exc
        if value not in out:
            out.append(value)
    if not out:
        raise HardFailure(f"--only-styles 解析后为空（原始值 {raw!r}）")
    return out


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
