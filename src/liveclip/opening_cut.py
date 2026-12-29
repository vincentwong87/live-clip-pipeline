"""快手「剪开价」规则引擎（ADR-061 决策 1 / ADR-058 决策 4/5/6，3.0 包 B）。

快手讲解回放里夹带营销手段（憋单、开价）——其中**开价是平台违规内容，必须剪掉**。
本模块是**纯函数**（无 IO、无 LLM）：

1. **规则扫敏感词**：ASR 文本（词表层校正后的 ``text_corrected``）命中敏感词
   → **命中句起点之后的片段全部剪掉**（开价后内容不需要）。规则命中即可，
   不做 LLM 语义判断（违禁判定要「不漏」，规则比模型稳）。
2. **留痕**：命中记录逐条落盘（哪条、命中词、剪掉的时间区间）—— **不静默丢**。
3. **派生话题单元**（写 ``analysis_llm.json`` 同契约）：快手跳过 dense「找商品段」，
   但 subcopy / scoring / trim15 仍以「话题单元（span + 卖点词）」为最小单位 ⇒
   剪后区间内按**句**派生单元，卖点词取 STD-005 词表命中（强 / 弱 / 载体），
   全确定性、零 LLM。
4. **短片段口径**（ADR-058 决策 5）：短讲解（< 60s 级）= 低价值信号 ⇒ 降级/淘汰
   并如实记录，**不设「< Ns 直接成片」档**。

⚠️ 与 TikTok 链路的关系：``dense_anchor`` / ``subclip`` 续切在快手链路**不调用**
（默认整条 = 主商品）；本模块替代的是「A-2b 分析 → dense 单元」这一环。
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
    "OpeningCutError",
    "OpeningCutResult",
    "build_dense_ranges",
    "ensure_opening_cut_applied",
    "mask_hit_text",
    "normalize_for_match",
    "scan_banned_words",
    "short_clip_gate",
]

#: 卖点词表（强 / 弱 / 载体）—— STD-005（词库唯一真源）
#: 单元派生时用；强词命中不给分、只作为「这段在讲卖点」的词证。


@dataclass(frozen=True, slots=True)
class BannedHit:
    """一条敏感词命中记录。"""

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
class OpeningCutResult:
    """一次「剪开价」扫描的结果（剪点 + 全部命中 + 剪后区间）。"""

    triggered: bool
    cut_from: float
    duration: float
    hits: tuple[BannedHit, ...]
    first_hit_sentence: int | None

    @property
    def removed_seconds(self) -> float:
        return max(0.0, self.duration - self.cut_from) if self.triggered else 0.0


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
    """扫全部句子的敏感词命中，并定剪点（**最早命中句的起点**）。

    - 剪点 = 最早命中句的 ``start``（整句剪掉：不留半句残留）；
    - 同句多个命中词都记录（去重保序）；
    - 无命中 ⇒ ``triggered=False``，``cut_from = duration``（整条保留）。

    :param sentences: ``transcript.json`` 的 ``sentences[]``
    :param banned_words: 敏感词表（来自 config，默认值在 config dataclass）
    :return: :class:`OpeningCutResult`
    """
    words = [w.strip() for w in banned_words if w and w.strip()]
    rows = list(_iter_sentences(sentences))
    duration = max((r["end"] for r in rows), default=0.0)
    hits: list[BannedHit] = []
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
    if not hits:
        return OpeningCutResult(
            triggered=False,
            cut_from=duration,
            duration=duration,
            hits=(),
            first_hit_sentence=None,
        )
    first = hits[0]
    return OpeningCutResult(
        triggered=True,
        cut_from=float(first.start),
        duration=duration,
        hits=tuple(hits),
        first_hit_sentence=int(first.sentence_index),
    )


def mask_hit_text(text: str) -> str:
    """留痕用：转写摘要（截断 + 去换行），不放大。"""
    flat = " ".join((text or "").split())
    return flat[:80]


def _matched_selling_points(text: str, lexicon: Sequence[str]) -> tuple[str, ...]:
    """句内命中的卖点词（去重，按首次出现位置排序）。"""
    norm = normalize_for_match(text)
    hits: list[tuple[int, int, str]] = []
    for word in lexicon:
        needle = normalize_for_match(word)
        if not needle:
            continue
        pos = norm.find(needle)
        if pos >= 0:
            hits.append((pos, -len(needle), word))
    hits.sort()
    out: list[str] = []
    for _, _, word in hits:
        if word not in out:
            out.append(word)
    return tuple(out)


def build_dense_ranges(
    sentences: Sequence[Mapping[str, Any]],
    *,
    kept_end: float,
    lexicon: Sequence[str],
) -> list[dict[str, object]]:
    """剪后区间 ``[0, kept_end)`` 内按句派生话题单元（``analysis_llm.json`` 的 dense_ranges）。

    - 只取**句起点 < kept_end** 的句子（剪点之后整段丢弃）；
    - 一句一个候选单元；**句中无任何卖点词命中 ⇒ 不成单元**（不进任何组）；
    - 单元起止 = 句起止（终点 clamp 到 ``kept_end``）；
    - 卖点词 = 该句命中的 STD-005 词（强 / 弱 / 载体；强词优先、首现序）。
    """
    ranges: list[dict[str, object]] = []
    for row in _iter_sentences(sentences):
        if row["start"] >= kept_end:
            continue
        points = _matched_selling_points(row["text"], lexicon)
        if not points:
            continue
        start = float(row["start"])
        end = min(float(row["end"]), kept_end)
        if end <= start:
            continue
        ranges.append(
            {
                "start": round(start, 3),
                "end": round(end, 3),
                "selling_points": list(points),
            }
        )
    return ranges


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

    ADR-061 决策 1：开价是平台违规内容 ⇒ 快手链路**必走剪开价**（规则引擎）。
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
