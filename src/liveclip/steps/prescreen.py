"""步骤：A-1 本地预筛（分级判定 + 软删除）（ADR-024）。

**纯本地信号，零模型调用、零云端调用、零付费。**

流程：

```
data/work/<unit_id>/segments/plan.json          ← 粗切段（上游）
  │ ① 测运动量（gap.measure_motion —— 复用 1.0 原语）
  │ ② 测低信息（lowinfo.measure_low_info —— 新增）
  ▼
  │ ③ 分级判定（prescreen.prescreen —— 硬淘汰/软标记/保留）
  ▼
  │ ④ 硬淘汰段 → 软删除（移 clips/_rejected/）
  ▼
data/work/<unit_id>/segments/prescreen.json      ← 淘汰清单（本步骤产出）
data/work/<unit_id>/segments/frame_signals.json  ← 帧级信号（同一趟扫帧顺手落盘）
```

**为什么在 chat 之前**：A-2（ASR + LLM）只对**存活段**跑（ADR-019 决策 2），
A-1 前置就能省掉对明显废段的调用（ADR-024 背景）。

**帧级信号落盘**（ADR-035 决策 4，收口 T34）：
A-1 扫完全场 lowinfo 后，把**逐帧原值**顺手落盘（**零额外扫描**），
A-3 的「起始帧非废帧」硬约束改读这个文件，不再自己扫全场
（实测自扫全场要 1 分 44 秒 / 67 分钟）。
⚠️ 落的是**原值不是判定** —— 阈值是业务判据（STD-004 §2），判定留给消费方算。

**输入粒度 = 粗切段**（``plan.json`` 的 ``ledger.segments``）——
A-1 跑在 chat 分析之前，拿不到款级片段（``dense.json`` 是 chat 之后才有的）。

**软删除而非物理删**（ADR-024 决策 4）：硬淘汰段移进 ``clips/_rejected/``，
**不删文件** —— 「误杀可发现」需要看得见被删了什么。

**淘汰清单必须有信号值 + 原因编号**（N-13）：不许静默丢弃。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from liveclip.core.config import PrescreenConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.framesignals import FRAME_SIGNALS_NAME, write_frame_signals
from liveclip.lowinfo import LowInfoSamples
from liveclip.prescreen import (
    LowInfoView,
    PrescreenReport,
    PrescreenResult,
    ResolutionView,
    SegmentView,
    StyleBoundary,
    prescreen,
)
from liveclip.prescreen import PrescreenConfig as CorePrescreenConfig
from liveclip.preselect import MotionSamples
from liveclip.resolution import ResolutionSamples

__all__ = ["REJECTED_DIR_NAME", "run"]

#: 硬淘汰段的软删除目录名（在 ``clips/`` 下）
REJECTED_DIR_NAME = "_rejected"


def run(ws: Workspace, cfg: PrescreenConfig, report: ReportWriter) -> StepOutcome:
    """跑 A-1 本地预筛。

    :param ws: 落盘根
    :param cfg: 本步骤配置（阈值全在 config.toml）
    :param report: 报告写入器
    """
    # ── 特性开关（Q-3）────────────────────────────────────────────────
    if not cfg.enabled:
        report.warning("prescreen", "disabled", "A-1 已关闭（prescreen.enabled=false），跳过")
        return StepOutcome(
            status="ok",
            exit_code=0,
            message="A-1 已关闭，跳过（prescreen.enabled=false）",
        )

    session_id = ws.session_id
    plan_path = ws.segments / "plan.json"
    if not plan_path.exists():
        raise HardFailure(f"缺少切分计划 {plan_path}，请先跑 segment 步骤")

    source = ws.raw / f"{session_id}.mp4"
    if not source.exists():
        raise HardFailure(f"缺少回放文件 {source}，请先跑 download 步骤")

    segments = _load_segments(plan_path)
    if not segments:
        raise HardFailure(f"切分计划 {plan_path} 里没有片段，无从预筛")

    # ── ① 运动量（复用 1.0 原语）─────────────────────────────────────
    motion = _load_motion(source, cfg, report)

    # ── ② 低信息（新增原语）───────────────────────────────────────────
    low_info = _load_low_info(source, cfg, report)

    # ── ②.5 分辨率采样（2.1 B-1）───────────────────────────────────────
    resolution = _load_resolution(source, cfg, report)
    duration = _source_duration(source, report) if resolution else 0.0
    main_resolution = _main_resolution_of(resolution, duration)
    if main_resolution is not None:
        report.success(
            "prescreen",
            "resolution",
            f"主流分辨率 {main_resolution[0]}x{main_resolution[1]}（关键帧 {len(resolution)} 个）",
            width=main_resolution[0],
            height=main_resolution[1],
            keyframes=len(resolution),
        )
    elif cfg.reject_low_resolution:
        report.warning(
            "prescreen",
            "resolution",
            "主流分辨率不可得（关键帧 <2 或采样失败）—— 分辨率判据 P4 跳过",
        )

    # ── ③ 分级判定 ────────────────────────────────────────────────────
    def static_ratio_of(segment: SegmentView) -> float:
        seconds = motion.static_seconds_in(
            segment.start,
            segment.end,
            threshold=cfg.static_threshold,
            min_run_seconds=cfg.static_min_run_seconds,
        )
        return min(1.0, seconds / segment.duration) if segment.duration > 0 else 0.0

    def low_info_of(segment: SegmentView) -> LowInfoView:
        windows = low_info.dead_windows_in(
            segment.start,
            segment.end,
            dark_threshold=cfg.dark_threshold,
            flat_threshold=cfg.flat_threshold,
            min_run_seconds=cfg.dead_min_run_seconds,
        )
        return LowInfoView(
            dark_ratio=low_info.dark_ratio_in(
                segment.start, segment.end, dark_threshold=cfg.dark_threshold
            ),
            flat_ratio=low_info.flat_ratio_in(
                segment.start, segment.end, flat_threshold=cfg.flat_threshold
            ),
            dead_ratio=low_info.dead_ratio_in(
                segment.start,
                segment.end,
                dark_threshold=cfg.dark_threshold,
                flat_threshold=cfg.flat_threshold,
                min_run_seconds=cfg.dead_min_run_seconds,
            ),
            dead_windows=tuple((w.start, w.end) for w in windows),
        )

    def resolution_of(segment: SegmentView) -> ResolutionView:
        return _resolution_in(resolution, segment.start, segment.end)

    boundaries = _load_style_boundaries(ws, report)

    result = prescreen(
        segments,
        static_ratio_of=static_ratio_of,
        low_info_of=low_info_of,
        style_boundaries=boundaries,
        resolution_of=resolution_of,
        main_resolution=main_resolution,
        config=_to_core_config(cfg),
        source=str(source),
    )

    # ── ④ 软删除 + 写淘汰清单 ─────────────────────────────────────────
    moved = _soft_delete(ws, result, report)

    out_path = ws.segments / "prescreen.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(result.to_json(), encoding="utf-8")

    # ── ⑤ 帧级信号落盘（同一趟扫帧的结果，零额外扫描）────────────────
    # ADR-035 决策 4：A-3 复用这个文件替代自扫全场（省 1 分 44 秒 / 场）
    frame_path = _write_frame_signals(ws, low_info, cfg, report)

    for item in result.rejected:
        report.success(
            "prescreen",
            item.label,
            f"硬淘汰（{item.reason_text()}）→ 移入 {REJECTED_DIR_NAME}/",
            start=item.start,
            end=item.end,
            reasons=list(item.reasons),
        )
    for item in result.flagged:
        report.warning(
            "prescreen",
            item.label,
            f"软标记（{item.reason_text()}）—— 保留，继续走 A-2",
            start=item.start,
            end=item.end,
            reasons=list(item.reasons),
        )

    return StepOutcome(
        status="warn" if result.flagged_count else "ok",
        exit_code=0,
        artifacts=(out_path, frame_path) if frame_path else (out_path,),
        message=(
            f"预筛 {result.total_count} 段：保留 {result.kept_count}、"
            f"软标记 {result.flagged_count}、硬淘汰 {result.rejected_count}"
            f"（淘汰率 {result.reject_rate:.1%}，软删除 {moved} 段）"
        ),
    )


def _write_frame_signals(
    ws: Workspace,
    low_info: LowInfoSamples,
    cfg: PrescreenConfig,
    report: ReportWriter,
) -> Path | None:
    """落盘帧级信号（ADR-035 决策 4）。

    **零额外扫描** —— 直接序列化 A-1 已经测好的逐帧原值。

    ⚠️ **测帧失败时落一个空文件**（而不是不落）——
    下游（A-3）据此判定「帧级信号不可用」⇒ 该硬约束 ``skipped``，
    而不是「读到旧文件」造成假信号。

    :returns: 落盘路径；测帧失败返回 ``None``
    """
    if not low_info.frames:
        report.warning(
            "prescreen",
            "frame-signals",
            f"低信息测量无结果 —— 不落 {FRAME_SIGNALS_NAME}（下游「起始帧非废帧」将跳过）",
        )
        return None

    path = ws.segments / FRAME_SIGNALS_NAME
    write_frame_signals(
        path,
        times=[f.time for f in low_info.frames],
        y_avgs=[f.y_avg for f in low_info.frames],
        contrasts=[f.contrast for f in low_info.frames],
        sample_fps=cfg.sample_fps,
    )
    report.success(
        "prescreen",
        "frame-signals",
        f"帧级信号落盘：{len(low_info.frames)} 帧 → {FRAME_SIGNALS_NAME}",
        frames=len(low_info.frames),
    )
    return path


def _to_core_config(cfg: PrescreenConfig) -> CorePrescreenConfig:
    """把步骤配置转成核心判定配置。

    ⚠️ **阈值有两份**（步骤配置 vs 核心判定配置）—— 这是刻意的：
    步骤配置是 ``config.toml`` 的镜像（STD-004 §2），核心判定配置是
    纯计算模块的入参（不依赖 config.toml，可直接单测）。
    """
    return CorePrescreenConfig(
        dark_threshold=cfg.dark_threshold,
        flat_threshold=cfg.flat_threshold,
        dead_min_run_seconds=cfg.dead_min_run_seconds,
        reject_low_info_ratio=cfg.reject_low_info_ratio,
        flag_low_info_ratio=cfg.flag_low_info_ratio,
        reject_static_ratio=cfg.reject_static_ratio,
        flag_static_ratio=cfg.flag_static_ratio,
        reject_min_seconds=cfg.reject_min_seconds,
        flag_min_seconds=cfg.flag_min_seconds,
        flag_style_overlap=cfg.flag_style_overlap,
        reject_low_resolution=cfg.reject_low_resolution,
    )


def _load_segments(plan_path: Path) -> tuple[SegmentView, ...]:
    """从切分计划读粗切段。

    ⚠️ **自己读 JSON，不走 ``liveclip.segment.load_plan``** —— 后者返回的
    :class:`~liveclip.segment.StyleSegment` 不带段序号，而 A-1 的淘汰清单
    需要序号（人工复核时要说「第几段」）。这里补上序号。
    """
    try:
        payload = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HardFailure(f"切分计划读取失败：{exc}") from exc

    raw = payload.get("ledger", {}).get("segments", [])
    out: list[SegmentView] = []
    for index, item in enumerate(raw, start=1):
        start = float(item["start"])
        end = float(item["end"])
        label = f"{start:.0f}-{end:.0f}"
        out.append(
            SegmentView(
                index=index,
                start=start,
                end=end,
                label=label,
                style_code=str(item.get("style_code", "")),
            )
        )
    return tuple(out)


def _load_motion(source: Path, cfg: PrescreenConfig, report: ReportWriter) -> MotionSamples:
    """测运动量（**复用 1.0 原语** ``gap.measure_motion``）。

    失败不阻断 —— 运动量缺失时静止占比恒为 0，判定降级为「只按其它信号判」，
    **宁漏勿杀**（误杀丢的是款）。失败记警告。
    """
    from liveclip.gap import GapDetectionError, measure_motion

    try:
        samples = measure_motion(source, fps=cfg.sample_fps)
    except GapDetectionError as exc:
        report.warning("prescreen", "motion", f"运动量测量失败（不阻断，静止信号置零）：{exc}")
        return MotionSamples()

    return MotionSamples(
        times=tuple(s.time for s in samples),
        motions=tuple(s.motion for s in samples),
    )


def _load_low_info(source: Path, cfg: PrescreenConfig, report: ReportWriter) -> LowInfoSamples:
    """测低信息（**新增原语** ``lowinfo.measure_low_info``）。

    失败不阻断 —— 同上，缺低信息信号时该判据不生效。
    """
    from liveclip.lowinfo import LowInfoError, measure_low_info

    try:
        return measure_low_info(source, fps=cfg.sample_fps)
    except LowInfoError as exc:
        report.warning("prescreen", "low-info", f"低信息测量失败（不阻断，该判据不生效）：{exc}")
        return LowInfoSamples()


def _load_resolution(source: Path, cfg: PrescreenConfig, report: ReportWriter) -> ResolutionSamples:
    """测分辨率（**新增原语** ``resolution.measure_resolution``，2.1 B-1）。

    失败不阻断（**宁漏勿杀**）—— 缺分辨率信号时 P4 判据不生效，其余判据照常。
    """
    del cfg  # 采样不需要阈值；保留签名与 _load_motion/_load_low_info 对齐
    from liveclip.resolution import ResolutionError, measure_resolution

    try:
        return measure_resolution(source)
    except ResolutionError as exc:
        report.warning("prescreen", "resolution", f"分辨率采样失败（不阻断，P4 判据不生效）：{exc}")
        return ResolutionSamples()


def _source_duration(source: Path, report: ReportWriter) -> float:
    """源文件时长（用于「最后一个关键帧的跨度 = 文件时长 − 当前 time」）。"""
    from liveclip.core.probe import ProbeError, probe

    try:
        return probe(source).duration_seconds
    except (ProbeError, OSError, ImportError) as exc:
        report.warning(
            "prescreen", "resolution", f"源文件时长探测失败（主流按最后关键帧封顶）：{exc}"
        )
        return 0.0


def _main_resolution_of(samples: ResolutionSamples, duration: float) -> tuple[int, int] | None:
    """**全场主流分辨率** = 时长加权众数（每个关键帧的跨度 = 下一个关键帧 time − 当前 time；
    最后一个 = 文件时长 − 当前 time）。

    关键帧数 < 2 ⇒ 不可得（返回 None）⇒ P4 判据整体跳过。
    """
    n = len(samples.times)
    if n < 2:
        return None
    end_time = duration if duration > samples.times[-1] else samples.times[-1]
    weights: dict[tuple[int, int], float] = {}
    for index in range(n):
        moment = samples.times[index]
        nxt = samples.times[index + 1] if index + 1 < n else end_time
        span = max(0.0, nxt - moment)
        key = (samples.widths[index], samples.heights[index])
        weights[key] = weights.get(key, 0.0) + span
    if not weights:
        return None
    return max(weights.items(), key=lambda item: item[1])[0]


def _resolution_in(samples: ResolutionSamples, start: float, end: float) -> ResolutionView:
    """段 ``[start, end)`` 内**跨度加权最大**的 ``(width, height)``。

    段内无关键帧 ⇒ ``ResolutionView(available=False)``（跳过该判据，不误杀）。
    """
    n = len(samples.times)
    indices = [i for i in range(n) if start <= samples.times[i] < end]
    if not indices:
        return ResolutionView(available=False)
    weights: dict[tuple[int, int], float] = {}
    for index in indices:
        moment = samples.times[index]
        nxt = samples.times[index + 1] if index + 1 < n else end
        span = max(0.0, min(nxt, end) - moment)
        key = (samples.widths[index], samples.heights[index])
        weights[key] = weights.get(key, 0.0) + span
    width, height = max(weights.items(), key=lambda item: item[1])[0]
    return ResolutionView(width=width, height=height, available=True)


def _load_style_boundaries(ws: Workspace, report: ReportWriter) -> tuple[StyleBoundary, ...]:
    """读款边界区间（**可选信号** —— match / chat 分析跑过才有）。

    ⚠️ **缺失时返回空序列**，该信号整体跳过 —— 不报错、不阻断。
    （ADR-024「最可能错的地方」第 2 点：款归属本身可能不准，
    就算有也只能软标记。）
    """
    for name in ("analysis.json", "dense.json"):
        path = ws.segments / name
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue

        boundaries: list[StyleBoundary] = []
        styles = payload.get("styles") if isinstance(payload, dict) else None
        for item in styles or []:
            try:
                boundaries.append(
                    StyleBoundary(
                        start=float(item["start"]),
                        end=float(item["end"]),
                        style_code=str(item.get("style_code", "")),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        if boundaries:
            return tuple(boundaries)

    report.warning(
        "prescreen",
        "style-boundary",
        "款边界重叠信号跳过（未找到 analysis.json / dense.json）",
    )
    return ()


def _soft_delete(ws: Workspace, result: PrescreenReport, report: ReportWriter) -> int:
    """把硬淘汰段**软删除** —— 移进 ``clips/_rejected/``（不物理删）。

    ADR-024 决策 4：软删除是「误杀可发现」的必要条件 ——
    被删段必须**看得见**（有画面），只留信号值等于没删。

    ⚠️ **找不到对应切片时只记清单不动文件** —— 硬淘汰清单里照样有条目
    （信号值与原因都在），但不强造目录。
    """
    rejected = result.rejected
    if not rejected:
        return 0

    rejected_root = ws.clips / REJECTED_DIR_NAME
    moved = 0

    for item in rejected:
        source_dir = _find_clip_dir(ws, item)
        if source_dir is None:
            report.warning(
                "prescreen",
                item.label,
                f"硬淘汰但找不到切片目录（清单仍记录，未移动文件）：{item.reason_text()}",
            )
            continue
        target = rejected_root / source_dir.name
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                # 同名已存在（重跑）⇒ 幂等跳过，不覆盖
                report.warning(
                    "prescreen",
                    item.label,
                    f"{REJECTED_DIR_NAME}/{source_dir.name} 已存在，跳过移动",
                )
                moved += 1
                continue
            shutil.move(str(source_dir), str(target))
        except OSError as exc:
            report.local_failure("prescreen", item.label, f"软删除失败（不影响判定结论）：{exc}")
            continue
        moved += 1

    return moved


def _find_clip_dir(ws: Workspace, item: PrescreenResult) -> Path | None:
    """找该段对应的切片目录。

    ⚠️ 目录名用的是**四舍五入的秒**（实测段10 目录 ``3376-3636`` vs plan 的
    ``3376-3635.987``），所以不能只按 plan 的值拼路径 —— 直接扫目录。
    """
    pending = ws.clips / "_pending"
    if not pending.exists():
        return None
    wanted = f"clip_{item.index:02d}.mp4"
    for directory in sorted(pending.iterdir()):
        if not directory.is_dir():
            continue
        if (directory / wanted).exists():
            return directory
    return None
