"""A-2a：本地 ASR 转写（SenseVoice-Small）—— 整场一次转写、句级时间戳。

**定位**（ADR-031 模型选型 / ADR-033 接入方式 / ADR-019 决策 2）：

- **整场一次转写**，不逐段跑 ASR —— 四处消费（口播理解 / 句边界 / 文案引原话 / hashtag）
  都需要**全场时间戳**，逐段转写还得再做偏移对齐。
- **落盘一次、复用只读** —— 转写结果写进 ``segments/transcript.json``，
  下游四处**只读消费**，不重复跑 ASR（plan §3「复用四处的接口边界」）。
- **零云端调用、零付费** —— 本地 CPU 推理（实测 RTF 0.034，29.7x 实时）。

**A-2a 不做理解、不判款、不生成** —— 只产出「带时间戳的转写文本」。
判断交给 A-2b（LLM 理解）。

## 为什么需要术语校正

ADR-031 实测：FunASR SenseVoice 的错词（`送锦`/`花螺`/`丝巾角落`）与开拍 chat
实测的错词**一字不差** ⇒ 这是**音频内在的可听性问题**，换模型救不了。
⇒ 唯一可行的兜底是**词表层机械校正**（ADR-027 两层分流的第一层）。
实测一轮校正后正词命中 9 → **25**、残留错词 **0**。

⚠️ **校正只做词表层**：表里没有的错词不会被纠正，也不该被纠正 ——
那是语义层的活（A-2b / 人工确认）。

## 时间戳契约

SenseVoice 返回的 ``timestamp`` 是**逐字**的 ``[[start_ms, end_ms], ...]``，
与去掉 rich 标签后的文本**逐字对齐**（实测 100s 音频：588 字 ↔ 588 个时间戳）。
⇒ 本模块把逐字时间戳**合并成句级**（按标点切句），供 A-2b / 句边界用。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from liveclip.glossary import Glossary, correct_text, default_glossary, normalize_text

__all__ = [
    "DEFAULT_SEED",
    "AsrError",
    "AsrResult",
    "Sentence",
    "extract_audio",
    "load_transcript",
    "strip_rich_tags",
    "transcribe",
    "transcribe_many",
    "write_transcript",
]

#: 默认随机种子 —— **固定它才有可复现性**（SenseVoice 推理含随机 LID 分支，
#: 同一音频两次推理文本可能差 1–2 字；见 :func:`transcribe` 的 docstring）。
DEFAULT_SEED = 42


class AsrError(RuntimeError):
    """ASR 转写失败（模型加载失败 / 音频不存在 / 推理异常）。"""


#: SenseVoice 的 rich 标签（如 ``<|zh|><|HAPPY|><|Speech|><|withitn|>``）
_RICH_TAG = re.compile(r"<\|[^|]*\|>")

#: 句末标点（中英文）
_SENTENCE_END = "。！？!?；;…～~"

#: 句内可断的次级标点（逗号类）—— **不切句**，只作句内停顿
_CLAUSE_BREAK = "，,、：:"


@dataclass(frozen=True, slots=True)
class Sentence:
    """一句（句级时间戳 + 文本）。

    :param index: 句序号（从 1 开始）
    :param start: 起始秒
    :param end: 结束秒
    :param text: 原始文本（**未校正**、未归一）
    :param text_corrected: STD-005 词表层校正后的文本
    """

    index: int
    start: float
    end: float
    text: str
    text_corrected: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "start": self.start,
            "end": self.end,
            "text": self.text,
            "text_corrected": self.text_corrected,
        }


@dataclass(frozen=True, slots=True)
class AsrResult:
    """一次转写的完整结果。

    :param source: 音频源路径
    :param model_id: 模型 ID
    :param audio_duration_s: 音频时长（秒）
    :param sentences: 句级列表
    :param text: 全场文本（校正前）
    :param text_corrected: 全场文本（校正后）
    :param elapsed_s: 推理耗时（秒）
    :param canonical_hits: 校正后正词命中数（机械标注，**只标不判**）
    :param wrong_hits: 校正后残留错词数
    """

    source: str
    model_id: str
    audio_duration_s: float
    sentences: tuple[Sentence, ...]
    text: str
    text_corrected: str
    elapsed_s: float
    canonical_hits: int
    wrong_hits: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "model_id": self.model_id,
            "audio_duration_s": round(self.audio_duration_s, 3),
            "summary": {
                "sentence_count": len(self.sentences),
                "elapsed_s": round(self.elapsed_s, 2),
                "canonical_hits": self.canonical_hits,
                "wrong_hits": self.wrong_hits,
            },
            "text": self.text,
            "text_corrected": self.text_corrected,
            "sentences": [s.to_dict() for s in self.sentences],
        }


def strip_rich_tags(text: str) -> str:
    """去掉 SenseVoice 的 rich 标签（``<|zh|>`` 等）。

    ⚠️ **必须先剥标签再对齐时间戳** —— 标签是元信息不是内容，
    剥掉后文本长度才与逐字时间戳一一对应。
    """
    return _RICH_TAG.sub("", text)


def extract_audio(
    source: Path,
    target: Path,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
) -> Path:
    """从视频抽音频 → 16k 单声道 wav（SenseVoice 的输入要求）。

    用 ``imageio-ffmpeg`` 自带的二进制（红线：spec §4.2 第 5 条）。

    :param source: 源视频/音频（回放 mp4）
    :param target: 目标 wav 路径
    :param sample_rate: 采样率。SenseVoice 要求 16k
    :param channels: 声道数。1 = 单声道
    :return: 目标 wav 路径
    :raises AsrError: ffmpeg 执行失败
    """
    from liveclip.core.ffmpeg import FfmpegError, run_ffmpeg

    target.parent.mkdir(parents=True, exist_ok=True)
    args = [
        "-y",
        "-i",
        str(source),
        "-vn",  # 丢视频
        "-ac",
        str(channels),
        "-ar",
        str(sample_rate),
        "-c:a",
        "pcm_s16le",
        str(target),
    ]
    try:
        run_ffmpeg(args)
    except FfmpegError as exc:
        raise AsrError(f"抽取音频失败（{source}）：{exc}") from exc
    return target


def transcribe(
    audio: Path,
    *,
    model_id: str = "iic/SenseVoiceSmall",
    glossary: Glossary | None = None,
    use_itn: bool = True,
    batch_size_s: int = 60,
    seed: int = DEFAULT_SEED,
) -> AsrResult:
    """转写一段音频 → 句级带时间戳的结果。

    ⚠️ **`output_timestamp=True` 必须显式传** —— 不传时 FunASR **不返回时间戳**
    （返回 keys 只有 ``['key', 'text']``），这是测量踩坑记录 §1.6。

    ⚠️ **必须固定随机种子** —— SenseVoice 推理**不是确定性的**（ADR-031 补测）：
    ``funasr/models/sense_voice/model.py:844`` 有一句
    ``self.lid_int_dict[int(lid)] if torch.rand(1) > 0.2 ... else 0``
    —— **20% 概率丢弃语言识别（LID）embedding** ⇒ 同一音频两次推理文本可能差
    1–2 个字。实测：4 样本正词命中在 **25 / 27 / 28** 间波动。
    ⇒ 本函数在**模型创建之前** ``torch.manual_seed(seed)``，**同 seed 必得同结果**
    （实测 3 个不同 seed 下 4 样本均稳定命中 25）。

    ⚠️ **每个样本一次独立转写**（不批量喂多文件）—— 因为随机数消耗量与
    「建模型 + 前一次推理」有关，串在一个进程里跑多个文件时，后一个文件的结果
    依赖前一个跑了什么。**单文件单次调用 + 固定 seed** 才是可复现的单元。

    :param audio: 音频路径（16k 单声道 wav）
    :param model_id: FunASR 模型 ID
    :param glossary: 术语表（校正用）。``None`` = 用内置基线表
    :param use_itn: 是否做逆文本正则化（数字归一）
    :param batch_size_s: 内部批处理窗口（秒）
    :param seed: 随机种子。**固定它才有可复现性**（见上）
    :raises AsrError: 模型加载失败 / 推理异常 / 返回结构异常
    """
    import time

    try:
        from funasr import AutoModel
    except ImportError as exc:
        raise AsrError(
            "funasr 未安装 —— 请 `uv sync` 安装依赖（ADR-033 决策 1）"
        ) from exc

    table = glossary or default_glossary()

    began = time.monotonic()
    try:
        import torch

        # ⚠️ 固定种子（SenseVoice 推理含随机 LID 分支，见函数 docstring）。
        # **设在模型创建之前** —— 这样「加载模型」消耗掉的随机数也是确定的，
        # 整条「建模型 → 推理」链路可复现。
        torch.manual_seed(seed)
        model = AutoModel(model=model_id, disable_update=True, log_level="ERROR")
        results = model.generate(
            input=str(audio),
            batch_size_s=batch_size_s,
            use_itn=use_itn,
            output_timestamp=True,
        )
    except Exception as exc:  # funasr 内部异常类型杂，统一包起来
        raise AsrError(f"ASR 推理失败（{audio}）：{exc}") from exc
    elapsed = time.monotonic() - began

    if not results:
        raise AsrError(f"ASR 返回空结果（{audio}）")
    payload = results[0]
    if not isinstance(payload, dict):
        raise AsrError(f"ASR 返回结构异常（{audio}）：{type(payload).__name__}")

    raw_text = str(payload.get("text", ""))
    text = strip_rich_tags(raw_text)
    timestamps = payload.get("timestamp") or []

    sentences = _build_sentences(text, timestamps, table)

    from liveclip.glossary import annotate

    hits = annotate(text_corrected_of(text, table), table)
    canonical_hits = sum(1 for h in hits if h.is_canonical)
    wrong_hits = sum(1 for h in hits if not h.is_canonical)

    return AsrResult(
        source=str(audio),
        model_id=model_id,
        audio_duration_s=_duration_from_timestamps(timestamps),
        sentences=sentences,
        text=normalize_text(text),
        text_corrected=text_corrected_of(text, table),
        elapsed_s=elapsed,
        canonical_hits=canonical_hits,
        wrong_hits=wrong_hits,
    )


def transcribe_many(
    audios: Sequence[Path],
    *,
    model_id: str = "iic/SenseVoiceSmall",
    glossary: Glossary | None = None,
    use_itn: bool = True,
    batch_size_s: int = 60,
    seed: int = DEFAULT_SEED,
) -> list[AsrResult]:
    """批量转写 —— **共享一个模型实例**，逐个文件推理。

    **为什么要单独开这个函数**：:func:`transcribe` 每次调用都**新建模型**，
    而模型加载会消耗随机数 ⇒ 单文件单次调用是可复现的最小单元。
    这个函数**只建一次模型**（省一次 ~1GB 权重的加载），之后逐文件推理。

    ⚠️ **随机种子只在模型创建前设一次**（不在每个文件前重置）——
    这与 ADR-031 的 Q41 实测脚本**逐字一致**，因而能复现它的基线数据
    （4 样本校正后正词 **25** / 残留错词 0，见
    ``.workbuddy/memory/measurement-q40-q41-结果.md`` §1.5）。

    ⚠️ **代价**：共享模型时，**第 N 个文件的结果依赖前面跑了几个文件**
    （随机数消耗量随推理次数变化）⇒ 批量入口的输出**与文件顺序有关**。
    ⇒ **验收口径统一用「单文件独立跑」**（:func:`transcribe`），
    批量入口只用于「一批文件跑得更快」的场景。

    :param audios: 音频路径列表
    :return: 与输入同序的结果列表
    :raises AsrError: 模型加载失败 / 推理异常
    """
    import time

    try:
        from funasr import AutoModel
    except ImportError as exc:
        raise AsrError(
            "funasr 未安装 —— 请 `uv sync` 安装依赖（ADR-033 决策 1）"
        ) from exc

    try:
        import torch
    except ImportError as exc:  # pragma: no cover - torch 是 funasr 的依赖
        raise AsrError(f"torch 未安装：{exc}") from exc

    table = glossary or default_glossary()
    results: list[AsrResult] = []

    torch.manual_seed(seed)
    try:
        model = AutoModel(model=model_id, disable_update=True, log_level="ERROR")
    except Exception as exc:  # funasr 内部异常类型杂，统一包起来
        raise AsrError(f"ASR 模型加载失败（{model_id}）：{exc}") from exc

    for audio in audios:
        began = time.monotonic()
        try:
            raw = model.generate(
                input=str(audio),
                batch_size_s=batch_size_s,
                use_itn=use_itn,
                output_timestamp=True,
            )
        except Exception as exc:  # funasr 内部异常类型杂，统一包起来
            raise AsrError(f"ASR 推理失败（{audio}）：{exc}") from exc
        elapsed = time.monotonic() - began

        if not raw:
            raise AsrError(f"ASR 返回空结果（{audio}）")
        payload = raw[0]
        if not isinstance(payload, dict):
            raise AsrError(f"ASR 返回结构异常（{audio}）：{type(payload).__name__}")

        text = strip_rich_tags(str(payload.get("text", "")))
        timestamps = payload.get("timestamp") or []
        sentences = _build_sentences(text, timestamps, table)

        from liveclip.glossary import annotate

        hits = annotate(text_corrected_of(text, table), table)
        results.append(
            AsrResult(
                source=str(audio),
                model_id=model_id,
                audio_duration_s=_duration_from_timestamps(timestamps),
                sentences=sentences,
                text=normalize_text(text),
                text_corrected=text_corrected_of(text, table),
                elapsed_s=elapsed,
                canonical_hits=sum(1 for h in hits if h.is_canonical),
                wrong_hits=sum(1 for h in hits if not h.is_canonical),
            )
        )

    return results


def text_corrected_of(text: str, glossary: Glossary | None = None) -> str:
    """词表层校正后的文本（便捷入口）。"""
    return correct_text(text, glossary)


def _build_sentences(
    text: str,
    timestamps: list[Any],
    table: Glossary,
) -> tuple[Sentence, ...]:
    """把逐字时间戳合并成句级。

    **逐字时间戳对齐**：SenseVoice 的 ``timestamp`` 与去标签后的文本逐字对应
    （实测 100s 音频 588 字 ↔ 588 个时间戳）。⚠️ 若长度不匹配（部分模型/配置
    下可能不等），则**放弃句级切分**，退化为「整段一句」——宁可粗一点，
    也不产出错位的时间戳。

    :param text: 已去 rich 标签的原始文本
    :param timestamps: 逐字 ``[[start_ms, end_ms], ...]``
    :param table: 术语表（校正用）
    """
    chars = list(text)
    if not timestamps or len(timestamps) != len(chars):
        # 退化为整段一句
        start = _ts_start(timestamps)
        end = _ts_end(timestamps)
        return (
            Sentence(
                index=1,
                start=start,
                end=end,
                text=text,
                text_corrected=correct_text(text, table),
            ),
        )

    sentences: list[Sentence] = []
    buf: list[str] = []
    buf_start_ms: int | None = None
    buf_end_ms: int | None = None

    for char, ts in zip(chars, timestamps, strict=True):
        if buf_start_ms is None:
            buf_start_ms = int(ts[0])
        buf_end_ms = int(ts[1])
        buf.append(char)

        if char in _SENTENCE_END:
            chunk = "".join(buf)
            sentences.append(
                Sentence(
                    index=len(sentences) + 1,
                    start=round((buf_start_ms or 0) / 1000.0, 3),
                    end=round((buf_end_ms or 0) / 1000.0, 3),
                    text=chunk,
                    text_corrected=correct_text(chunk, table),
                )
            )
            buf = []
            buf_start_ms = None
            buf_end_ms = None

    # 尾巴（没句末标点）
    if buf:
        chunk = "".join(buf)
        sentences.append(
            Sentence(
                index=len(sentences) + 1,
                start=round((buf_start_ms or 0) / 1000.0, 3),
                end=round((buf_end_ms or 0) / 1000.0, 3),
                text=chunk,
                text_corrected=correct_text(chunk, table),
            )
        )

    return tuple(sentences)


def _ts_start(timestamps: list[Any]) -> float:
    if not timestamps:
        return 0.0
    try:
        return round(int(timestamps[0][0]) / 1000.0, 3)
    except (TypeError, ValueError, IndexError):
        return 0.0


def _ts_end(timestamps: list[Any]) -> float:
    if not timestamps:
        return 0.0
    try:
        return round(int(timestamps[-1][1]) / 1000.0, 3)
    except (TypeError, ValueError, IndexError):
        return 0.0


def _duration_from_timestamps(timestamps: list[Any]) -> float:
    end = _ts_end(timestamps)
    return end if end > 0 else 0.0


def write_transcript(result: AsrResult, path: Path) -> Path:
    """把转写结果落盘（**落盘一次、四处只读**）。

    :param result: 转写结果
    :param path: 目标路径（通常 ``segments/transcript.json``）
    :return: 目标路径
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def load_transcript(path: Path) -> dict[str, Any]:
    """读回转写结果（四处消费的入口）。

    :raises AsrError: 文件不存在或 JSON 非法
    """
    if not path.exists():
        raise AsrError(f"转写文件不存在：{path}（请先跑 asr 步骤）")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AsrError(f"转写文件读取失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise AsrError(f"转写文件结构异常：{path}")
    return payload
