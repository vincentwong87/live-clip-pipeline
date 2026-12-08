#!/usr/bin/env python
"""环节 2.5 预选择 CLI（ADR-013 决策 6）。

CLI 薄壳：只做参数解析 + 退出码，不含业务逻辑（plan §3.1）。

用法::

    # 从环节 2 的切分计划 + chat 分析出待审清单
    uv run python scripts/run_preselect.py --root data --session 20261207

    # 指定分析文件与配额
    uv run python scripts/run_preselect.py --root data --session 20261207 \\
      --analysis data/segments/20261207/analysis.json --quota 5

    # 只看会选哪些（不落盘）
    uv run python scripts/run_preselect.py --root data --session 20261207 --dry-run

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功（含「全部被剔除」—— 这是有效结论，不是失败）
- 1 = 硬失败（文件缺失 / 解析失败等）
- 2 = 参数错误

**⚠️ 本步骤 0 豆、零外部调用** —— 只读本地文件。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from liveclip.config import ConfigError, PreselectConfig, load_step_config
from liveclip.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.gap import GapDetectionError, measure_motion
from liveclip.preselect import (
    PreselectReport,
    PreselectResult,
    Segment,
    load_analysis,
    load_ledger,
    preselect,
)
from liveclip.workspace import Workspace


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="环节 2.5 预选择（按配额挑款）")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--config", default="config.toml", type=Path, help="配置文件")
    parser.add_argument("--session", required=True, help="场次 ID（如 20261207）")
    parser.add_argument(
        "--analysis",
        default=None,
        type=Path,
        help="chat 分析 JSON（默认 data/segments/<session>/analysis.json）",
    )
    parser.add_argument(
        "--styles",
        default=None,
        type=Path,
        help="款级片段清单（默认 data/segments/<session>/dense.json）",
    )
    parser.add_argument("--quota", default=None, type=int, help="配额（覆盖 config）")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印结果，不落盘",
    )
    parser.add_argument(
        "--fill-sku",
        action="store_true",
        help="交互式补款号：把**匹配失败**（款号为空）的入选段逐条问一遍",
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="跳过所有交互确认（配合 --fill-sku 时不提问，直接用现���款号）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ws = Workspace(root=args.root)

    try:
        cfg: PreselectConfig = load_step_config(  # type: ignore[assignment]
            args.config, "preselect", PreselectConfig
        )
    except ConfigError as exc:
        print(f"参数错误：配置读取失败 —— {exc}", file=sys.stderr)
        return EXIT_USAGE

    quota = args.quota if args.quota is not None else cfg.quota
    if quota < 0:
        print("参数错误：--quota 不能为负", file=sys.stderr)
        return EXIT_USAGE

    styles_path = args.styles or (ws.segments / args.session / "dense.json")
    analysis_path = args.analysis or (ws.segments / args.session / "analysis.json")
    ledger_path = ws.ledger / "edited.json"
    raw_path = ws.raw / f"{args.session}.mp4"

    if not styles_path.exists():
        print(
            f"硬失败：缺少款级清单 {styles_path}。"
            "请先跑 resegment_by_styles.py（按卖点密集区间重切，ADR-013 决策 7.3）",
            file=sys.stderr,
        )
        return EXIT_FAILED
    if not analysis_path.exists():
        print(
            f"硬失败：缺少 chat 分析 {analysis_path}。"
            "预选择需要 chat 分析的三类分段与款边界（0 豆）",
            file=sys.stderr,
        )
        return EXIT_FAILED

    segments = _load_segments(styles_path)
    if segments is None:
        return EXIT_FAILED

    try:
        analysis = load_analysis(analysis_path)
    except ValueError as exc:
        print(f"硬失败：{exc}", file=sys.stderr)
        return EXIT_FAILED

    ledger = load_ledger(ledger_path, ws.ledger / "deleted.jsonl")

    motion = _load_motion(raw_path, cfg)

    report = preselect(
        segments,
        analysis,
        ledger,
        motion,
        quota=quota,
        empty_ratio_threshold=cfg.empty_ratio_threshold,
        chat_ratio_threshold=cfg.chat_ratio_threshold,
        min_dense_seconds=cfg.min_dense_seconds,
        min_final_duration=cfg.min_final_duration,
        static_threshold=cfg.static_threshold,
        static_min_run_seconds=cfg.static_min_run_seconds,
        target_duration=(cfg.target_min_seconds, cfg.target_max_seconds),
        weight_dense=cfg.weight_dense,
        weight_style=cfg.weight_style,
        weight_chat=cfg.weight_chat,
        weight_dur=cfg.weight_dur,
        weight_repeat=cfg.weight_repeat,
    )

    _print_report(report)

    # ── 交互补款号（匹配失败的段）──────────────────────────────────────
    # ⚠️ 必须在**选出之后**做 —— 只有入选的段才值得花人工成本去补款号
    # （用户 2026-12-08：「理论不会有很多，这点成本我来负责」）。
    if args.fill_sku and not args.yes:
        report = _fill_sku_interactively(report, segments)

    if args.dry_run:
        print("\n（dry-run：未落盘）")
        return EXIT_OK

    out_path = ws.segments / args.session / "preselect.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report.to_json(), encoding="utf-8")
    print(f"\n待审清单已写入 {out_path}")

    # ── 记录本场选中的款（供下次降权）──────────────────────────────────
    from liveclip.preselect import record_selections

    record_selections(report.selected, ledger_path, session_id=args.session)
    print(f"已记录本场选中 {report.selected_count} 条到 {ledger_path}（下次降权用）")

    print("⚠️ 确认之后才能提交 smartedit —— 提交即扣 8 豆，不可退。")
    return EXIT_OK


def _fill_sku_interactively(
    report: PreselectReport, segments: list[Segment]
) -> PreselectReport:
    """逐条问「这个段是哪个款」，把款号补上。

    **只问匹配失败（款号为空）的入选段** —— 匹配成功的已有款号。
    用户成本自负（用户 2026-12-08：「理论不会有很多，这点成本我来负责」）。

    **不改动已经算好的排序** —— 补款号只影响台账记录与下次降权，
    本次的排序是按内容分算的（款号不参与打分）。

    :return: 补完款号后的**新**报告（``PreselectReport`` 是 frozen 的）
    """
    from dataclasses import replace

    by_index = {seg.index: seg for seg in segments}

    pending = [r for r in report.selected if not r.segment.style_code]
    if not pending:
        print("\n（没有款号为空的入选段 —— 无需补）")
        return report

    print(f"\n═══ 补款号（{len(pending)} 条待补）═══")
    print("输入款号回车确认；留空跳过；输入 q 结束。")

    filled: dict[int, str] = {}
    for result in pending:
        segment = by_index.get(result.segment.index)
        if segment is None:
            continue
        print(
            f"  段{segment.index:02d} [{segment.start:.0f}-{segment.end:.0f}] "
            f"{segment.duration:.0f}s score={result.score:.3f}"
        )
        try:
            answer = input("    款号 = ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n（已中断）")
            break
        if answer.lower() == "q":
            break
        if answer:
            filled[segment.index] = answer
            print(f"    ✅ 段{segment.index:02d} → {answer}")

    if not filled:
        return report

    def swap(items: tuple[PreselectResult, ...]) -> tuple[PreselectResult, ...]:
        out = []
        for item in items:
            sku = filled.get(item.segment.index)
            if sku:
                out.append(replace(item, segment=replace(item.segment, style_code=sku)))
            else:
                out.append(item)
        return tuple(out)

    return replace(
        report,
        selected=swap(report.selected),
        overflow=swap(report.overflow),
    )


def _load_segments(styles_path: Path) -> list[Segment] | None:
    """读**款级**片段清单（``styles.json``，重切产出）。

    ⚠️ **输入契约已变**（ADR-013 决策 7）：输入不再是「环节 2 的切片清单」
    （那是粗切容器，决策 7.5），而是「按 chat 款边界重切后的款级片段」。
    """
    import json

    try:
        payload = json.loads(styles_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"硬失败：款级清单读取失败 —— {exc}", file=sys.stderr)
        return None

    session_id = str(payload.get("session", ""))
    out: list[Segment] = []
    for item in payload.get("styles", []) or []:
        out.append(
            Segment(
                session_id=session_id,
                index=int(item["index"]),
                start=float(item["start"]),
                end=float(item["end"]),
                clip_path=Path(str(item["path"])),
                # ⚠️ 段级款号**不继承**（ADR-013 决策 7.4）：一律空，由人工判断
                style_code=str(item.get("style_code", "") or ""),
                fabric_term=str(item.get("fabric_term", "") or ""),
                color_and_style=str(item.get("color_and_style", "") or ""),
                # ⚠️ 两个时长是不同信号（ADR-013 决策 6 Step 3）
                dense_seconds=float(item.get("dense_seconds", 0.0) or 0.0),
                style_duration=float(item.get("style_duration", 0.0) or 0.0),
            )
        )
    return out


def _load_motion(raw_path: Path, cfg: PreselectConfig) -> object:
    """测本地帧间运动量（0 成本，ADR-011 的 static_frame 信号）。

    **测不出来不算致命** —— 退化是没有空镜过滤，R2 永不命中。
    """
    if not raw_path.exists():
        print(f"⚠️ 缺少回放 {raw_path}，跳过空镜过滤（R2 不生效）", file=sys.stderr)
        from liveclip.preselect import MotionSamples

        return MotionSamples()
    try:
        samples = measure_motion(raw_path, fps=1.0)
    except GapDetectionError as exc:
        print(f"⚠️ 运动量测量失败，跳过空镜过滤（R2 不生效）：{exc}", file=sys.stderr)
        from liveclip.preselect import MotionSamples

        return MotionSamples()
    return _samples_to_motion(samples)


def _samples_to_motion(samples: object) -> object:
    """把 gap 的采样转成 preselect 的 :class:`MotionSamples`。"""
    from liveclip.preselect import MotionSamples

    return MotionSamples(
        times=tuple(s.time for s in samples),  # type: ignore[union-attr]
        motions=tuple(s.motion for s in samples),  # type: ignore[union-attr]
    )


def _load_motion(raw_path: Path, cfg: PreselectConfig) -> object:
    """测本地帧间运动量（0 成本，ADR-011 的 static_frame 信号）。

    **测不出来不算致命** —— 退化是没有空镜过滤，R2 永不命中。
    """
    if not raw_path.exists():
        print(f"⚠️ 缺少回放 {raw_path}，跳过空镜过滤（R2 不生效）", file=sys.stderr)
        from liveclip.preselect import MotionSamples

        return MotionSamples()
    try:
        samples = measure_motion(raw_path, fps=1.0)
    except GapDetectionError as exc:
        print(f"⚠️ 运动量测量失败，跳过空镜过滤（R2 不生效）：{exc}", file=sys.stderr)
        from liveclip.preselect import MotionSamples

        return MotionSamples()
    return _samples_to_motion(samples)


def _samples_to_motion(samples: object) -> object:
    """把 gap 的采样转成 preselect 的 :class:`MotionSamples`。"""
    from liveclip.preselect import MotionSamples

    return MotionSamples(
        times=tuple(s.time for s in samples),  # type: ignore[union-attr]
        motions=tuple(s.motion for s in samples),  # type: ignore[union-attr]
    )


def _print_report(report: PreselectReport) -> None:
    """打印待审清单（ADR-013 Step 5）。"""
    print(f"配额 {report.quota} ｜ 通过 {report.selected_count} ｜ 剔除 {report.rejected_count}")

    print("\n═══ 待审清单（按 score 降序）═══")
    if not report.selected:
        print("  （无）")
    for index, result in enumerate(report.selected, start=1):
        seg = result.segment
        print(
            f"  {index}. 段{seg.index:02d} [{seg.start:.0f}-{seg.end:.0f}] "
            f"{seg.duration:.0f}s  score={result.score:.3f}"
        )
        print(
            f"     卖点 {result.dense_seconds:.0f}s(n={result.dense_norm:.2f}) ｜ "
            f"主推 {result.style_seconds:.0f}s(n={result.style_norm:.2f}) ｜ "
            f"闲聊 {result.chat_ratio:.0%}(s={result.chat_score:.2f}) ｜ "
            f"时长惩罚 {result.dur_penalty:.2f}"
        )
        print(
            f"     {seg.fabric_term or '(无术语)'} ｜ {seg.color_and_style or '(无描述)'} "
            f"｜ 款号 {seg.style_code or '(空，待人工补)'}"
        )
        print(f"     台账key {seg.ledger_key}")

    if report.overflow:
        print(f"\n═══ 因配额超额未入选（{len(report.overflow)} 条）═══")
        for result in report.overflow:
            print(
                f"  段{result.segment.index:02d} score={result.score:.3f} "
                f"[{result.segment.start:.0f}-{result.segment.end:.0f}]"
            )

    if report.rejected:
        print(f"\n═══ 被剔除（{report.rejected_count} 条）═══")
        counts = report.reason_counts()
        for reason, count in sorted(counts.items()):
            print(f"  {reason} × {count}")
        for item in report.rejected:
            print(
                f"  段{item.segment.index:02d} [{item.segment.start:.0f}-"
                f"{item.segment.end:.0f}] {item.reason} {item.detail}"
            )


if __name__ == "__main__":
    raise SystemExit(main())
