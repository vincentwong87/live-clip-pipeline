"""成片/待审目录的机械校验（spec 环节 4 的可机械检查部分）。

spec §3.3 环节 4 的判据：
- 硬失败：元数据缺失（**来源回放 ID**）；同名已存在但内容不同
- 警告：**款号为空（匹配未落地）**；文案为空；疑似含绝对化用语
- 判据：目录内每条成片都有同名元数据文件；已审核过的条目未被重跑改动

⚠️ **款号为空是警告不是硬失败**（用户 2026-12-09 定，见本轮 Step 2）：
款号靠匹配落地，匹配未落地时款号为空是**已知状态**不是错误
（与 spec §3.3 环节 2「匹配关闭或整体失败时款号为空不算失败」/ ADR-007 一致）。
**来源回放 ID 仍保持硬失败** —— 那是自己能填的，填不上才是真问题。
⚠️ **这是改动既有判据**：spec §3.3 环节 4 表格与 §2.2 环节 4 表述**尚未同步**，
须由 **01 会话**补齐（⚠️ **本轮禁止改 spec**）。

**TODO（未决项台账 `docs/README.md`）**：
- **P-7a 已由本轮消解** —— 测试断言固化旧硬拒绝行为的问题，随 D-2 改造同步为新口径。
- 需新增未决项：**环节 4 款号判据降级**（spec §3.3 环节 4 表格 + §2.2 环节 4 表述两处待同步）。

「槽位齐备可机械检查，不靠人眼」（spec §3.3 环节 3）—— 本模块承担这个职责。

**审核结论单独落盘**（spec §4.1 新增红线）：人的判断（通过/驳回）不可再生，
必须 append-only，目录被误删或重跑覆盖也不能丢。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from liveclip.core.hashing import file_sha256
from liveclip.core.meta import MediaMeta, media_meta_path, read_media_meta

__all__ = [
    "ABSOLUTE_WORD_PATTERNS",
    "AuditIssue",
    "AuditResult",
    "MediaMeta",
    "ReviewDecision",
    "ReviewLog",
    "audit_directory",
    "file_sha256",
]

#: 疑似绝对化用语（spec §3.3 环节 4 警告项）。命中只记警告，不阻断。
ABSOLUTE_WORD_PATTERNS: tuple[tuple[str, str], ...] = (
    ("国家级", "绝对化用语"),
    ("世界级", "绝对化用语"),
    ("顶级", "绝对化用语"),
    ("最佳", "绝对化用语"),
    ("第一品牌", "绝对化用语"),
    ("100%有效", "绝对化用语"),
    ("永久", "绝对化用语"),
    ("根治", "绝对化用语"),
)

_ABSOLUTE_RE = re.compile(
    "|".join(re.escape(word) for word, _ in ABSOLUTE_WORD_PATTERNS),
)


@dataclass(frozen=True, slots=True)
class ReviewDecision:
    """一条人工审核结论。

    :param style_code: 款号
    :param clip_sha256: 成片文件 hash —— 幂等键（spec §3.5）
    :param approved: 是否通过
    :param note: 备注
    :param decided_at: 决策时间（ISO 8601）
    :param corrects: **更正指向** —— 本条更正的是哪条旧结论（``decided_at`` + hash）。
        空串 = 这是一条**原始**结论，不是更正。

    ⚠️ **更正记录不改写旧记录**（spec §3.5「人工产物不得被重跑改写」）：
    记错时**追加**一条带 ``corrects`` 的新记录，旧记录一个字节都不动。
    """

    style_code: str
    clip_sha256: str
    approved: bool
    note: str = ""
    decided_at: str = ""
    corrects: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "clip_sha256": self.clip_sha256,
            "approved": self.approved,
            "note": self.note,
            "decided_at": self.decided_at,
            "corrects": self.corrects,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ReviewDecision:
        return cls(
            style_code=str(payload["style_code"]),
            clip_sha256=str(payload["clip_sha256"]),
            approved=bool(payload["approved"]),
            note=str(payload.get("note", "")),
            decided_at=str(payload.get("decided_at", "")),
            corrects=str(payload.get("corrects", "")),
        )


@dataclass(slots=True)
class ReviewLog:
    """append-only 的审核结论日志。

    关键性质：**已存在的结论不得改写**（spec §3.5）。记错时**追加一条
    带 ``corrects`` 的更正记录**，旧记录一个字节都不动（spec §2.7：
    「不修改已有记录，append 一条更正记录」）。

    ⚠️ **D-4 修正（2026-12-09）**：早期实现同键已存在就**拒绝写入**，
    保留最早那条 —— 那让「记错走 append 更正」根本走不通。本版改为
    同键**照常追加**，由 ``corrects`` 字段表达更正关系。

    刻意不用 frozen —— append 语义本身就是「追加后状态变化」。
    """

    decisions: tuple[ReviewDecision, ...] = field(default_factory=tuple)
    #: 已落盘的条数 —— ``save`` 只写 ``decisions[persisted_count:]``，
    #: 保证**只追加新记录，不重写旧记录**（spec §3.5）。
    persisted_count: int = 0

    def append(self, decision: ReviewDecision) -> bool:
        """追加一条结论。

        **同键已存在时不拒绝** —— 照常追加（可能是更正，也可能是重复登记）。
        更正关系由 ``decision.corrects`` 表达。

        :return: True = **首次**记录该键；False = 同键已有记录（本次为更正/重复）。
        """
        is_first = not self.has(
            decision.style_code, decision.clip_sha256, before=len(self.decisions)
        )
        self.decisions = (*self.decisions, decision)
        return is_first

    def has(self, style_code: str, clip_sha256: str, *, before: int | None = None) -> bool:
        """是否已有同键结论。

        :param before: 只看前 ``before`` 条（用于 append 前判断「是否首次」）。
            None = 看全部。
        """
        decisions = self.decisions if before is None else self.decisions[:before]
        return any(
            d.style_code == style_code and d.clip_sha256 == clip_sha256 for d in decisions
        )

    def get(self, style_code: str, clip_sha256: str) -> ReviewDecision | None:
        """取**最新一条**同键结论。

        ⚠️ **返回最新不是最早** —— 更正记录是后追加的，它才是当前有效结论
        （spec §2.7「记错走 append 更正」）。
        """
        found: ReviewDecision | None = None
        for d in self.decisions:
            if d.style_code == style_code and d.clip_sha256 == clip_sha256:
                found = d
        return found

    def latest(self, style_code: str, clip_sha256: str) -> ReviewDecision | None:
        """``get`` 的别名 —— 显式表达「最新」语义，避免调用方误读成「最早」。"""
        return self.get(style_code, clip_sha256)

    def corrections(self, style_code: str, clip_sha256: str) -> tuple[ReviewDecision, ...]:
        """某键的全部更正记录（按落盘顺序）。"""
        return tuple(
            d
            for d in self.decisions
            if d.style_code == style_code
            and d.clip_sha256 == clip_sha256
            and d.corrects
        )

    def to_dict(self) -> dict[str, object]:
        return {"decisions": [d.to_dict() for d in self.decisions]}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ReviewLog:
        rows: list[Any] = list(payload.get("decisions", []) or [])
        return cls(decisions=tuple(ReviewDecision.from_dict(r) for r in rows))

    @classmethod
    def load(cls, path: Path) -> ReviewLog:
        """从 JSONL 读取审核日志；文件不存在返回空日志。"""
        if not path.exists():
            return cls()
        decisions: list[ReviewDecision] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            decisions.append(ReviewDecision.from_dict(json.loads(line)))
        return cls(decisions=tuple(decisions), persisted_count=len(decisions))

    def save(self, path: Path) -> Path:
        """以 JSONL 追加模式写入（append-only）。

        ⚠️ **只追加本次新增的记录**（``decisions[persisted_count:]``）——
        不能把整份日志重写一遍（重写 = 「人工产物被重跑改写」，
        违反 spec §3.5「人工产物不得被重跑改写」）。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for d in self.decisions[self.persisted_count :]:
                fh.write(json.dumps(d.to_dict(), ensure_ascii=False) + "\n")
        self.persisted_count = len(self.decisions)
        return path


@dataclass(frozen=True, slots=True)
class AuditIssue:
    """一条校验问题。

    :param severity: ``hard`` / ``warning``
    :param target: 款号或文件名
    :param message: 描述
    """

    severity: str
    target: str
    message: str

    @property
    def is_hard(self) -> bool:
        return self.severity == "hard"


@dataclass(frozen=True, slots=True)
class AuditResult:
    """目录校验结果。"""

    issues: tuple[AuditIssue, ...] = field(default_factory=tuple)
    checked: int = 0

    @property
    def hard_failures(self) -> tuple[AuditIssue, ...]:
        return tuple(i for i in self.issues if i.is_hard)

    @property
    def warnings(self) -> tuple[AuditIssue, ...]:
        return tuple(i for i in self.issues if not i.is_hard)

    @property
    def ok(self) -> bool:
        """无硬失败即通过（警告不阻断，但必须出现在报告里）。"""
        return not self.hard_failures


def _meta_path(clip_path: Path) -> Path:
    """同名元数据文件路径：``a.mp4`` → ``a.json``。"""
    return media_meta_path(clip_path)


def _load_meta(path: Path) -> MediaMeta | None:
    return read_media_meta(path)


def audit_directory(
    directory: Path,
    *,
    review_log: ReviewLog | None = None,
    media_suffixes: Sequence[str] = (".mp4", ".mov"),
) -> AuditResult:
    """校验待审目录。

    :param directory: 待审目录
    :param review_log: 已有的审核结论日志。传入后会检查「已审核条目未被重跑改动」。
    :param media_suffixes: 视为成片的扩展名
    """
    issues: list[AuditIssue] = []
    if not directory.exists():
        return AuditResult(
            issues=(AuditIssue("hard", str(directory), "待审目录不存在"),),
            checked=0,
        )

    clips = sorted(
        p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in media_suffixes
    )

    for clip in clips:
        meta_path = _meta_path(clip)
        if not meta_path.exists():
            issues.append(AuditIssue("hard", clip.name, "缺少同名元数据文件"))
            continue

        meta = _load_meta(meta_path)
        if meta is None:
            issues.append(AuditIssue("hard", clip.name, f"元数据文件无法解析: {meta_path.name}"))
            continue

        if not meta.style_code:
            # ⚠️ **警告不是硬失败**（用户 2026-12-09 定，见本轮 Step 2）：
            # 款号靠匹配落地，未落地是**已知状态**不是错误。
            # 与 spec §3.3 环节 2「匹配关闭或整体失败时款号为空不算失败」/ ADR-007 一致。
            issues.append(
                AuditIssue("warning", clip.name, "款号为空（匹配未落地），审核时需人工补")
            )
        if not meta.replay_id:
            # ⚠️ **保持硬失败** —— 来源回放 ID 是自己能填的，填不上才是真问题。
            issues.append(AuditIssue("hard", clip.name, "元数据缺少来源回放 ID"))

        if not meta.title.strip():
            issues.append(AuditIssue("warning", clip.name, "文案（标题）为空"))

        text = " ".join([meta.title, meta.description, *meta.hashtags])
        hit = _ABSOLUTE_RE.search(text)
        if hit:
            issues.append(AuditIssue("warning", clip.name, f"疑似含绝对化用语: {hit.group(0)}"))

        if review_log is not None and meta.style_code:
            digest = file_sha256(clip)
            existing = review_log.get(meta.style_code, digest)
            if existing is None:
                # 成片变了但旧结论还在：旧结论对应的是另一个 hash，不会误判为「被改动」。
                # 这里仅提示：该款号已有历史结论但 hash 不同，属于重跑产生新版本。
                for decision in review_log.decisions:
                    if decision.style_code == meta.style_code:
                        issues.append(
                            AuditIssue(
                                "warning",
                                clip.name,
                                f"款 {meta.style_code} 存在历史审核结论，但成片 hash 已变化"
                                "（新版本，不覆盖旧结论）",
                            )
                        )
                        break

    return AuditResult(issues=tuple(issues), checked=len(clips))


def merge_issue_entries(
    issues: Iterable[AuditIssue],
    *,
    stage: str,
) -> list[dict[str, object]]:
    """把校验问题转成报告条目字典。"""
    return [
        {
            "stage": stage,
            "severity": "hard_failure" if i.is_hard else "warning",
            "target": i.target,
            "message": i.message,
        }
        for i in issues
    ]
