"""步骤：中间产出清理（出片完成即删）。

**为什么需要**（ADR-035 决策 4）：帧级信号 ``frame_signals.json`` 是
**中间态** —— 一场 67 分钟视频的逐帧原值约 4 千帧，几百 KB。
它只在「prescreen → entrypoint」之间有用，出片完成后就该清掉
（空间换时间的代价，ADR-035 代价表已认）。

**清理纪律**（ADR-035「最可能错的地方」2）：
清理必须与「出片完成」绑定，**不靠人记** ⇒ 本步骤挂在 run_batch 的
``package``（出片）之后自动跑。

⚠️ **只在真出片后清** —— ``_packaged/`` 里没有成片时（package 默认是
dry-run，不产成片）**不清理**：否则 dry-run 一次就把帧级信号删了，
下次跑 entrypoint 又得重扫一遍全场。

**删除目标走配置**（``config.toml`` 的 ``[steps.cleanup] targets``）——
白名单式，不扫目录（避免「顺手删了交付物」）。

⚠️ **与 ``scripts/archive_session.py`` 的分工**：
后者是**整场归档/清除**（场次结束时跑），管 ``segments/`` 整个目录；
本步骤是**场次中途的细粒度清理**（出片后立刻删单个文件）。
两者不冲突 —— 后者的白名单已含 ``segments/``。
"""

from __future__ import annotations

import shutil
from pathlib import Path

from liveclip.core.config import CleanupConfig
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace

__all__ = ["PACKAGED_DIR_NAME", "run"]

#: 成片目录名（在 ``clips/`` 下）—— 判「出片完成」的依据
PACKAGED_DIR_NAME = "_packaged"


def run(
    ws: Workspace,
    cfg: CleanupConfig,
    report: ReportWriter,
) -> StepOutcome:
    """清理中间产出。

    :param ws: 落盘根
    :param cfg: 本步骤配置（开关 + 删除目标白名单）
    :param report: 报告写入器
    """
    if not cfg.enabled:
        report.warning("cleanup", "disabled", "清理已关闭（cleanup.enabled=false），跳过")
        return StepOutcome(
            status="ok",
            exit_code=0,
            message="清理已关闭，跳过（cleanup.enabled=false）",
        )

    # ── 只在真出片后清 ────────────────────────────────────────────────
    packaged = ws.clips / PACKAGED_DIR_NAME
    produced = packaged.exists() and any(packaged.iterdir())
    if not produced:
        report.warning(
            "cleanup",
            "packaged",
            f"{PACKAGED_DIR_NAME}/ 里没有成片（package 是 dry-run？）—— 本次不清理",
        )
        return StepOutcome(
            status="ok",
            exit_code=0,
            message=f"{PACKAGED_DIR_NAME}/ 无成片，未清理中间产出",
        )

    removed: list[str] = []
    for relative in cfg.targets:
        target = _resolve(ws, relative)
        if target is None:
            report.warning("cleanup", relative, "目标路径越出本场次目录 —— 跳过")
            continue
        if not target.exists():
            continue
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        except OSError as exc:
            report.local_failure("cleanup", relative, f"删除失败（不影响出片结果）：{exc}")
            continue
        removed.append(relative)
        report.success("cleanup", relative, "中间产出已删（出片完成）")

    return StepOutcome(
        status="ok",
        exit_code=0,
        message=f"清理 {len(removed)} 项中间产出" + (f"：{'、'.join(removed)}" if removed else ""),
    )


def _resolve(ws: Workspace, relative: str) -> Path | None:
    """把相对路径解析成场次内的绝对路径。

    ⚠️ **不许越出场次目录** —— 配错一个 ``../`` 就可能删掉别的东西。
    """
    candidate = (ws.session_dir / relative).resolve()
    session_dir = ws.session_dir.resolve()
    if not candidate.is_relative_to(session_dir):
        return None
    return candidate
