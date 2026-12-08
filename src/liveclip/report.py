"""运行报告（spec §2.1 交付定义之一：「一份运行报告」）。

报告必须**显式列出全部成功/警告/失败条目** —— spec §3.2 明确：
「局部失败不阻断全局」是取舍，代价是失败可能悄悄沉在目录里，
所以报告不能只报「完成」。

这是纯数据模块，不写文件、不调模型。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

__all__ = [
    "ReportEntry",
    "ReportWriter",
    "RunReport",
    "Severity",
]


class Severity(StrEnum):
    """条目严重级别，对应 spec §3.2 的失败分级。"""

    SUCCESS = "success"
    WARNING = "warning"
    LOCAL_FAILURE = "local_failure"
    HARD_FAILURE = "hard_failure"


@dataclass(frozen=True, slots=True)
class ReportEntry:
    """报告里的一条记录。

    :param stage: 环节名，如 ``download`` / ``segment`` / ``compress`` / ``publish``
    :param severity: 严重级别
    :param target: 关联对象（款号 / 回放 ID / 文件名）
    :param message: 人可读描述
    :param detail: 结构化补充信息，可为空
    """

    stage: str
    severity: Severity
    target: str
    message: str
    detail: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["severity"] = self.severity.value
        return payload


@dataclass(frozen=True, slots=True)
class RunReport:
    """一次运行的完整报告。

    :param run_id: 运行 ID
    :param stage: 本次运行覆盖的环节
    :param entries: 全部条目
    :param environment: 环境信息（ffmpeg 版本、Python 版本等）
    :param workspace_id: 租户标识（ADR-003 决策 3 挂载点 2）。
        **结构预留，不是功能** —— V1 恒为 ``default``，不做任何校验。
        存在的意义是：将来加租户维度时，**历史报告不用回填**
    """

    run_id: str
    stage: str
    entries: tuple[ReportEntry, ...] = field(default_factory=tuple)
    environment: dict[str, str] = field(default_factory=dict)
    workspace_id: str = "default"

    def by_severity(self, severity: Severity) -> tuple[ReportEntry, ...]:
        """筛选某个级别的条目。"""
        return tuple(e for e in self.entries if e.severity is severity)

    @property
    def failed_count(self) -> int:
        """局部失败 + 硬失败的条目数。"""
        return len(self.by_severity(Severity.LOCAL_FAILURE)) + len(
            self.by_severity(Severity.HARD_FAILURE)
        )

    @property
    def warning_count(self) -> int:
        return len(self.by_severity(Severity.WARNING))

    @property
    def success_count(self) -> int:
        return len(self.by_severity(Severity.SUCCESS))

    @property
    def has_hard_failure(self) -> bool:
        """是否存在硬失败 —— 决定本次运行是否判定为技术失败。"""
        return bool(self.by_severity(Severity.HARD_FAILURE))

    def to_dict(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "stage": self.stage,
            "workspace_id": self.workspace_id,
            "environment": dict(self.environment),
            "summary": {
                "success": self.success_count,
                "warning": self.warning_count,
                "local_failure": len(self.by_severity(Severity.LOCAL_FAILURE)),
                "hard_failure": len(self.by_severity(Severity.HARD_FAILURE)),
            },
            "entries": [e.to_dict() for e in self.entries],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent) + "\n"


class ReportWriter:
    """增量收集条目，最终落盘。

    刻意不在收集阶段写文件：整场运行的报告要一次性包含全部条目，
    半途落盘会让人误以为报告已完整。
    """

    def __init__(self, run_id: str, stage: str, *, workspace_id: str = "default") -> None:
        self._run_id = run_id
        self._stage = stage
        self._workspace_id = workspace_id
        self._entries: list[ReportEntry] = []
        self._environment: dict[str, str] = {}

    def set_environment(self, **kwargs: object) -> None:
        """记录环境信息（键值均转成字符串）。"""
        self._environment.update({k: str(v) for k, v in kwargs.items()})

    def add(
        self,
        stage: str,
        severity: Severity,
        target: str,
        message: str,
        **detail: object,
    ) -> ReportEntry:
        """追加一条记录，返回该条目。"""
        entry = ReportEntry(
            stage=stage,
            severity=severity,
            target=target,
            message=message,
            detail=dict(detail),
        )
        self._entries.append(entry)
        return entry

    def success(self, stage: str, target: str, message: str, **detail: object) -> ReportEntry:
        return self.add(stage, Severity.SUCCESS, target, message, **detail)

    def warning(self, stage: str, target: str, message: str, **detail: object) -> ReportEntry:
        return self.add(stage, Severity.WARNING, target, message, **detail)

    def local_failure(self, stage: str, target: str, message: str, **detail: object) -> ReportEntry:
        return self.add(stage, Severity.LOCAL_FAILURE, target, message, **detail)

    def hard_failure(self, stage: str, target: str, message: str, **detail: object) -> ReportEntry:
        return self.add(stage, Severity.HARD_FAILURE, target, message, **detail)

    def extend(self, entries: Iterable[ReportEntry]) -> None:
        """批量追加条目（用于把子环节的条目并进总报告）。"""
        self._entries.extend(entries)

    def build(self) -> RunReport:
        """冻结成 :class:`RunReport`。"""
        return RunReport(
            run_id=self._run_id,
            stage=self._stage,
            entries=tuple(self._entries),
            environment=dict(self._environment),
            workspace_id=self._workspace_id,
        )

    def write(self, path: Path) -> Path:
        """把报告写成 JSON 文件，返回写入路径。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.build().to_json(), encoding="utf-8")
        return path


def entries_from_dicts(rows: Sequence[dict[str, Any]]) -> tuple[ReportEntry, ...]:
    """从字典还原条目（用于读回历史报告做对账）。"""
    out: list[ReportEntry] = []
    for row in rows:
        out.append(
            ReportEntry(
                stage=str(row["stage"]),
                severity=Severity(str(row["severity"])),
                target=str(row["target"]),
                message=str(row["message"]),
                detail=dict(row.get("detail", {}) or {}),
            )
        )
    return tuple(out)
