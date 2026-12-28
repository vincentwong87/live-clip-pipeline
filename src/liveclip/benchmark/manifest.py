"""benchmark manifest —— append-only 版本化评测集清单（ADR-051 决策 2）。

**这是「固定的尺」的清单**：新增场次 = 新版本，旧版本文件**不可变**
（旧报告绑定旧版本、可复现）。每次 ``add_version`` 只向 ``versions[]`` 追加一条，
前面已有版本原样保留。

落点：``<root>/benchmark/manifest.json``（``root`` 即 ``data/``）。

```json
{
  "versions": [
    {
      "version": "v1",
      "created_at": "2026-12-27T15:00:00+08:00",
      "note": "2 场起步",
      "sessions": [
        {
          "session_id": "7716544547778398996",
          "source": "data/sessions/7716544547778398996",
          "recut": "data/recut/7716544547778398996",
          "gold": "data/benchmark/v1/gold/7716544547778398996/",
          "style": "dense"
        }
      ]
    }
  ]
}
```
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

__all__ = [
    "BENCHMARK_DIR_REL",
    "MANIFEST_NAME",
    "Manifest",
    "ManifestError",
    "SessionEntry",
    "VersionEntry",
    "add_version",
    "find_version_for_session",
    "load_manifest",
    "manifest_path",
    "version_dir_path",
]

#: benchmark 目录名（相对 data 根，ADR-051 决策 1）
BENCHMARK_DIR_REL = "benchmark"
#: manifest 文件名
MANIFEST_NAME = "manifest.json"

_BUSINESS_TZ = timezone(timedelta(hours=8))
_VERSION_RE = re.compile(r"^v(\d+)$")


class ManifestError(ValueError):
    """manifest 读写 / 校验失败。"""


@dataclass(frozen=True, slots=True)
class SessionEntry:
    """版本清单里的一条场次记录。

    :param session_id: 场次 ID
    :param source: 素材/过程目录（``data/sessions/<id>``）
    :param recut: 选片产物目录（``data/recut/<id>``）
    :param gold: 该版本下本场 gold 目录（``data/benchmark/<version>/gold/<id>/``）
    :param style: 剪辑风格（ADR-054 决策 3：style 一等公民，diff 仅同风格可比）；
        旧版本 manifest 无此字段 ⇒ ``None``
    :param snapshot: 输入快照目录（ADR-055；``data/benchmark/<version>/snapshot/<id>/``）；
        旧版本 manifest 无此字段 ⇒ ``None``
    """

    session_id: str
    source: str
    recut: str
    gold: str
    style: str | None = None
    snapshot: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "source": self.source,
            "recut": self.recut,
            "gold": self.gold,
            "style": self.style,
            "snapshot": self.snapshot,
        }


@dataclass(frozen=True, slots=True)
class VersionEntry:
    """一个 benchmark 版本（append-only，旧版本不改）。"""

    version: str
    created_at: str
    note: str
    sessions: tuple[SessionEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "created_at": self.created_at,
            "note": self.note,
            "sessions": [s.to_dict() for s in self.sessions],
        }


@dataclass(frozen=True, slots=True)
class Manifest:
    """整份 manifest（``versions`` 按创建顺序递增）。"""

    versions: tuple[VersionEntry, ...] = ()

    def get(self, version: str) -> VersionEntry | None:
        for v in self.versions:
            if v.version == version:
                return v
        return None

    def latest(self) -> VersionEntry | None:
        return self.versions[-1] if self.versions else None

    def next_version(self) -> str:
        """下一个版本号（``v<max+1>``；空清单 ⇒ ``v1``）。"""
        nums = [
            int(m.group(1))
            for v in self.versions
            if (m := _VERSION_RE.match(v.version)) is not None
        ]
        return f"v{max(nums) + 1 if nums else 1}"

    def to_dict(self) -> dict[str, Any]:
        return {"versions": [v.to_dict() for v in self.versions]}


def manifest_path(root: Path) -> Path:
    """manifest 路径：``<root>/benchmark/manifest.json``。"""
    return root / BENCHMARK_DIR_REL / MANIFEST_NAME


def version_dir_path(root: Path, version: str) -> Path:
    """版本目录：``<root>/benchmark/<version>/``。"""
    return root / BENCHMARK_DIR_REL / version


def _parse_manifest(payload: Any, path: Path) -> Manifest:
    if not isinstance(payload, dict):
        raise ManifestError(f"manifest 根节点必须是对象：{path}")
    raw_versions = payload.get("versions")
    if not isinstance(raw_versions, list):
        raise ManifestError(f"manifest 缺 versions 数组：{path}")
    versions: list[VersionEntry] = []
    for raw in raw_versions:
        if not isinstance(raw, dict):
            raise ManifestError(f"manifest versions[] 条目必须是对象：{path}")
        version = raw.get("version")
        if not isinstance(version, str) or not _VERSION_RE.match(version):
            raise ManifestError(f"manifest 版本号非法（应形如 v1）：{version!r}（{path}）")
        created_at = raw.get("created_at")
        note = raw.get("note")
        raw_sessions = raw.get("sessions")
        if not isinstance(created_at, str) or not isinstance(note, str):
            raise ManifestError(f"manifest 版本 {version} 缺 created_at / note：{path}")
        if not isinstance(raw_sessions, list):
            raise ManifestError(f"manifest 版本 {version} 缺 sessions 数组：{path}")
        sessions: list[SessionEntry] = []
        for rs in raw_sessions:
            if not isinstance(rs, dict):
                raise ManifestError(f"manifest 版本 {version} 的 sessions[] 条目必须是对象：{path}")
            fields: dict[str, str] = {}
            for key in ("session_id", "source", "recut", "gold"):
                val = rs.get(key)
                if not isinstance(val, str) or not val:
                    raise ManifestError(f"manifest 版本 {version} 的 session 缺 {key}：{path}")
                fields[key] = val
            style = rs.get("style")
            if style is not None and not isinstance(style, str):
                raise ManifestError(
                    f"manifest 版本 {version} 的 session style 必须是字符串或 null：{path}"
                )
            snapshot = rs.get("snapshot")
            if snapshot is not None and not isinstance(snapshot, str):
                raise ManifestError(
                    f"manifest 版本 {version} 的 session snapshot 必须是字符串或 null：{path}"
                )
            sessions.append(
                SessionEntry(**fields, style=style or None, snapshot=snapshot or None)
            )
        versions.append(
            VersionEntry(
                version=version,
                created_at=created_at,
                note=note,
                sessions=tuple(sessions),
            )
        )
    return Manifest(versions=tuple(versions))


def load_manifest(root: Path) -> Manifest:
    """读 ``<root>/benchmark/manifest.json``；**缺失 → 空 Manifest**。

    :raises ManifestError: 文件损坏 / 结构非法（不静默当空覆盖）
    """
    path = manifest_path(root)
    if not path.exists():
        return Manifest()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"manifest 读取失败（{path}）：{exc}") from exc
    return _parse_manifest(payload, path)


def _write_manifest(root: Path, manifest: Manifest) -> None:
    path = manifest_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def add_version(
    root: Path,
    session_ids: list[str],
    note: str,
    *,
    style: str = "dense",
) -> str:
    """append 一个新版本（旧版本原样保留），返回新版本号（``v1``/``v2``…）。

    :param root: data 根目录（如 ``data``）
    :param session_ids: 本版本纳入的场次 ID 列表（**非空**；重复项去重保序）
    :param note: 版本说明
    :param style: 剪辑风格（ADR-054 决策 3；默认 ``dense``）
    :raises ManifestError: 场次为空 / 场次目录不存在 / manifest 损坏
    """
    ids: list[str] = []
    for raw in session_ids:
        sid = raw.strip()
        if sid and sid not in ids:
            ids.append(sid)
    if not ids:
        raise ManifestError("至少需要一个场次（--session）")

    for sid in ids:
        src = root / "sessions" / sid
        recut = root / "recut" / sid
        if not src.is_dir():
            raise ManifestError(f"场次素材目录不存在：{src}")
        if not recut.is_dir():
            raise ManifestError(f"场次选片目录不存在：{recut}")

    manifest = load_manifest(root)
    version = manifest.next_version()
    created_at = datetime.now(_BUSINESS_TZ).isoformat(timespec="seconds")

    entries: list[SessionEntry] = []
    for sid in ids:
        gold_dir = version_dir_path(root, version) / "gold" / sid
        gold_dir.mkdir(parents=True, exist_ok=True)
        snap_dir = version_dir_path(root, version) / "snapshot" / sid
        snap_dir.mkdir(parents=True, exist_ok=True)
        entries.append(
            SessionEntry(
                session_id=sid,
                source=(root / "sessions" / sid).as_posix(),
                recut=(root / "recut" / sid).as_posix(),
                gold=gold_dir.as_posix() + "/",
                style=style,
                snapshot=snap_dir.as_posix() + "/",
            )
        )

    new_entry = VersionEntry(
        version=version,
        created_at=created_at,
        note=note,
        sessions=tuple(entries),
    )
    # append-only：旧版本条目原样保留（不重排、不改写）
    updated = Manifest(versions=(*manifest.versions, new_entry))
    _write_manifest(root, updated)
    return version


def find_version_for_session(manifest: Manifest, session_id: str) -> str | None:
    """找到包含某场次的最新版本号；没有 → ``None``。"""
    for v in reversed(manifest.versions):
        if any(s.session_id == session_id for s in v.sessions):
            return v.version
    return None
