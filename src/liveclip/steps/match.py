"""步骤：选片后 LLM 视觉一次调用 —— **款号 + 封面帧 + 画面语义**（ADR-038 决策 5）。

**输入从 segment 换成「选片后的 Top N 组」**（ADR-038 §4 架构衔接点）：

- 组号 = 打分产物 ``quality_score.json`` 的 ``group_id``（口径同 subcopy 的
  ``only_styles``，见 :mod:`liveclip.steps.subcopy`）
- 视频 = ``data/work/<unit_id>/recut/group<NN>_素材.mp4``（精剪后的组素材，**不是全场 raw**）
- 候选图库 = 本地缓存的款图（``cache/feishu_img/index.json``，**本地优先**，不调飞书）

**帧选择改 LLM 自选**（ADR-038 决策 1+2）：

- 抽帧密度 **1s**，**抽全片所有帧**，**不做物理量打分、不预筛**
- 全部帧拼成一张帧拼图，LLM 在 prompt 里自选 3~6 帧（``selected_frames``）
- ⇒ 取代 ADR-009 决策 1/3 的物理量打分（ADR-009 的核心判断「帧预筛是必需前置」仍成立）

**为什么必须改**（RES-035 六测锁死的根因）：42 组用物理量抽帧（抽在 18~28s 手持过渡段）
连测四次全失败（误匹配 708-S8873 / 101-ZLC26818）；换成「清晰黑图」或「LLM 自选帧」
立刻命中 ``101-25B31``。**根因是帧选择，不是颜色、不是图库、不是 LLM 能力。**

**款号两档 mode**（ADR-038 决策 6）：

- ``manual``（**默认**）：款号由**对话层交互标注**取得 —— 段1 出待标注清单
  （含代表画面），段2 由对话层 AI 用 ``--apply-labels`` 回填。**零 LLM** —— 日常开发档
- ``llm``：LLM 三合一识别（决策 1~5 全保留），失败**直接交人工**（不再自动加密重跑）
- ⚠️ **``off`` 档已取消** —— 款号在当前流程必填（同款去重 / 选片新鲜度调权 /
  发布回填账本三处都依赖），「款号为空」是非法状态；「不烧 LLM」请用 ``manual``

**llm 档的细节**（ADR-038 决策 1~5）：见 :func:`_run_llm`。

⚠️ **漏匹配（款号空）安全，误匹配（写错款号）危险，宁可偏保守。**

**不阻塞主流程**（ADR-007 决策 2）：匹配失败只影响款号字段，切片照常落盘。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from liveclip.core.config import MatchConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.match import Confirmed
from liveclip.upload import UploadLedger, UploadStatus

__all__ = ["LabelInput", "parse_labels", "run"]

#: 打分产物在选片目录里的相对路径（组号口径 = ``quality_score.json`` 的 ``group_id``）
SCORING_REL = "scoring/quality_score.json"

#: 匹配结果落盘（选片目录内，**与选片产物同源**）
MATCH_REL = "match/match_result.json"

#: **manual 档**的待标注清单（选片目录内，与匹配结果同源）
#: ⚠️ **不含款号** —— 款号由段2 的 ``--apply-labels`` 参数回填（用户不碰文件）
MANUAL_PENDING_REL = "match/manual_pending.json"

#: 合法 mode 取值（``off`` 已取消 —— ADR-038 决策 6）
VALID_MODES = ("manual", "llm", "embedding")

#: 段1 每组抽多少张候选帧（等间隔覆盖全片，不做质量判断）
DEFAULT_CANDIDATE_FRAMES = 6

#: 账本时间串未带时区时的默认业务时区（+08:00，Asia/Shanghai）——
#: 解析口径对齐 ``reconcile_upload._is_scheduled_in_future``
_BUSINESS_TZ = timezone(timedelta(hours=8))

#: 上传账本相对 ``ws.ledger`` 的文件名（单 JSON 对象 ``{"records": [...]}``）
UPLOAD_LEDGER_NAME = "upload.json"


@dataclass(frozen=True, slots=True)
class LabelInput:
    """一条人工标注（段2 补标入口的解析结果）。

    :param sku: 款号（禁传字段，只本地读写）
    :param cover_sec: **人工挑定的封面帧秒数**。``None`` = 未指定封面帧
        （cover 侧据此报错交人工，**不自动挑帧**）。
    """

    sku: str
    cover_sec: float | None = None


def run(
    ws: Workspace,
    cfg: MatchConfig,
    report: ReportWriter,
    *,
    only_styles: list[int] | None = None,
    labels: dict[int, LabelInput] | None = None,
    frame_count: int = DEFAULT_CANDIDATE_FRAMES,
) -> StepOutcome:
    """给选片后的 Top N 组补款号归属 + 封面帧 + 画面语义。

    **两档 mode**（ADR-038 决策 6）：

    - ``manual``（默认）：款号由**对话层交互标注**取得 —— 段1 出待标注清单，
      段2 用 ``labels`` 回填。**零 LLM**、零拼图 —— 日常开发档，不烧 MiniMax 额度
    - ``llm``：LLM 三合一识别（款号 + 封面帧 + 画面语义），决策 1~5 全保留

    ⚠️ **``off`` 档已取消**（款号必填）；非法 mode **报错停**，不静默短路。

    :param ws: 落盘根
    :param cfg: 本步骤配置
    :param report: 报告写入器
    :param only_styles: **只跑这几组**（``None`` = 按打分取 Top N）。
        组号口径 = ``quality_score.json`` 的 ``group_id``
    :param labels: **段2 补标入口** —— ``{组号: LabelInput}``。``None`` = 段1（出清单）
    :param frame_count: 段1 每组抽多少张候选帧（等间隔覆盖全片）
    """
    if cfg.mode not in VALID_MODES:
        raise HardFailure(
            f"match.mode={cfg.mode!r} 非法。合法取值：{VALID_MODES} —— "
            "⚠️ `off` 档已于 2026-12-14 取消（ADR-038 决策 6）：款号在当前流程必填"
            "（同款去重 / 选片新鲜度调权 / 发布回填账本三处都依赖），"
            "「款号为空」是非法状态；「不烧 LLM」请用 `manual` 档"
        )

    if cfg.mode == "embedding":
        raise HardFailure(
            "match.mode=embedding 尚未实现（ADR-005 降为兜底，P-8 明确 Step 1 不装 "
            "embedding 依赖）。当前只支持 manual / llm"
        )

    if labels is not None and cfg.mode != "manual":
        raise HardFailure("--apply-labels 只对 manual 档有效（llm 档的款号由模型判定）")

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

    if cfg.mode == "manual":
        return _run_manual(
            ws,
            cfg,
            report,
            groups=groups,
            recut_dir=recut_dir,
            labels=labels,
            frame_count=frame_count,
        )

    return _run_llm(
        ws,
        cfg,
        report,
        groups=groups,
        recut_dir=recut_dir,
    )


def _run_manual(
    ws: Workspace,
    cfg: MatchConfig,
    report: ReportWriter,
    *,
    groups: list[dict[str, Any]],
    recut_dir: Path,
    labels: dict[int, LabelInput] | None = None,
    frame_count: int = DEFAULT_CANDIDATE_FRAMES,
) -> StepOutcome:
    """**manual 档**：款号由**对话层交互标注**取得 —— **零 LLM**（ADR-038 决策 6 二次修订）。

    **两段式**：

    - **段1**（无 ``labels``）：选组 → 每组抽 **N 张候选帧**（等间隔、不判质量）
      → 全落 ``manual_pending`` → 落 ``match_result.json`` + **待标注清单**
      ``match/manual_pending.json`` → 结束。
    - **段2**（有 ``labels``）：把指定组的 assignment 改成 ``confirmed``（其余保持
      ``manual_pending``）→ 复用 ``_dedup_by_sku`` → ``_write_result`` 落盘。

    ⚠️ **用户永远不碰文件** —— 款号由对话层 AI 问用户得到，再通过 ``--apply-labels``
    参数回填（不落中间标注文件）。异构只发生在「谁填 sku」这一个点，
    拿到 sku 之后的下游（去重 / 落盘 / 封面）与 llm 档**完全同构**。

    ⚠️ **款号是禁传字段** —— 只本地读写，绝不出现在任何发给模型的文本里。
    """
    # 款号是否在图库里（**只告警，不改归属**）—— 人工可能写错款号，
    # 而「误匹配不可逆」是 ADR-038 的核心顾虑。零成本（读本地索引，不调 LLM）。
    known_skus = {unit.sku for unit in _candidates(ws)}

    results: list[dict[str, Any]] = []
    confirmed = 0
    pending = 0

    for group in groups:
        group_id = int(group["group_id"])
        label = f"group{group_id:02d}"
        given = (labels or {}).get(group_id)
        sku = given.sku if given is not None else ""
        cover_sec = given.cover_sec if given is not None else None
        record = _to_manual_record(group, sku, cover_sec=cover_sec)
        results.append(record)
        if sku:
            confirmed += 1
            if known_skus and sku not in known_skus:
                report.warning(
                    "match",
                    label,
                    f"人工标注的款号 {sku} 不在款图库里（可能写错），请复核",
                    group_id=group_id,
                    sku=sku,
                )
            extra = f"，封面帧 {cover_sec}s" if cover_sec is not None else ""
            report.success(
                "match",
                label,
                f"人工标注款号 {sku}{extra}",
                group_id=group_id,
                sku=sku,
                cover_sec=cover_sec,
            )
        else:
            pending += 1
            report.warning(
                "match",
                label,
                "待人工标注款号（款号空，不阻塞）",
                group_id=group_id,
            )

    dedup = _build_dedup(ws, cfg, results)

    # 段1 才出「待标注清单」—— 段2 是补标，清单已被消化，不必重写。
    pending_path: Path | None = None
    if labels is None:
        pending_path = _write_pending_list(ws, groups, recut_dir, report, frame_count=frame_count)

    out_path = _write_result(
        recut_dir,
        results,
        dedup=dedup,
        cfg=cfg,
        session_id=ws.session_id,
        labels_source="interactive" if labels is not None else "pending",
    )

    _cleanup(ws.cache / "match_tmp")

    artifacts = (out_path,) if pending_path is None else (out_path, pending_path)
    return StepOutcome(
        status="warn" if pending else "ok",
        exit_code=0,
        artifacts=artifacts,
        message=(f"人工标注档完成：已标注 {confirmed}，待人工标注 {pending}（零 LLM 调用）"),
    )


def parse_labels(raw: str) -> dict[int, LabelInput]:
    """解析 ``--apply-labels`` 的 JSON 标注 ⇒ ``{组号: LabelInput}``。

    **两种值形态都认**：

    | 形态 | 例子 | 含义 |
    |---|---|---|
    | **字符串** | ``"101-25B31"`` | 只给款号，封面帧不管（走切片帧兜底报错交人工） |
    | **对象** | ``{"sku": "101-25B31", "cover_sec": 25.0}`` | 款号 + **人工挑定的封面帧秒数** |

    键兼容 ``"group42"`` 与 ``"42"`` 两种写法（沿用上轮的键解析逻辑，
    只是**读参数不读文件**）。

    ⚠️ **款号是禁传字段** —— 这里解析出来的款号只进本地 JSON，
    绝不进入任何发给模型的文本。

    :param raw: JSON 字符串（命令行原样传入）
    :raises HardFailure: JSON 格式非法 / 值形态非法 / 组号非法
    """
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HardFailure(
            f'--apply-labels 不是合法 JSON：{exc}（格式：\'{{"group42": "101-25B31"}}\'）'
        ) from exc
    if not isinstance(payload, dict):
        raise HardFailure(
            f"--apply-labels 必须是 JSON 对象（组号 → 款号），实际是 {type(payload).__name__}"
        )

    out: dict[int, LabelInput] = {}
    for key, value in payload.items():
        raw_key = str(key).strip()
        if raw_key.lower().startswith("group"):
            raw_key = raw_key[5:]
        try:
            group_id = int(raw_key)
        except ValueError as exc:
            raise HardFailure(
                f'--apply-labels 的键 {key!r} 不是合法组号（应为 42 或 "group42"）'
            ) from exc

        out[group_id] = _parse_label_value(key, value)
    return out


def _parse_label_value(key: str, value: object) -> LabelInput:
    """解析单个标注值 ⇒ :class:`LabelInput`（字符串或对象两种形态）。"""
    if isinstance(value, str):
        sku = value.strip()
        if not sku:
            raise HardFailure(f"--apply-labels 的 {key!r} 的款号为空字符串")
        return LabelInput(sku=sku, cover_sec=None)

    if isinstance(value, dict):
        raw_sku = value.get("sku")
        if not isinstance(raw_sku, str) or not raw_sku.strip():
            raise HardFailure(
                f"--apply-labels 的 {key!r} 是对象形态，但缺 sku 字段或 sku 不是非空字符串"
            )
        raw_sec = value.get("cover_sec")
        cover_sec: float | None = None
        if raw_sec is not None:
            if isinstance(raw_sec, bool) or not isinstance(raw_sec, (int, float)):
                raise HardFailure(
                    f"--apply-labels 的 {key!r} 的 cover_sec 必须是数字秒数，"
                    f"实际是 {type(raw_sec).__name__}"
                )
            cover_sec = float(raw_sec)
            if cover_sec < 0:
                raise HardFailure(f"--apply-labels 的 {key!r} 的 cover_sec 不能为负")
        return LabelInput(sku=raw_sku.strip(), cover_sec=cover_sec)

    raise HardFailure(
        f"--apply-labels 的 {key!r} 的值必须是款号字符串或对象"
        '（{"sku": "...", "cover_sec": 25.0}），实际是 '
        f"{type(value).__name__}"
    )


def _sample_candidate_frames(
    ws: Workspace,
    video: Path,
    group_id: int,
    *,
    count: int,
) -> list[Path]:
    """**等间隔抽 N 张候选帧**（覆盖全片，**不做质量判断**，零 LLM、零 M4）。

    ⚠️ **不做任何自动挑帧算法**（用户 2026-12-14 明确指示：「我看视频就行，
    你不用帮我挑选帧，你也选不好」）—— 款号与封面帧由人看候选帧判断，
    脚本只负责给出「一条组 → N 张候选画面」的索引。

    **为什么不做「物理量挑清晰帧」**（实测反证，RES-038 §3）：边缘密度
    （清晰度代理）会被**高纹理画面**带偏 —— 42 组前 40s 是干花装饰
    （边缘密度 13.7~14.5）比衣服本身（11.7~12.3）还锐 ⇒ 清晰度峰值落在
    装饰段而非商品段，用户拿到的画面**认不出是哪款**，反而干扰标注。
    色彩离群度、中心边缘密度比、场景切换也都验过，同样不可靠 ⇒ 交给人眼。

    **等间隔而不是固定 1s**：候选帧是给人挑的，要**覆盖全片**（商品可能在
    任意时段出现），不是密集采样。

    :param count: 抽几张（<=0 ⇒ 不抽）
    :return: 候选帧路径列表（按时间顺序）；抽不出时返回空列表
    """
    from liveclip.core.ffmpeg import FfmpegError, run_ffmpeg
    from liveclip.core.probe import ProbeError, probe

    if count <= 0:
        return []

    try:
        info = probe(video)
    except ProbeError:
        return []

    duration = info.duration_seconds
    if duration <= 0:
        return []

    # 采样点：均匀铺满 [0, duration)，避免最后一帧越界
    step = duration / count
    secs = [min(duration - 0.001, i * step + step / 2.0) for i in range(count)]

    out_dir = ws.recut / "match" / "frames"
    out_dir.mkdir(parents=True, exist_ok=True)
    frames: list[Path] = []
    for index, sec in enumerate(secs):
        out = out_dir / f"group{group_id:02d}_c{index:02d}.jpg"
        try:
            run_ffmpeg(
                [
                    "-ss",
                    f"{sec:.3f}",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "2",
                    "-y",
                    str(out),
                ],
                timeout=300.0,
            )
        except FfmpegError:
            continue
        if out.exists():
            frames.append(out)
    return frames


def _write_pending_list(
    ws: Workspace,
    groups: list[dict[str, Any]],
    recut_dir: Path,
    report: ReportWriter,
    *,
    frame_count: int,
) -> Path:
    """落**待标注清单** ``match/manual_pending.json``（段1 产物）。

    内容 = ``[{group_id, final_score, frames: [候选帧路径...]}]`` —— 供对话层 AI
    读出来逐条展示候选帧、问用户「这条是哪款 + 封面用哪张」。

    ⚠️ **只落一份清单，不落款号** —— 款号由段2 通过 ``--apply-labels`` 回填，
    用户与 AI 之间不需要任何中间标注文件。
    """
    items: list[dict[str, Any]] = []
    for group in groups:
        group_id = int(group["group_id"])
        video = recut_dir / f"group{group_id:02d}_素材.mp4"
        if not video.exists():
            video = recut_dir / f"group{group_id}_素材.mp4"
        frames: list[str] = []
        if video.exists():
            frames = [
                str(p) for p in _sample_candidate_frames(ws, video, group_id, count=frame_count)
            ]
        items.append(
            {
                "group_id": group_id,
                "final_score": group.get("final_score"),
                "frames": frames,
            }
        )

    out = recut_dir / MANUAL_PENDING_REL
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report.success(
        "match",
        "pending_list",
        f"待标注清单已落 {out}（{len(items)} 组 × {frame_count} 候选帧，供对话层问用户取款号）",
        path=str(out),
    )
    return out


def _to_manual_record(
    group: dict[str, Any],
    sku: str,
    *,
    cover_sec: float | None = None,
) -> dict[str, Any]:
    """manual 档的一条记录（与 llm 档**同结构**，下游代码不用分叉）。

    标注到款号 ⇒ ``status="confirmed"``；没标 ⇒ ``status="manual_pending"``。
    ⚠️ ``manual_pending`` **不参与同款去重**（款号还没定，去重会把不同款误并）——
    ``_dedup_by_sku`` 只认 ``confirmed``，逻辑天然复用。

    :param cover_sec: **人工挑定的封面帧秒数**（段2 填回）——
        对话层 AI 把「第几张候选帧」反查成秒数后传进来。
        ``None`` ⇒ 未指定（cover 侧据此报错交人工，**不自动挑帧**）。
    """
    if sku:
        assignment: dict[str, Any] = {"status": "confirmed", "sku": sku}
        confidence = "人工标注"
        reason = "人工标注款号（manual 档，零 LLM）"
    else:
        assignment = {"status": "manual_pending", "sku": ""}
        confidence = ""
        reason = "人工尚未标注款号，待补（不阻塞）"

    return {
        "group_id": int(group["group_id"]),
        "final_score": group.get("final_score"),
        "assignment": assignment,
        "confidence": confidence,
        "reason": reason,
        "video_description": "",
        "selected_frames": [],
        # ⚠️ manual 档 **cover_frame 恒为 None**（该字段已退役，仅 llm 档留作记录）。
        #    manual 档的封面帧 = 人在**成片**上挑定的秒数 ⇒ 走 cover_sec。
        "cover_frame": None,
        "cover_sec": cover_sec,
        "cover_desc": "",
        "no_match": False,
        "retried": False,
        # manual 档零 LLM ⇒ usage 为空
        "usage": None,
    }


def _run_llm(
    ws: Workspace,
    cfg: MatchConfig,
    report: ReportWriter,
    *,
    groups: list[dict[str, Any]],
    recut_dir: Path,
) -> StepOutcome:
    """**llm 档**：三合一视觉匹配（ADR-038 决策 1~5，原样保留）。"""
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
                frame_interval=cfg.frame_interval,
            )

            # ⚠️ **无匹配不再自动加密重跑**（ADR-038 决策 6）——
            # 失败直接交人工：重跑还是 LLM 猜、猜错还是错，且多烧一次 M4。
            # 「库内漏匹配 vs 真库外」的区分交人一眼判断。
            record = _to_record(group, result, retried=False)
            results.append(record)

            if result.no_match:
                out_of_library += 1
                report.warning(
                    "match",
                    label,
                    "库外（无匹配）—— 款号标「待确认」交人工",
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
                    {"sku": sku, "score": score} for sku, score in result.assignment.candidates
                ]
                report.warning(
                    "match",
                    label,
                    f"待确认：{len(cands)} 个候选（置信度 {result.confidence}）",
                    group_id=group_id,
                    candidates=cands,
                )
        except Exception as exc:  # 匹配失败不阻断主流程
            failed += 1
            report.warning("match", label, f"匹配失败（款号保持为空，不阻断）: {exc}")
            continue

    dedup = _build_dedup(ws, cfg, results)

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

    ⚠️ **先过滤硬淘汰组**（prompt-03-v2-wrapup 任务一）：verdict ∈
    ``{"❌ 故障", "❌ 孤组"}`` 的组**直接剔除**（sort 之前 filter），
    候选不足 ``top_n`` 时**也不硬取**硬淘汰组。
    ⚠️ **不过滤超时组** —— 超时已降级为展示字段 ``duration_over_n``，
    不再有淘汰 verdict，正常参与排序（密集超时组能排前，稀疏超时自然沉底）。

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

    hard_eliminated = {"❌ 故障", "❌ 孤组"}
    groups: list[dict[str, Any]] = []
    for row in scores:
        if not isinstance(row, dict) or "group_id" not in row:
            continue
        verdict = str(row.get("verdict", "") or "").strip()
        if verdict in hard_eliminated:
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
    frame_interval: float,
) -> Any:
    """调一次 LLM 拿三合一结果（款号 + 封面帧 + 画面语义）。

    :param frame_interval: 本次抽帧间隔 —— 必须与抽帧时一致，否则帧号 → 秒换算错。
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


def _to_record(group: dict[str, Any], result: Any, *, retried: bool = False) -> dict[str, Any]:
    """把匹配结果落成一条 JSON 记录。

    ⚠️ ``retried`` 恒为 ``False`` —— 加密重跑已随 ADR-038 决策 6 取消；
    字段保留仅为兼容既有结果文件的结构。
    """
    assignment = result.assignment
    if isinstance(assignment, Confirmed):
        assignment_out: dict[str, Any] = {"status": "confirmed", "sku": assignment.sku}
    elif result.no_match:
        # 库外（重跑后仍无匹配）⇒ 款号字段标「待确认」交人工
        assignment_out = {"status": "out_of_library", "sku": "待确认"}
    else:
        assignment_out = {
            "status": "needs_confirm",
            "candidates": [{"sku": sku, "score": score} for sku, score in assignment.candidates],
        }

    return {
        "group_id": int(group["group_id"]),
        "final_score": group.get("final_score"),
        "assignment": assignment_out,
        "confidence": result.confidence,
        "reason": result.reason,
        "video_description": result.video_description,
        "selected_frames": list(result.selected_frames),
        # ⚠️ **cover_frame 退役（任务九C）**：仅记录模型报的帧号（粗剪素材时间轴），
        # **不参与 cover 抽帧**；cover_sec 恒为 None（不再把粗剪帧号换算成秒）。
        "cover_frame": result.cover_frame,
        "cover_sec": None,
        "cover_desc": result.cover_desc,
        "no_match": result.no_match,
        "retried": retried,
        # ⚠️ **token 用量必须落盘**（ADR-016 2.0 修订决策 3）——
        # 上一轮只落 params 不落 usage ⇒ 成本对账只能靠估（重蹈 RES-021 覆辙）
        "usage": result.usage.to_dict() if result.usage is not None else None,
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


# ── 7 天发过款硬过滤（2026-12-20 用户定：发布历史新鲜度从 scoring 调权移到 match）──


def _parse_ledger_ts(raw: str) -> datetime | None:
    """解析账本时间串 → 业务时区 aware datetime；空串/脏格式 → ``None``。

    口径对齐 ``reconcile_upload._is_scheduled_in_future``：
    ``Z`` → ``+00:00``；naive（无时区）→ 按 ``+08:00`` 解释。
    """
    text = (raw or "").strip()
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=_BUSINESS_TZ)
    return when.astimezone(_BUSINESS_TZ)


def _load_recent_published_skus(
    ledger: Path | UploadLedger, now: datetime, days: int
) -> dict[str, str]:
    """读账本，返回 7 天曝光窗口内「发过 / 将发」的款 → ``{sku: 淘汰原因}``。

    判据（对每条 record，``style_code`` 命中即查；V1 单账号、不区分 account）：
    - ``status ∈ {SUCCEEDED, SUBMITTED_UNVERIFIED}`` 且 ``updated_at ∈ [now-days, now]``
      ⇒ 发过；
    - ``status == PENDING`` 且 ``scheduled_at ∈ [now, now+days]`` ⇒ 将发（预约中）；
    - ``FAILED`` / 其他 ⇒ 不算；时间戳空串/脏格式 ⇒ 跳过该条（不卡整批）。
    账本缺失/损坏 ⇒ 空 dict（首场无历史，零淘汰）。

    :param ledger: 账本路径（``ws.ledger / "upload.json"``）或已加载的 ``UploadLedger``
    :param now: 参照时间（naive 按 +08:00 解释）
    :param days: 曝光窗口天数（``cfg.recent_publish_days``；``<= 0`` 关闭过滤）
    """
    if days <= 0:
        return {}
    if isinstance(ledger, UploadLedger):
        book = ledger
    else:
        try:
            book = UploadLedger.load(ledger)
        except (OSError, json.JSONDecodeError, ValueError, KeyError, TypeError):
            return {}

    reference = now if now.tzinfo is not None else now.replace(tzinfo=_BUSINESS_TZ)
    reference = reference.astimezone(_BUSINESS_TZ)
    published_statuses = {UploadStatus.SUCCEEDED, UploadStatus.SUBMITTED_UNVERIFIED}

    out: dict[str, str] = {}
    for record in book.records:
        sku = (record.style_code or "").strip()
        if not sku or sku in out:
            continue
        if record.status in published_statuses:
            when = _parse_ledger_ts(record.updated_at)
            if when is not None and reference - timedelta(days=days) <= when <= reference:
                out[sku] = f"7 天内已发（{record.status.value}，updated_at={record.updated_at}）"
        elif record.status == UploadStatus.PENDING:
            when = _parse_ledger_ts(record.scheduled_at)
            if when is not None and reference <= when <= reference + timedelta(days=days):
                out[sku] = f"7 天内已发（预约中，scheduled_at={record.scheduled_at}）"
    return out


def _filter_recent_published(
    results: list[dict[str, Any]], recent_skus: dict[str, str]
) -> list[dict[str, Any]]:
    """把「7 天内发过/将发」的**已确认**款号淘汰 → dropped 条目列表。

    只查 ``assignment.status == "confirmed"`` —— ``out_of_library`` /
    ``needs_confirm`` / ``manual_pending`` 无确定款号，一律放行。
    """
    out: list[dict[str, Any]] = []
    if not recent_skus:
        return out
    for row in results:
        assignment = row.get("assignment", {})
        if assignment.get("status") != "confirmed":
            continue
        sku = str(assignment.get("sku", "") or "").strip()
        if not sku or sku not in recent_skus:
            continue
        out.append(
            {
                "group_id": int(row["group_id"]),
                "sku": sku,
                "reason": recent_skus[sku],
            }
        )
    return out


def _build_dedup(ws: Workspace, cfg: MatchConfig, results: list[dict[str, Any]]) -> dict[str, Any]:
    """同款去重 + 7 天发过款硬过滤 + ``keep_top_n`` 截断 → ``{kept, dropped}``。

    顺序：先剔「7 天内发过/将发」的已确认款 → 剩余做同款去重 →
    **出片候选集 = confirmed（去重后保留）∪ out_of_library**（库外组放行出片，
    B-5；``needs_confirm`` / ``manual_pending`` 不纳入），按 ``final_score``
    降序取前 ``cfg.keep_top_n``，超出也进 ``dropped``
    （``dedup_dropped_group_ids`` 只读 ``dropped[].group_id``，各类自动都跳过）。
    """
    recent = _load_recent_published_skus(
        ws.ledger / UPLOAD_LEDGER_NAME,
        datetime.now().astimezone(),
        cfg.recent_publish_days,
    )
    recent_dropped = _filter_recent_published(results, recent)
    recent_ids = {int(row["group_id"]) for row in recent_dropped}

    remaining = [row for row in results if int(row["group_id"]) not in recent_ids]
    dedup = _dedup_by_sku(remaining)
    dropped: list[dict[str, Any]] = [*dedup["dropped"], *recent_dropped]

    by_id = {int(row["group_id"]): row for row in results}

    def _score(gid: int) -> float:
        row = by_id.get(gid) or {}
        return float(row.get("final_score") or 0.0)

    # ⚠️ 截断候选集必须含库外组 —— ``_dedup_by_sku`` 的 kept 只含 confirmed，
    # 只用它截断会让 out_of_library 组绕过 keep_top_n 上限（2026-12-20 修）。
    out_of_library_ids = [
        int(row["group_id"])
        for row in remaining
        if (row.get("assignment") or {}).get("status") == "out_of_library"
    ]
    candidates = [*(int(gid) for gid in dedup["kept"]), *out_of_library_ids]
    kept = sorted(candidates, key=_score, reverse=True)
    limit = cfg.keep_top_n
    if limit > 0 and len(kept) > limit:
        for gid in kept[limit:]:
            row = by_id.get(gid) or {}
            sku = str((row.get("assignment") or {}).get("sku", "") or "")
            dropped.append(
                {
                    "group_id": gid,
                    "sku": sku,
                    "reason": f"超出出片上限（keep_top_n={limit}）",
                }
            )
        kept = kept[:limit]

    return {"kept": sorted(kept), "dropped": dropped}


# ── 落盘 ────────────────────────────────────────────────────────────────


def _write_result(
    recut_dir: Path,
    results: list[dict[str, Any]],
    *,
    dedup: dict[str, Any],
    cfg: MatchConfig,
    session_id: str,
    labels_source: str = "",
) -> Path:
    """落匹配结果（选片目录内 ``match/match_result.json``）。"""
    # 汇总 token 用量（成本对账用）—— manual 档恒为 0
    totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    for row in results:
        usage = row.get("usage")
        if not isinstance(usage, dict):
            continue
        for key in totals:
            totals[key] += int(usage.get(key, 0) or 0)

    payload = {
        "generated_at": datetime.now(UTC).astimezone().isoformat(timespec="seconds"),
        "session": session_id,
        "model": cfg.model,
        "params": {
            "mode": cfg.mode,
            # 款号来源标记：manual 档「pending」= 段1 出清单待标注；
            # 「interactive」= 段2 交互补标已回填。llm 档为空。
            "labels_source": labels_source,
            "top_n": cfg.top_n,
            "recent_publish_days": cfg.recent_publish_days,
            "keep_top_n": cfg.keep_top_n,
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
        "usage_total": totals,
    }
    out = recut_dir / MATCH_REL
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def _cleanup(tmp_root: Path) -> None:
    """清理匹配临时文件（**任何 mode 都不留残留**）。"""
    import shutil

    if tmp_root.exists():
        shutil.rmtree(tmp_root, ignore_errors=True)
