"""快手「违禁句硬剪」规则引擎（**ADR-062 决策 3**，瘦身后只做「合规不漏」）。

**职责收敛**（ADR-062：剪开价退化为「规则硬剪违禁句 + LLM 划内容边界」）：

1. **规则扫敏感词**（:func:`scan_banned_words`）：ASR 文本（词表层校正后的
   ``text_corrected``）命中敏感词 ⇒ 产出**违禁句区间**（每句 ``[start, end]``，
   一句多词只记一个区间、词都列出）——硬剪、不漏（开价是平台违规内容）。
   ⚠️ **不再「最早命中后全剪」**（旧 ADR-061 决策 1 / ADR-058 决策 6 的
   「开价后内容不需要」已被 ADR-062 决策 3 取代）——开价后回讲面料 / 做工
   的内容归 LLM 划边界（analyze 找 dense），不归规则剪。
2. **留痕**：命中逐条落盘（哪句、命中词、区间）—— **不静默丢**。
3. **短片段口径**（ADR-058 决策 5）：短讲解（< 60s 级）= 低价值信号 ⇒ 降级/淘汰
   并如实记录，**不设「< Ns 直接成片」档**。
4. **不再派生 dense 话题单元**（旧 ``build_dense_ranges`` 已删除）——
   卖点单元由 analyze（词表粗筛 + LLM 精判）产出，见 ``dense_merge``。

⚠️ 本模块是**纯函数**（无 IO、无 LLM）。``dense_ranges 减违禁句区间`` 的纯函数
在 :mod:`liveclip.dense_merge`（编排层在 analyze 之后调用）。
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "OPENING_CUT_FILENAME",
    "BannedHit",
    "BannedInterval",
    "OpeningCutError",
    "OpeningCutResult",
    "ensure_opening_cut_applied",
    "mask_hit_text",
    "normalize_for_match",
    "scan_banned_words",
    "short_clip_gate",
]


@dataclass(frozen=True, slots=True)
class BannedHit:
    """一条敏感词命中记录（句 × 词）。"""

    sentence_index: int
    start: float
    end: float
    word: str
    text: str

    def to_dict(self) -> dict[str, object]:
        return {
            "sentence_index": self.sentence_index,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "word": self.word,
            "text": self.text,
        }


@dataclass(frozen=True, slots=True)
class BannedInterval:
    """**违禁句区间**（一句一个区间：整句硬剪；同句多词合并在一处、词全列出）。"""

    sentence_index: int
    start: float
    end: float
    words: tuple[str, ...]
    text: str

    def to_dict(self) -> dict[str, object]:
        return {
            "sentence_index": self.sentence_index,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "words": list(self.words),
            "text": self.text,
        }


@dataclass(frozen=True, slots=True)
class OpeningCutResult:
    """一次「违禁句硬剪」扫描的结果（命中记录 + 违禁句区间；**没有剪点**）。"""

    triggered: bool
    duration: float
    hits: tuple[BannedHit, ...]
    intervals: tuple[BannedInterval, ...]
    first_hit_sentence: int | None = None

    @property
    def banned_seconds(self) -> float:
        """违禁句区间总时长（秒，区间互不重叠）。"""
        return sum(max(0.0, iv.end - iv.start) for iv in self.intervals)


def normalize_for_match(text: str) -> str:
    """匹配用归一：NFKC（全角→半角）+ 去空白。

    「3 2 1」与「321」、全角数字与半角数字在匹配时视为同一串。
    """
    return "".join(unicodedata.normalize("NFKC", text or "").split())


def _iter_sentences(sentences: Sequence[Any]) -> Iterable[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for position, row in enumerate(sentences, start=1):
        if not isinstance(row, Mapping):
            continue
        text = str(row.get("text_corrected") or row.get("text") or "")
        try:
            start = float(row.get("start", 0.0) or 0.0)
            end = float(row.get("end", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        rows.append(
            {
                "index": int(row.get("index", position) or position),
                "start": start,
                "end": end,
                "text": text,
            }
        )
    rows.sort(key=lambda r: (r["start"], r["index"]))
    return rows


def scan_banned_words(
    sentences: Sequence[Any],
    banned_words: Sequence[str],
) -> OpeningCutResult:
    """扫全部句子的敏感词命中 → **违禁句区间列表**（不再定「剪点」）。

    - 逐句扫；命中句整句成区间 ``[start, end]``（不留半句残留）；
    - 同句多个命中词都记录（去重保序），区间只出一个（:class:`BannedInterval`）；
    - 无命中 ⇒ ``triggered=False``，``intervals=()``。

    :param sentences: ``transcript.json`` 的 ``sentences[]``
    :param banned_words: 敏感词表（来自 config，默认值在 config dataclass）
    :return: :class:`OpeningCutResult`
    """
    words = [w.strip() for w in banned_words if w and w.strip()]
    rows = list(_iter_sentences(sentences))
    duration = max((r["end"] for r in rows), default=0.0)
    hits: list[BannedHit] = []
    grouped: dict[int, BannedInterval] = {}
    order: list[int] = []
    for row in rows:
        haystack = normalize_for_match(row["text"])
        for word in words:
            needle = normalize_for_match(word)
            if needle and needle in haystack:
                hits.append(
                    BannedHit(
                        sentence_index=int(row["index"]),
                        start=float(row["start"]),
                        end=float(row["end"]),
                        word=word,
                        text=row["text"],
                    )
                )
                idx = int(row["index"])
                if idx not in grouped:
                    grouped[idx] = BannedInterval(
                        sentence_index=idx,
                        start=float(row["start"]),
                        end=float(row["end"]),
                        words=(word,),
                        text=row["text"],
                    )
                    order.append(idx)
                elif word not in grouped[idx].words:
                    prev = grouped[idx]
                    grouped[idx] = BannedInterval(
                        sentence_index=prev.sentence_index,
                        start=prev.start,
                        end=prev.end,
                        words=(*prev.words, word),
                        text=prev.text,
                    )
    if not hits:
        return OpeningCutResult(
            triggered=False,
            duration=duration,
            hits=(),
            intervals=(),
            first_hit_sentence=None,
        )
    intervals = tuple(grouped[idx] for idx in order)
    return OpeningCutResult(
        triggered=True,
        duration=duration,
        hits=tuple(hits),
        intervals=intervals,
        first_hit_sentence=int(intervals[0].sentence_index),
    )


def mask_hit_text(text: str) -> str:
    """留痕用：转写摘要（截断 + 去换行），不放大。"""
    flat = " ".join((text or "").split())
    return flat[:80]


def short_clip_gate(duration_seconds: float, *, min_video_seconds: float) -> dict[str, object]:
    """短片段口径（ADR-058 决策 5）：时长低于阈值 ⇒ 降级/淘汰并如实记录。

    不设「< Ns 直接成片」的中间档 —— 低于阈值就是**低价值信号（淘汰）**。

    :return: ``{"decision": "drop"|"pass", "duration_seconds":.., "min_video_seconds":.., "reason":..}``
    """
    duration = float(duration_seconds or 0.0)
    threshold = float(min_video_seconds or 0.0)
    if duration < threshold:
        return {
            "decision": "drop",
            "duration_seconds": round(duration, 3),
            "min_video_seconds": threshold,
            "reason": (
                f"短讲解 {duration:.0f}s < {threshold:g}s —— 低价值信号，降级/淘汰（不出片）"
            ),
        }
    return {
        "decision": "pass",
        "duration_seconds": round(duration, 3),
        "min_video_seconds": threshold,
        "reason": "ok",
    }


#: 剪开价留痕文件名（``work/<unit_dir>/segments/opening_cut.json``）
OPENING_CUT_FILENAME = "opening_cut.json"


class OpeningCutError(RuntimeError):
    """快手链路缺少/未通过剪开价留痕 —— 出片前硬校验失败（快手必走剪开价）。"""


def ensure_opening_cut_applied(work_dir: Path) -> dict[str, Any]:
    """快手链路出片前校验：``segments/opening_cut.json`` 必须存在且 ``usable``。

    ADR-061 决策 1（合规职责保留）+ ADR-062：开价是平台违规内容 ⇒ 快手链路
    **必走违禁句硬剪**（规则引擎）。``usable`` 的判据（ADR-062 决策 3）=
    「违禁句硬剪已执行且留痕」（不再是「dense 非空」—— dense 由 analyze 产出）。
    没有留痕 / 留痕判不可用 ⇒ 拒绝出片（硬失败，不静默跳过）。
    """
    path = work_dir / "segments" / OPENING_CUT_FILENAME
    if not path.exists():
        raise OpeningCutError(f"快手链路必走剪开价：缺少留痕 {path}（请先跑 opening_cut 步骤）")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise OpeningCutError(f"剪开价留痕读取失败 {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise OpeningCutError(f"剪开价留痕根节点不是对象：{path}")
    if not payload.get("usable"):
        raise OpeningCutError(
            f"剪开价留痕判不可用（usable=false：{payload.get('skip_reason', '')}）—— 不出片"
        )
    return payload
