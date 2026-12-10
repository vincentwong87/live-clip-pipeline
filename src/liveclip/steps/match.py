"""步骤：LLM 款匹配（plan §6.5 / ADR-007）。

**这是后处理，不阻塞主流程**（ADR-007 决策 2）：

- 下载 → 切片是**主流程**，必须能独立跑完并产出可用切片。
- 款匹配是**附加的后处理步骤**，失败/超时/关闭时，切片照常落盘，
  只是款号字段为空。
- 匹配结果**只写元数据**，不改动切片文件本身。

**可开关**（ADR-007 决策 3）：``match.mode ∈ {off, llm, embedding}``。
``off`` 时完全不跑，款恒为未匹配 —— **主流程零影响、零开销**。

**帧预筛是必需前置**（ADR-009）：坏帧不是准确率下降，是**调用直接失败**。
"""

from __future__ import annotations

from pathlib import Path

from liveclip.core.config import MatchConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.match import Confirmed

__all__ = ["run"]


def run(ws: Workspace, cfg: MatchConfig, report: ReportWriter) -> StepOutcome:
    """给已切好的片段补款号归属。

    :param ws: 落盘根
    :param cfg: 本步骤配置
    :param report: 报告写入器
    """
    if cfg.mode == "off":
        report.warning("match", "off", "匹配已关闭（match.mode=off），款号保持为空")
        return StepOutcome(
            status="ok",
            exit_code=0,
            message="匹配已关闭，款号保持为空（零开销、零副作用）",
        )

    if cfg.mode == "embedding":
        raise HardFailure(
            "match.mode=embedding 尚未实现（ADR-005 降为兜底，P-8 明确 Step 1 不装 "
            "embedding 依赖）。当前只支持 off / llm"
        )

    replay_id = _replay_id(ws)
    plan_path = ws.segments / replay_id / "plan.json"
    if not plan_path.exists():
        raise HardFailure(f"缺少切分计划 {plan_path}，请先跑 segment 步骤")

    from liveclip.match import MatchError, match_frames
    from liveclip.segment import SegmentError, load_plan

    try:
        plan = load_plan(plan_path)
    except SegmentError as exc:
        raise HardFailure(f"切分计划读取失败: {exc}") from exc

    candidates = _candidates(ws)
    if not candidates:
        report.warning(
            "match",
            replay_id,
            "款图库为空，未参与匹配（款号保持为空）—— 请先跑 gallery 步骤",
        )
        return StepOutcome(
            status="warn",
            exit_code=0,
            message="款图库为空，跳过匹配（款号保持为空）",
        )

    tmp_root = ws.cache / "match_tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)

    # 候选拼图**全量共享** —— 一次构建、所有片段复用
    # （实测 168 张 × 10 段各自重建 = 10 倍重复渲染，会打爆内存）
    from liveclip.match import build_candidate_pages

    pages_dir = tmp_root / "sheets"
    pages_dir.mkdir(parents=True, exist_ok=True)
    try:
        candidate_pages, codes = build_candidate_pages(candidates, pages_dir)
    except MatchError as exc:
        report.warning("match", replay_id, f"候选拼图构建失败，跳过匹配: {exc}")
        return StepOutcome(
            status="warn",
            exit_code=0,
            message="候选拼图构建失败，跳过匹配（款号保持为空）",
        )

    confirmed = 0
    needs_confirm = 0
    failed = 0

    for index, segment in enumerate(plan.ledger.segments, start=1):
        label = segment.style_code or f"片段{index}"
        try:
            frames = _pick_frames(ws, replay_id, segment, cfg)
            if not frames:
                report.warning("match", label, "无可用帧，跳过匹配（款号保持为空）")
                failed += 1
                continue

            result = match_frames(
                frames,
                candidates,
                tmp_root=tmp_root,
                model_id=cfg.model,
                max_tokens=cfg.max_tokens,
                candidate_pages=candidate_pages,
                codes=codes,
            )
        except MatchError as exc:
            # **匹配失败不阻断主流程**（ADR-007 决策 2）—— 只影响款号字段
            failed += 1
            report.warning("match", label, f"匹配失败（款号保持为空，不阻断）: {exc}")
            continue

        _write_assignment(plan_path, index, result, report, label)
        if isinstance(result.assignment, Confirmed):
            confirmed += 1
        else:
            needs_confirm += 1

    _cleanup(tmp_root)

    return StepOutcome(
        status="warn" if (needs_confirm or failed) else "ok",
        exit_code=0,
        message=(f"匹配完成：确认 {confirmed}，待确认 {needs_confirm}，失败 {failed}"),
    )


def _pick_frames(
    ws: Workspace,
    replay_id: str,
    segment: object,
    cfg: MatchConfig,
) -> list[Path]:
    """挑该片段的帧。

    **帧预筛是必需前置**（ADR-009）：坏帧会让 LLM 调用直接失败
    （reasoning token 撞上限、content 返回空），不是准确率下降。

    帧从回放里现抽 —— 抽帧后再打分预筛。
    """
    from liveclip.frames import FrameSelector, measure_frame_quality, select_frames

    raw = ws.raw / f"{replay_id}.mp4"
    if not raw.exists():
        return []

    selector = FrameSelector(top_n=cfg.frames_per_call)
    try:
        qualities = measure_frame_quality(
            raw,
            start=segment.start,  # type: ignore[attr-defined]
            end=segment.end,  # type: ignore[attr-defined]
            sample_step=selector.sample_step,
        )
    except Exception:
        return []

    picked = select_frames(
        qualities,
        top_n=selector.top_n,
        clarity_weight=selector.clarity_weight,
        stability_weight=selector.stability_weight,
        min_gap_ratio=selector.min_gap_ratio,
    )
    if not picked:
        return []

    frames_dir = ws.frames_cache / replay_id
    frames_dir.mkdir(parents=True, exist_ok=True)

    from liveclip.core.ffmpeg import FfmpegError, run_ffmpeg

    out: list[Path] = []
    for order, quality in enumerate(picked, start=1):
        dest = frames_dir / f"seg{order:02d}_{quality.sec:.2f}.jpg"
        try:
            run_ffmpeg(
                [
                    "-ss",
                    f"{quality.sec:.3f}",
                    "-i",
                    str(raw),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=480:-2",
                    "-q:v",
                    "3",
                    "-y",
                    str(dest),
                ],
                timeout=120.0,
            )
        except FfmpegError:
            continue
        if dest.exists():
            out.append(dest)
    return out


def _candidates(ws: Workspace) -> list[tuple[str, Path]]:
    """读本地缓存的候选图（款号 + 路径）。

    **本地优先**（ADR-007 决策 4）：只读缓存，不在匹配环节调飞书。
    """
    from liveclip.feishu import load_gallery_index

    entries = load_gallery_index(ws.cache)
    out: list[tuple[str, Path]] = []
    for entry in entries:
        sku = str(entry.get("sku", ""))
        file_name = str(entry.get("file", ""))
        if not sku or not file_name:
            continue
        path = ws.feishu_img / file_name
        if path.exists():
            out.append((sku, path))
    return out


def _write_assignment(
    plan_path: Path,
    index: int,
    result: object,
    report: ReportWriter,
    label: str,
) -> None:
    """把归属写回 segment json（**只写元数据，不动切片文件**）。"""
    import json

    payload = json.loads(plan_path.read_text(encoding="utf-8"))
    segments = payload.get("ledger", {}).get("segments", [])
    if index - 1 >= len(segments):
        return

    assignment = result.assignment  # type: ignore[attr-defined]
    if isinstance(assignment, Confirmed):
        segments[index - 1]["style_code"] = assignment.sku
        segments[index - 1]["assignment"] = {
            "status": "confirmed",
            "sku": assignment.sku,
        }
        report.success(
            "match",
            label,
            f"确认款号 {assignment.sku}（置信度 {result.confidence}）",  # type: ignore[attr-defined]
            sku=assignment.sku,
        )
    else:
        candidates = [{"sku": sku, "score": score} for sku, score in assignment.candidates]
        segments[index - 1]["assignment"] = {
            "status": "needs_confirm",
            "candidates": candidates,
        }
        report.warning(
            "match",
            label,
            f"待确认：{len(candidates)} 个候选（置信度 {result.confidence}）",  # type: ignore[attr-defined]
            candidates=candidates,
        )

    plan_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _cleanup(tmp_root: Path) -> None:
    """清理匹配临时文件（``match.mode=off`` 时也不留残留）。"""
    import shutil

    if tmp_root.exists():
        shutil.rmtree(tmp_root, ignore_errors=True)


def _replay_id(ws: Workspace) -> str:
    candidates = sorted(ws.segments.glob("*/plan.json")) if ws.segments.exists() else []
    if not candidates:
        raise HardFailure(f"{ws.segments} 下没有切分计划，请先跑 segment 步骤")
    if len(candidates) > 1:
        raise HardFailure(
            f"{ws.segments} 下有多个切分计划（{', '.join(p.parent.name for p in candidates)}）"
        )
    return candidates[0].parent.name
