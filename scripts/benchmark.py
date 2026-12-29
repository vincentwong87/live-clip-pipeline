#!/usr/bin/env python
"""benchmark CLI —— 评测体系唯一入口（``init / label / run / report``，ADR-051 决策 4）。

**执行载体无关（STD-010）**：标注 / 评测 / 报告都能脱离 AI 界面在终端完成。

用法::

    # 1) 建/追加 manifest 版本（append-only，旧版本不可变；style 默认 dense）
    uv run python scripts/benchmark.py init --session <id> [--session <id> ...] \
        [--note "..."] [--style dense]

    # 2) 交互式 gold 标注（可中断续标；已标跳过）
    uv run python scripts/benchmark.py label --layer L1 --session <id> [--version v1]
    uv run python scripts/benchmark.py label --layer L3 --session <id>
    uv run python scripts/benchmark.py label --layer L2 --session <id>
    uv run python scripts/benchmark.py label --layer L4 --session <id>

    # 2b) CSV 批量标（导出待标项 → Excel 填 → 导回）
    uv run python scripts/benchmark.py label --layer L3 --session <id> --export-csv /tmp/l3.csv
    uv run python scripts/benchmark.py label --layer L3 --session <id> --import-csv /tmp/l3.csv

    # 3) 跑评测（只读生产产物；首次落基线快照，二次带 --baseline 出 diff）
    uv run python scripts/benchmark.py run --version v1
    uv run python scripts/benchmark.py run --version v1 --baseline data/benchmark/v1/baseline

    # 4) 只读重渲染报告（从最近一次指标 json 重出 md，不重跑评测）
    uv run python scripts/benchmark.py report --version v1

退出码（STD-002 §2）：
- 0 = 成功
- 1 = 业务失败（manifest / gold / 评测 / 报告定位失败）
- 2 = 参数错误（argparse）
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from liveclip.benchmark.eval import EvalError, EvalResult, run_eval
from liveclip.benchmark.label import (
    GoldError,
    export_items_csv,
    import_gold_csv,
    label_session,
)
from liveclip.benchmark.manifest import (
    ManifestError,
    add_version,
    find_version_for_session,
    load_manifest,
    version_dir_path,
)
from liveclip.benchmark.report import render_report
from liveclip.benchmark.snapshot import snapshot_session
from liveclip.core.config import ConfigError
from liveclip.core.errors import EXIT_FAILED, EXIT_OK


def _add_root(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--root",
        default=Path("data"),
        type=Path,
        help="data 根目录（默认 data）",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="benchmark 评测体系 CLI（ADR-051）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="建/追加 manifest 版本（append-only）")
    _add_root(p_init)
    p_init.add_argument("--session", action="append", required=True, help="场次 ID（可多次传）")
    p_init.add_argument("--note", default="", help="版本说明")
    p_init.add_argument(
        "--style",
        default="dense",
        help="剪辑风格（ADR-054 决策 3；默认 dense，如 dense/original）",
    )

    p_label = sub.add_parser("label", help="gold 标注：交互式 或 CSV 批量（导出/导入）")
    _add_root(p_label)
    p_label.add_argument(
        "--layer",
        required=True,
        choices=["L1", "L3", "L2", "L4"],
        help="标注层（L4=精剪对错，ADR-054）",
    )
    p_label.add_argument("--session", required=True, help="场次 ID")
    p_label.add_argument("--version", default=None, help="benchmark 版本（默认含该场的最新版本）")
    p_label.add_argument("--annotator", default="cli", help="标注人标识（默认 cli）")
    csv_group = p_label.add_mutually_exclusive_group()
    csv_group.add_argument(
        "--export-csv",
        default=None,
        metavar="PATH",
        help="把待标项导出为 CSV（人用 Excel 填标注列）",
    )
    csv_group.add_argument(
        "--import-csv",
        default=None,
        metavar="PATH",
        help="读回填好的 CSV 写入 gold（坏行报行号跳过，不整体阻断）",
    )

    p_run = sub.add_parser("run", help="跑评测并出报告（只读生产产物）")
    _add_root(p_run)
    p_run.add_argument("--version", required=True, help="benchmark 版本（如 v1）")
    p_run.add_argument(
        "--baseline",
        default=None,
        type=Path,
        help="基线快照目录（含 metrics.json）或 json 路径；不传=首次运行落基线",
    )
    p_run.add_argument(
        "--config",
        default=Path("config.toml"),
        type=Path,
        help="配置文件路径（读 [benchmark.llm_eval]；默认 config.toml）",
    )

    p_report = sub.add_parser("report", help="只读重渲染已有指标 json 为 md")
    _add_root(p_report)
    p_report.add_argument("--version", required=True, help="benchmark 版本（如 v1）")

    p_snapshot = sub.add_parser("snapshot", help="复制评测输入快照，使 benchmark 自包含（ADR-055）")
    _add_root(p_snapshot)
    p_snapshot.add_argument("--version", required=True, help="benchmark 版本（如 v1）")
    p_snapshot.add_argument(
        "--skip-video",
        action="store_true",
        help="只快照 json，跳过 L4 成片 mp4（磁盘紧张时；L4 复核能力随之失去）",
    )
    return parser


def _cmd_init(args: argparse.Namespace) -> int:
    version = add_version(args.root, list(args.session), args.note, style=args.style)
    print(f"已创建 benchmark 版本 {version}（style={args.style}，场次：{', '.join(args.session)}）")
    print(f"manifest: {(args.root / 'benchmark' / 'manifest.json').as_posix()}")
    return EXIT_OK


def _cmd_label(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.root)
    version = args.version
    if version is None:
        version = find_version_for_session(manifest, args.session)
        if version is None:
            print(
                f"错误：manifest 里找不到场次 {args.session} 的版本（先跑 benchmark init）",
                file=sys.stderr,
            )
            return EXIT_FAILED
    else:
        entry = manifest.get(version)
        if entry is None:
            print(f"错误：manifest 里没有版本 {version}", file=sys.stderr)
            return EXIT_FAILED
        if not any(s.session_id == args.session for s in entry.sessions):
            print(f"错误：版本 {version} 不包含场次 {args.session}", file=sys.stderr)
            return EXIT_FAILED
    version_dir = version_dir_path(args.root, version)
    if args.export_csv:
        count = export_items_csv(version_dir, args.layer, args.session, args.export_csv)
        print(f"已导出 {count} 条待标项：{args.layer} {args.session} → {args.export_csv}")
        return EXIT_OK
    if args.import_csv:
        result = import_gold_csv(
            version_dir,
            args.layer,
            args.session,
            args.import_csv,
            annotator="csv",
        )
        print(
            f"CSV 导入完成：{result.layer} {result.session_id} "
            f"导入 {result.imported} 条 / 空行跳过 {result.skipped_empty} 条 "
            f"/ 错误 {len(result.errors)} 条 → {result.labels_path}"
        )
        for err in result.errors:
            print(f"  {err}", file=sys.stderr)
        return EXIT_OK
    stats = label_session(version_dir, args.layer, args.session, annotator=args.annotator)
    print(
        f"标注完成：{stats.layer} {stats.session_id} "
        f"共 {stats.total_items} 项 / 新标 {stats.newly_labeled} / 跳过 {stats.skipped} "
        f"/ 已标 {stats.already_labeled} → {stats.labels_path}"
    )
    return EXIT_OK


def _cmd_run(args: argparse.Namespace) -> int:
    version_dir = version_dir_path(args.root, args.version)
    result = run_eval(
        version_dir,
        baseline_dir=args.baseline,
        config_path=args.config,
    )
    md_path, json_path = render_report(result)
    print(
        f"结论：{result.conclusions.get('overall')}（{result.conclusions.get('overall_reason')}）"
    )
    for layer in ("selection", "lexicon", "copy"):
        info = result.conclusions.get("layers", {}).get(layer, {})
        print(
            f"  - {layer}: {info.get('conclusion')}（样本 {info.get('sample')}，"
            f"{info.get('reason')}）"
        )
    print(f"报告 md  : {md_path}")
    print(f"报告 json: {json_path}")
    return EXIT_OK


def _cmd_report(args: argparse.Namespace) -> int:
    version_dir = version_dir_path(args.root, args.version)
    reports_dir = version_dir / "reports"
    candidates = sorted(reports_dir.glob(f"{args.version}_*.json"))
    if not candidates:
        print(
            f"错误：{reports_dir} 下没有 {args.version} 的指标 json（先跑 benchmark run）",
            file=sys.stderr,
        )
        return EXIT_FAILED
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    try:
        payload = json.loads(latest.read_text(encoding="utf-8"))
        result = EvalResult.from_dict(payload)
    except (OSError, json.JSONDecodeError, EvalError) as exc:
        print(f"错误：读指标 json 失败（{latest}）：{exc}", file=sys.stderr)
        return EXIT_FAILED
    md_path, json_path = render_report(result)
    print(f"已从 {latest.name} 重渲染报告")
    print(f"报告 md  : {md_path}")
    print(f"报告 json: {json_path}")
    return EXIT_OK


def _cmd_snapshot(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.root)
    entry = manifest.get(args.version)
    if entry is None:
        print(f"错误：manifest 里没有版本 {args.version}", file=sys.stderr)
        return EXIT_FAILED
    version_dir = version_dir_path(args.root, args.version)
    for sess in entry.sessions:
        sid = sess.session_id
        recut_dir = args.root / "recut" / sid
        session_dir = args.root / "sessions" / sid
        result = snapshot_session(
            version_dir,
            sid,
            recut_dir=recut_dir,
            session_dir=session_dir,
            skip_video=args.skip_video,
        )
        print(
            f"已快照 {sid}：json {result['json']} 个 / 视频 {result['video']} 个 / 源缺失 {result['missing']} 个"
        )
    print(f"快照目录: {(version_dir / 'snapshot').as_posix()}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init":
            return _cmd_init(args)
        if args.command == "label":
            return _cmd_label(args)
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "report":
            return _cmd_report(args)
        if args.command == "snapshot":
            return _cmd_snapshot(args)
    except (ManifestError, GoldError, EvalError, ConfigError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAILED
    print(f"未知子命令：{args.command}", file=sys.stderr)
    return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
