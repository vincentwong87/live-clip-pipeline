"""步骤：选片后 LLM 视觉一次调用 —— **款号 + 封面帧 + 画面语义**（ADR-038 决策 5）。

**输入从 segment 换成「选片后的 Top N 组」**（ADR-038 §4 架构衔接点）：

- 组号 = 打分产物 ``quality_score.json`` 的 ``group_id``（口径同 subcopy 的
  ``only_styles``，见 :mod:`liveclip.steps.subcopy`）
- 视频 = ``data/recut/<session>/group<NN>_素材.mp4``（精剪后的组素材，**不是全场 raw**）
- 候选图库 = 本地缓存的款图（``cache/feishu_img/index.json``，**本地优先**，不调飞书）

**帧选择改 LLM 自选**（ADR-038 决策 1+2）：

- 抽帧密度 **1s**，**抽全片所有帧**，**不做物理量打分、不预筛**
- 全部帧拼成一张帧拼图，LLM 在 prompt 里自选 3~6 帧（``selected_frames``）
- ⇒ 取代 ADR-009 决策 1/3 的物理量打分（ADR-009 的核心判断「帧预筛是必需前置」仍成立）

**为什么必须改**（RES-035 六测锁死的根因）：42 组用物理量抽帧（抽在 18~28s 手持过渡段）
连测四次全失败（误匹配 708-S8873 / 101-ZLC26818）；换成「清晰黑图」或「LLM 自选帧」
立刻命中 ``101-25B31``。**根因是帧选择，不是颜色、不是图库、不是 LLM 能力。**

**无匹配分两路**（ADR-038「最可能错的地方」第 2 条）：「无匹配」可能是「库内漏匹配」
也可能是「真库外」⇒ 无匹配触发一次**加密抽帧重跑**；仍无匹配才归「库外」，
款号字段标「待确认」交人工。

⚠️ **漏匹配（款号空）安全，误匹配（写错款号）危险，宁可偏保守。**

**不阻塞主流程**（ADR-007 决策 2）：匹配失败只影响款号字段，切片照常落盘。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from liveclip.core.config import MatchConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.match import Confirmed, NeedsConfirm

__all__ = ["run"]

#: 打分产物在选片目录里的相对路径（组号口径 = ``quality_score.json`` 的 ``group_id``）
SCORING_REL = "scoring/quality_score.json"

#: 匹配结果落盘（选片目录内，**与选片产物同源**）
MATCH_REL = "match/match_result.json"


def run(
    ws: Workspace,
    cfg: MatchConfig,
    report: ReportWriter,
    *,
    only_styles: list[int] | None = None,
) -> StepOutcome:
    """给选片后的 Top N 组补款号归属 + 封面帧 + 画面语义。

    :param ws: 落盘根
    :param cfg: 本步骤配置
    :param report: 报告写入器
    :param only_styles: **只跑这几组**（``None`` = 按打分取 Top N）。
        组号口径 = ``quality_score.json`` 的 ``group_id``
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

    recut_dir = ws.recut
    scoring_path = recut_dir / SCORING_REL
    if not scoring_path.exists():
        raise HardFailure(
            f"缺少打分产物 {scoring_path}，请先跑选片打分步骤"
            "（match 的输入是选片后的 Top N 组，不是 plan.json 的 segment）"
        )

    groups = _select_groups(scoring_path, cfg, only_styles)
    if not groups:
        report.warning("match", "top_n", "打分产物里没有可匹配的组，跳过匹配")
        return StepOutcome(
            status="warn",
            exit_code=0,
            message="没有可匹配的组（款号保持为空）",
        )

    candidates = _candidates(ws)
    if not candidates:
        report.warning(
            "match",
            "gallery",
            "款图库为空，未参与匹配（款号保持为空）—— 请先跑 gallery 步骤",
        )
        return StepOutcome(
            status="warn",
            exit_code=0,
            message="款图库为空，跳过匹配（款号保持为空）",
        )

    tmp_root = ws.cache / "match_tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)

    # 候选拼图**全量共享** —— 一次构建、所有组复用
    # （实测 168 张 × 10 段各自重建 = 10 倍重复渲染，会打爆内存）
    from liveclip.match import MatchError, build_candidate_pages

    pages_dir = tmp_root / "sheets"
    pages_dir.mkdir(parents=True, exist_ok=True)
    try:
        candidate_pages, codes = build_candidate_pages(
            candidates,
            pages_dir,
            per_page=cfg.candidates_per_page,
            cell=cfg.candidate_cell_px,
        )
    except MatchError as exc:
        report.warning("match", "candidates", f"候选拼图构建失败，跳过匹配: {exc}")
        return StepOutcome(
            status="warn",
            exit_code=0,
            message="候选拼图构建失败，跳过匹配（款号保持为空）",
        )

    results: list[dict[str, Any]] = []
    confirmed = 0
    needs_confirm = 0
    failed = 0
    out_of_library = 0

    for group in groups:
        group_id = int(group["group_id"])
        video = recut_dir / f"group{group_id:02d}_素材.mp4"
        label = f"group{group_id:02d}"
        try:
            if not video.exists():
                report.warning("match", label, f"组素材不存在，跳过匹配: {video}")
                failed += 1
                continue

            frames = _extract_frames(ws, video, group_id, interval=cfg.frame_interval)
            if not frames:
                report.warning("match", label, "无可用帧，跳过匹配（款号保持为空）")
                failed += 1
                continue

            result = _match_one(
                frames,
                candidates,
                candidate_pages=candidate_pages,
                codes=codes,
                cfg=cfg,
                tmp_root=tmp_root,
                label=label,
                frame_interval=cfg.frame_interval,
            )

            # ── 无匹配 → 加密抽帧重跑（区分「库内漏匹配」与「真库外」）────
            retried = False
            if result.no_match and cfg.retry_on_no_match:
                retried = True
                dense_frames = _extract_frames(
                    ws, video, group_id, interval=cfg.retry_frame_interval
                )
                if dense_frames:
                    result = _match_one(
                        dense_frames,
                        candidates,
                        candidate_pages=candidate_pages,
                        codes=codes,
                        cfg=cfg,
                        tmp_root=tmp_root,
                        label=label,
                        frame_interval=cfg.retry_frame_interval,
                    )

            record = _to_record(group, result, retried=retried)
            results.append(record)

            if result.no_match:
                out_of_library += 1
                report.warning(
                    "match",
                    label,
                    "库外（重跑后仍无匹配）—— 款号标「待确认」交人工",
                    group_id=group_id,
                    reason=result.reason[:200],
                )
            elif isinstance(result.assignment, Confirmed):
                confirmed += 1
                report.success(
                    "match",
                    label,
                    f"确认款号 {result.assignment.sku}（置信度 {result.confidence}）",
                    group_id=group_id,
                    sku=result.assignment.sku,
                    cover_frame=result.cover_frame,
                )
            else:
                needs_confirm += 1
                cands = [
                    {"sku": sku, "score": score}
                    for sku, score in result.assignment.candidates
                ]
                report.warning(
                    "match",
                    label,
                    f"待确认：{len(cands)} 个候选（置信度 {result.confidence}）",
                    group_id=group_id,
                    candidates=cands,
                )
        except Exception as exc:  # noqa: BLE001 —— 匹配失败不阻断主流程
            failed += 1
            report.warning("match", label, f"匹配失败（款号保持为空，不阻断）: {exc}")
            continue

    dedup = _dedup_by_sku(results)

    out_path = _write_result(
        recut_dir,
        results,
        dedup=dedup,
        cfg=cfg,
        session_id=ws.session_id,
    )

    _cleanup(tmp_root)

    return StepOutcome(
        status="warn" if (needs_confirm or failed or out_of_library) else "ok",
        exit_code=0,
        artifacts=(out_path,),
        message=(
            f"匹配完成：确认 {confirmed}，待确认 {needs_confirm}，"
            f"库外待确认 {out_of_library}，失败 {failed}"
        ),
    )


# ── 组选择 ──────────────────────────────────────────────────────────────


def _select_groups(
    scoring_path: Path,
    cfg: MatchConfig,
    only_styles: list[int] | None,
) -> list[dict[str, Any]]:
    """读打分产物 → 选出要匹配的组。

    - ``only_styles`` 给了 ⇒ **只跑这几组**（组号 = ``group_id``）
    - 否则 ⇒ 按 ``final_score`` 降序取 **Top N**（``cfg.top_n``，默认 7）

    Top N 留缓冲（7 而非 5）是为 ADR-038 §4 决策 2 的「同款去重后置」留余量 ——
    同一款可能占掉多个组位。
    """
    try:
        payload = json.loads(scoring_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HardFailure(f"打分产物读取失败 {scoring_path}: {exc}") from exc

    scores = payload.get("scores") if isinstance(payload, dict) else None
    if not isinstance(scores, list):
        raise HardFailure(f"打分产物结构异常（缺 scores 数组）: {scoring_path}")

    groups: list[dict[str, Any]] = []
    for row in scores:
        if not isinstance(row, dict) or "group_id" not in row:
            continue
        groups.append(row)

    if only_styles is not None:
        wanted = set(only_styles)
        groups = [g for g in groups if int(g["group_id"]) in wanted]
        groups.sort(key=lambda g: int(g["group_id"]))
        return groups

    groups.sort(key=lambda g: float(g.get("final_score", 0.0)), reverse=True)
    return groups[: max(0, cfg.top_n)]


# ── 候选图库 ────────────────────────────────────────────────────────────


def _candidates(ws: Workspace) -> list[Any]:
    """读本地缓存的候选图（**一款多图**，ADR-038 决策 4）。

    **本地优先**（ADR-007 决策 4）：只读缓存，不在匹配环节调飞书。
    """
    from liveclip.feishu import load_gallery_files
    from liveclip.match import CandidateUnit

    out: list[CandidateUnit] = []
    for sku, paths in load_gallery_files(ws.cache):
        out.append(CandidateUnit(sku=sku, images=tuple(paths)))
    return out


# ── 抽帧 ────────────────────────────────────────────────────────────────


def _extract_frames(
    ws: Workspace,
    video: Path,
    group_id: int,
    *,
    interval: float,
) -> list[Path]:
    """按 ``interval`` 秒间隔抽**全片所有帧**（ADR-038 决策 1+2）。

    ⚠️ **不做物理量打分、不预筛** —— ADR-009 的「帧预筛」从「本地打分」换成
    「LLM 自选」。帧数随素材时长线性涨（60s 素材 = 60 帧）⇒ 拼图列数自适应。

    **帧号 ↔ 时间的对应**：``fps`` 滤镜从 t=0 开始等间隔取 ⇒ 第 n 张 = 第 (n-1)×interval 秒。
    这与 :func:`liveclip.match.frame_no_to_sec` 的换算一致（**由代码算，不由模型报秒**）。

    :param interval: 抽帧间隔（秒）。1 = 常规；0.5 = 加密重跑
    """
    from liveclip.core.ffmpeg import FfmpegError, run_ffmpeg

    fps = 1.0 / interval if interval > 0 else 1.0
    frames_dir = ws.frames_cache / ws.session_id / f"match_group{group_id:02d}"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("f_*.jpg"):
        old.unlink()

    pattern = frames_dir / "f_%04d.jpg"
    try:
        run_ffmpeg(
            [
                "-i",
                str(video),
                "-vf",
                f"fps={fps:g},scale=480:-2",
                "-q:v",
                "3",
                "-y",
                str(pattern),
            ],
            timeout=600.0,
        )
    except FfmpegError:
        return []

    return sorted(frames_dir.glob("f_*.jpg"))


# ── 一次调用 ────────────────────────────────────────────────────────────


def _match_one(
    frames: list[Path],
    candidates: list[Any],
    *,
    candidate_pages: tuple[Path, ...],
    codes: dict[str, str],
    cfg: MatchConfig,
    tmp_root: Path,
    label: str,
    frame_interval: float,
) -> Any:
    """调一次 LLM 拿三合一结果（款号 + 封面帧 + 画面语义）。

    :param frame_interval: 本次抽帧间隔 —— 必须与抽帧时一致，否则帧号 → 秒换算错。
        加密重跑（0.5s）时**必须**传 0.5，否则 ``cover_sec`` 会按 1s 算。
    """
    from liveclip.match import match_frames

    return match_frames(
        frames,
        candidates,
        tmp_root=tmp_root,
        model_id=cfg.model,
        max_tokens=cfg.max_tokens,
        candidate_pages=candidate_pages,
        codes=codes,
        reasoning_effort=cfg.reasoning_effort,
        frame_interval=frame_interval,
    )


def _to_record(group: dict[str, Any], result: Any, *, retried: bool) -> dict[str, Any]:
    """把匹配结果落成一条 JSON 记录。"""
    assignment = result.assignment
    if isinstance(assignment, Confirmed):
        assignment_out: dict[str, Any] = {"status": "confirmed", "sku": assignment.sku}
    elif result.no_match:
        # 库外（重跑后仍无匹配）⇒ 款号字段标「待确认」交人工
        assignment_out = {"status": "out_of_library", "sku": "待确认"}
    else:
        assignment_out = {
            "status": "needs_confirm",
            "candidates": [
                {"sku": sku, "score": score} for sku, score in assignment.candidates
            ],
        }

    return {
        "group_id": int(group["group_id"]),
        "final_score": group.get("final_score"),
        "assignment": assignment_out,
        "confidence": result.confidence,
        "reason": result.reason,
        "video_description": result.video_description,
        "selected_frames": list(result.selected_frames),
        "cover_frame": result.cover_frame,
        "cover_sec": result.cover_sec,
        "cover_desc": result.cover_desc,
        "no_match": result.no_match,
        "retried": retried,
    }


# ── 同款去重（后置）──────────────────────────────────────────────────────


def _dedup_by_sku(results: list[dict[str, Any]]) -> dict[str, Any]:
    """**同款去重后置**（ADR-038 §4 架构衔接点 2）。

    三合一跑完 ⇒ 同一款号（``sku``）可能命中多个组 ⇒ **只留打分最高那个**，
    其余从候选剔除（不重复剪辑同一个款）。

    ⚠️ **这不是新增打分维度** —— 它是「款号前置」的用途：
    先知道款号，才知道哪几个组其实是同一件衣服。

    ⚠️ 只对**已确认**的款号去重 —— ``needs_confirm`` / ``out_of_library`` 不参与
    （款号还没定，去重会把不同款误并）。
    """
    by_sku: dict[str, list[dict[str, Any]]] = {}
    for row in results:
        assignment = row.get("assignment", {})
        if assignment.get("status") != "confirmed":
            continue
        sku = str(assignment.get("sku", ""))
        if not sku:
            continue
        by_sku.setdefault(sku, []).append(row)

    kept: list[int] = []
    dropped: list[dict[str, Any]] = []
    for sku, rows in by_sku.items():
        rows.sort(key=lambda r: float(r.get("final_score") or 0.0), reverse=True)
        kept.append(int(rows[0]["group_id"]))
        for row in rows[1:]:
            dropped.append(
                {
                    "group_id": int(row["group_id"]),
                    "sku": sku,
                    "reason": f"同款重复（款号 {sku}），已由 group{rows[0]['group_id']:02d} 保留",
                    "kept_group_id": int(rows[0]["group_id"]),
                }
            )

    return {"kept": sorted(kept), "dropped": dropped}


# ── 落盘 ────────────────────────────────────────────────────────────────


def _write_result(
    recut_dir: Path,
    results: list[dict[str, Any]],
    *,
    dedup: dict[str, Any],
    cfg: MatchConfig,
    session_id: str,
) -> Path:
    """落匹配结果（选片目录内 ``match/match_result.json``）。"""
    payload = {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "session": session_id,
        "model": cfg.model,
        "params": {
            "top_n": cfg.top_n,
            "frame_interval": cfg.frame_interval,
            "retry_frame_interval": cfg.retry_frame_interval,
            "retry_on_no_match": cfg.retry_on_no_match,
            "reasoning_effort": cfg.reasoning_effort,
            "max_tokens": cfg.max_tokens,
            "candidates_per_page": cfg.candidates_per_page,
            "candidate_cell_px": cfg.candidate_cell_px,
        },
        "groups": results,
        "dedup": dedup,
    }
    out = recut_dir / MATCH_REL
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def _cleanup(tmp_root: Path) -> None:
    """清理匹配临时文件（``match.mode=off`` 时也不留残留）。"""
    import shutil

    if tmp_root.exists():
        shutil.rmtree(tmp_root, ignore_errors=True)
