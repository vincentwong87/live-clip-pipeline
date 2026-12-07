"""成片/待审目录的机械校验（spec 环节 4 的可机械检查部分）。

spec §3.3 环节 4 的判据：
- 硬失败：元数据缺失（款号 / 文案 / 来源回放 ID）；同名已存在但内容不同
- 警告：文案为空；疑似含绝对化用语
- 判据：目录内每条成片都有同名元数据文件；已审核过的条目未被重跑改动

「槽位齐备可机械检查，不靠人眼」（spec §3.3 环节 3）—— 本模块承担这个职责。

**审核结论单独落盘**（spec §4.1 新增红线）：人的判断（通过/驳回）不可再生，
必须 append-only，目录被误删或重跑覆盖也不能丢。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any
from pathlib import Path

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
class MediaMeta:
    """一条成片的同名元数据文件内容。

    :param style_code: 款号
    :param replay_id: 来源回放 ID
    :param title: 标题文案，可为空（空 → 警告）
    :param description: 描述文案
    :param hashtags: 话题标签
    :param duration_seconds: 成片时长
    :param template_version: 模板版本（幂等键的一部分）
    :param product_id: 挂车商品 ID，可为空
    """

    style_code: str
    replay_id: str
    title: str = ""
    description: str = ""
    hashtags: tuple[str, ...] = ()
    duration_seconds: float = 0.0
    template_version: str = ""
    product_id: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "replay_id": self.replay_id,
            "title": self.title,
            "description": self.description,
            "hashtags": list(self.hashtags),
            "duration_seconds": round(self.duration_seconds, 3),
            "template_version": self.template_version,
            "product_id": self.product_id,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> MediaMeta:
        return cls(
            style_code=str(payload.get("style_code", "")),
            replay_id=str(payload.get("replay_id", "")),
            title=str(payload.get("title", "")),
            description=str(payload.get("description", "")),
            hashtags=tuple(str(t) for t in (payload.get("hashtags", []) or [])),
            duration_seconds=float(payload.get("duration_seconds", 0.0) or 0.0),
            template_version=str(payload.get("template_version", "")),
            product_id=str(payload.get("product_id", "")),
        )


@dataclass(frozen=True, slots=True)
class ReviewDecision:
    """一条人工审核结论。

    :param style_code: 款号
    :param clip_sha256: 成片文件 hash —— 幂等键（spec §3.5）
    :param approved: 是否通过
    :param note: 备注
    :param decided_at: 决策时间（ISO 8601）
    """

    style_code: str
    clip_sha256: str
    approved: bool
    note: str = ""
    decided_at: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "clip_sha256": self.clip_sha256,
            "approved": self.approved,
            "note": self.note,
            "decided_at": self.decided_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ReviewDecision:
        return cls(
            style_code=str(payload["style_code"]),
            clip_sha256=str(payload["clip_sha256"]),
            approved=bool(payload["approved"]),
            note=str(payload.get("note", "")),
            decided_at=str(payload.get("decided_at", "")),
        )


@dataclass(slots=True)
class ReviewLog:
    """append-only 的审核结论日志。

    关键性质：**已存在的结论不得改写**（spec §3.5）。相同幂等键
    （款号 + 成片 hash）重复写入时保留最早那条，不覆盖。

    刻意不用 frozen —— append 语义本身就是「追加后状态变化」。
    """

    decisions: tuple[ReviewDecision, ...] = field(default_factory=tuple)

    def append(self, decision: ReviewDecision) -> bool:
        """追加一条结论。

        :return: True 表示新增；False 表示已存在同键结论（未写入）。
        """
        if self.has(decision.style_code, decision.clip_sha256):
            return False
        self.decisions = (*self.decisions, decision)
        return True

    def has(self, style_code: str, clip_sha256: str) -> bool:
        return any(
            d.style_code == style_code and d.clip_sha256 == clip_sha256 for d in self.decisions
        )

    def get(self, style_code: str, clip_sha256: str) -> ReviewDecision | None:
        for d in self.decisions:
            if d.style_code == style_code and d.clip_sha256 == clip_sha256:
                return d
        return None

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
        return cls(decisions=tuple(decisions))

    def save(self, path: Path) -> Path:
        """以 JSONL 追加模式写入（append-only）。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for d in self.decisions:
                fh.write(json.dumps(d.to_dict(), ensure_ascii=False) + "\n")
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


def file_sha256(path: Path, *, chunk_size: int = 1 << 20) -> str:
    """计算文件 sha256。

    幂等键用（成片 hash + 账号），所以 hash 必须稳定且与文件路径无关。
    """
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _meta_path(clip_path: Path) -> Path:
    """同名元数据文件路径：``a.mp4`` → ``a.json``。"""
    return clip_path.with_suffix(".json")


def _load_meta(path: Path) -> MediaMeta | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return MediaMeta.from_dict(payload)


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
            issues.append(AuditIssue("hard", clip.name, "元数据缺少款号"))
        if not meta.replay_id:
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
