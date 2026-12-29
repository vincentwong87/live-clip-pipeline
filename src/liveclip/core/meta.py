"""成片元数据（同名 ``.json``）的 schema 与读写。

**单一权威位置**：环节 3 写它（``package.py``）、环节 4 校验它（``audit.py``），
两边共用本模块的 :class:`MediaMeta`，避免两个模块各写一份字段表（漂移源）。

字段与 spec §3.3 环节 4「每条成片都有同名元数据文件」对齐。

⚠️ **空值原则**（用户 2026-12-09 定）：
字段**没有来源就留空，绝不编造**。款号靠匹配落地（未落地即空串）、
文案来源是未决项 Q20（下一轮上传环节的前置）、V1 不挂车（``product_id`` 恒空）。
空值本身被环节 4 记为**警告**，不是硬失败。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "MediaMeta",
    "UnitMeta",
    "media_meta_path",
    "read_media_meta",
    "read_unit_meta",
    "unit_meta_path",
    "write_media_meta",
    "write_unit_meta",
]


@dataclass(frozen=True, slots=True)
class MediaMeta:
    """一条成片的同名元数据文件内容。

    :param style_code: 款号。**允许为空** —— 匹配未落地时留空（不是错误）
    :param replay_id: 来源回放 ID。**必填** —— 填不上才是真问题
    :param title: 标题文案，可为空（空 → 警告）
    :param description: 描述文案
    :param hashtags: 话题标签
    :param specific_tag: **视频特有词**（ADR-017 固定 5 格里那 1 个 LLM 产的词）。
        固定格（香云纱/丝绸/…）在 ``hashtags`` 里，本字段只记特有词 ——
        **没有来源就留空，绝不编造**
    :param duration_seconds: **成片**时长（实测，不是切前时长）
    :param template_version: 模板/配置版本（幂等键的一部分）
    :param product_id: 挂车商品 ID。**V1 不挂车 → 恒空**
    :param platform: 平台（3.0 / ADR-060：``tiktok`` / ``kuaishou``；旧数据缺省空串）
    :param source_id: 平台原始 ID（去掉 unit_id 前缀，如 TikTok 回放 ID）
    """

    style_code: str
    replay_id: str
    title: str = ""
    description: str = ""
    hashtags: tuple[str, ...] = ()
    specific_tag: str = ""
    duration_seconds: float = 0.0
    template_version: str = ""
    product_id: str = ""
    platform: str = ""
    source_id: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "replay_id": self.replay_id,
            "title": self.title,
            "description": self.description,
            "hashtags": list(self.hashtags),
            "specific_tag": self.specific_tag,
            "duration_seconds": round(self.duration_seconds, 3),
            "template_version": self.template_version,
            "product_id": self.product_id,
            "platform": self.platform,
            "source_id": self.source_id,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> MediaMeta:
        return cls(
            style_code=str(payload.get("style_code", "")),
            replay_id=str(payload.get("replay_id", "")),
            title=str(payload.get("title", "")),
            description=str(payload.get("description", "")),
            hashtags=tuple(str(t) for t in (payload.get("hashtags", []) or [])),
            specific_tag=str(payload.get("specific_tag", "")),
            duration_seconds=float(payload.get("duration_seconds", 0.0) or 0.0),
            template_version=str(payload.get("template_version", "")),
            product_id=str(payload.get("product_id", "")),
            platform=str(payload.get("platform", "")),
            source_id=str(payload.get("source_id", "")),
        )


def media_meta_path(clip_path: Path) -> Path:
    """同名元数据文件路径：``a.mp4`` → ``a.json``。"""
    return clip_path.with_suffix(".json")


def write_media_meta(clip_path: Path, meta: MediaMeta) -> Path:
    """写同名元数据文件（覆盖写 —— 元数据是机器产物，无人工内容）。"""
    path = media_meta_path(clip_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(meta.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def read_media_meta(path: Path) -> MediaMeta | None:
    """读元数据文件。**解析失败返回 None**（不是异常）—— 由调用方判硬失败。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return MediaMeta.from_dict(payload)


# ══════════════════════════════════════════════════════════════════════════
# 单位级元数据（``data/raw/<unit_id>/meta.json``，ADR-058/060）
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class UnitMeta:
    """一个落盘单位（``unit_id``）的来源元数据。

    :param platform: 来源平台（``tiktok`` / ``kuaishou``）
    :param source_id: 平台原始 ID（TikTok = replay_id，快手 = video_id）
    :param unit_id: 落盘单位 ID（带前缀，如 ``tt_<replay_id>``）
    """

    platform: str
    source_id: str
    unit_id: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "unit_id": self.unit_id,
            "platform": self.platform,
            "source_id": self.source_id,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> UnitMeta:
        return cls(
            unit_id=str(payload.get("unit_id", "")),
            platform=str(payload.get("platform", "")),
            source_id=str(payload.get("source_id", "")),
        )


def unit_meta_path(unit_dir: Path) -> Path:
    """单位元数据路径：``<unit_dir>/meta.json``。"""
    return unit_dir / "meta.json"


def write_unit_meta(unit_dir: Path, meta: UnitMeta) -> Path:
    """写单位级 ``meta.json``（覆盖写：机器产物）。"""
    path = unit_meta_path(unit_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(meta.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def read_unit_meta(unit_dir: Path) -> UnitMeta | None:
    """读单位级 ``meta.json``；缺失/损坏返回 None。"""
    try:
        payload = json.loads(unit_meta_path(unit_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return UnitMeta.from_dict(payload)
