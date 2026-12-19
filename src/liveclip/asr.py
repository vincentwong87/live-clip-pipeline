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
⇒ 本模块把逐字时间戳**合并成句级**（按标点切句），供 A-2b / 句边界用；
同时把**字级时间戳**（``Sentence.char_timestamps``）随句落盘到 ``transcript.json``
（dense 卖点锚定子句精剪用；旧产物无此字段 ⇒ 下游退化为句级锚定）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from liveclip.glossary import Glossary, correct_text, default_glossary, normalize_text

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

__all__ = [
    "DEFAULT_CHUNK_SECONDS",
    "DEFAULT_OVERLAP_SECONDS",
    "DEFAULT_SEED",
    "AsrError",
    "AsrResult",
    "Sentence",
    "extract_audio",
    "load_transcript",
    "read_wav_16k_mono",
    "strip_rich_tags",
    "transcribe",
    "transcribe_chunks",
    "transcribe_many",
    "write_transcript",
]

#: 默认随机种子 —— **固定它才有可复现性**（SenseVoice 推理含随机 LID 分支，
#: 同一音频两次推理文本可能差 1–2 字；见 :func:`transcribe` 的 docstring）。
DEFAULT_SEED = 42

#: 默认分片长度（秒）。
#:
#: ⚠️ **为什么必须分片**：整场音频（2h ≈ 115MB wav）一次性喂给模型 ⇒
#: 特征张量常驻内存，实测 **67 分钟音频直接被 SIGKILL（退出码 137）**
#: ⇒ 本机内存扛不住（用户 2026-12-11 提）。
#:
#: **180s 是「内存 × 输出质量」的平衡点**（实测，Apple M1 Pro / 32GB，
#: 2026-12-11；完整数据见 :doc:`docs/research/013-asr-chunking-memory.md`）：
#:
#: | 片长 | 峰值 RSS | 输出 cps（字/秒） | 句末标点 |
#: |---|---|---|---|
#: | 60s | 2.9 GB（≈ 模型基线） | 4.3 | 有 |
#: | 120s | 2.9 GB（≈ 模型基线） | 4.6 | 有 |
#: | **180s** | **4.0 GB** | **4.4** | **有** |
#: | 240s | 5.5 GB | 3.7 | 有 |
#: | 300s | 6.6 GB | 3.9 | 有 |
#: | 600s | **13.3 GB** | **1.8（明显退化）** | 有但稀疏 |
#:
#: ⇒ 600s 不仅费内存（13.3GB，逼近 32GB 机器的一半），**输出质量也塌**
#: （长上下文下 SenseVoice 输出被截断、标点稀疏）。180s 兼顾两者。
#:
#: ⚠️ **分片边界会切碎句子** —— 因此片间有**重叠**（见 :data:`DEFAULT_OVERLAP_SECONDS`）
#: 且需**边界借句去重**（见 :func:`_dedupe_boundary_sentences`）。
DEFAULT_CHUNK_SECONDS = 180.0

#: 默认分片重叠长度（秒）。
#:
#: 主播一句话可以很长（实测有 30s+ 的长句）⇒ 重叠太小会**切碎句子**，
#: 重叠太大又浪费。15s 覆盖绝大多数句子。
DEFAULT_OVERLAP_SECONDS = 15.0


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
    """一句（句级时间戳 + 文本 + 字级时间戳）。

    :param index: 句序号（从 1 开始）
    :param start: 起始秒
    :param end: 结束秒
    :param text: 原始文本（**未校正**、未归一）
    :param text_corrected: STD-005 词表层校正后的文本
    :param char_timestamps: **字级时间戳** —— 与 ``text`` 逐字对齐的
        ``[(start_ms, end_ms) | None, ...]``（空格无时间戳 = ``None``）；
        ``None`` = 对齐失败 / 旧产物（下游退化为句级锚定）。
    """

    index: int
    start: float
    end: float
    text: str
    text_corrected: str
    char_timestamps: tuple[tuple[int, int] | None, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "index": self.index,
            "start": self.start,
            "end": self.end,
            "text": self.text,
            "text_corrected": self.text_corrected,
            "char_timestamps": (
                [list(span) if span is not None else None for span in self.char_timestamps]
                if self.char_timestamps is not None
                else None
            ),
        }
        return payload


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
        raise AsrError("funasr 未安装 —— 请 `uv sync` 安装依赖（ADR-033 决策 1）") from exc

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
    words = payload.get("words") or None

    sentences = _build_sentences(text, timestamps, table, words)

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
        raise AsrError("funasr 未安装 —— 请 `uv sync` 安装依赖（ADR-033 决策 1）") from exc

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
        words = payload.get("words") or None
        sentences = _build_sentences(text, timestamps, table, words)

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


def read_wav_16k_mono(path: Path) -> tuple[NDArray[np.float32], int]:
    """读 16k 单声道 wav → ``(float32 numpy 数组, 采样率)``。

    **用标准库 `wave`**，不用 `torchaudio.load` —— 后者会把整个文件读进
    内存（122MB 的整场音频无所谓，但分片时我们只想要一小段）。

    :param path: wav 路径
    :return: ``(样本数组, 采样率)``
    :raises AsrError: 文件不存在 / 不是单声道 / 不是 16k
    """
    import wave

    import numpy as np

    if not path.exists():
        raise AsrError(f"音频文件不存在：{path}")
    try:
        with wave.open(str(path), "rb") as wf:
            channels = wf.getnchannels()
            rate = wf.getframerate()
            width = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
    except (OSError, wave.Error) as exc:
        raise AsrError(f"音频读取失败（{path}）：{exc}") from exc

    if channels != 1:
        raise AsrError(f"音频必须是单声道（实际 {channels} 声道）：{path}")
    if rate != 16000:
        raise AsrError(f"音频必须是 16k（实际 {rate}Hz）：{path}")
    if width != 2:
        raise AsrError(f"音频必须是 16bit PCM（实际 {width * 8}bit）：{path}")

    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0, rate


def transcribe_chunks(
    audio: Path,
    *,
    model_id: str = "iic/SenseVoiceSmall",
    glossary: Glossary | None = None,
    use_itn: bool = True,
    batch_size_s: int = 60,
    seed: int = DEFAULT_SEED,
    chunk_seconds: float = DEFAULT_CHUNK_SECONDS,
    overlap_seconds: float = DEFAULT_OVERLAP_SECONDS,
) -> AsrResult:
    """**分片转写** —— 长音频按片转，内存占用与片长成正比（不是与总长成正比）。

    ⚠️ **为什么必须分片**（用户 2026-12-11 提 + 实测）：
    整场 2h 音频一次性喂给模型 ⇒ 特征张量常驻内存，**67 分钟音频直接被
    SIGKILL（退出码 137）** ⇒ 本机内存扛不住。

    **分片策略**：

    | 项 | 做法 |
    |---|---|
    | 片长 | ``chunk_seconds``（默认 600s = 10 分钟） |
    | 重叠 | 每片向前借 ``overlap_seconds``（默认 5s） |
    | **边界借句** | 片与片的重叠区里，**只保留归属下一片的那一句** —— 避免同一句被算两遍 |
    | 时间戳 | 每片时间戳**加上片的起始偏移** ⇒ 还原成全场绝对秒 |

    ⚠️ **边界借句为什么必要**：SenseVoice 逐字时间戳与文本逐字对齐，
    但**按片转写时**，一句跨过片边界的句子会在两片里各出现一次。
    ⇒ 不处理就会**同一句重复出现在转写里**（下游句边界会看到两个几乎相同的句）。
    处理方式：重叠区里的句子，**只归属到后一片**（前一片丢掉跨界句的尾巴）。

    :param audio: 音频路径（16k 单声道 wav）
    :param chunk_seconds: 片长（秒）
    :param overlap_seconds: 重叠长度（秒）。**必须 >0**，否则边界句会丢
    :raises AsrError: 音频读取失败 / 模型加载失败 / 推理异常
    """
    import time

    try:
        from funasr import AutoModel
    except ImportError as exc:
        raise AsrError("funasr 未安装 —— 请 `uv sync` 安装依赖（ADR-033 决策 1）") from exc

    try:
        import torch
    except ImportError as exc:  # pragma: no cover - torch 是 funasr 的依赖
        raise AsrError(f"torch 未安装：{exc}") from exc

    table = glossary or default_glossary()
    samples, rate = read_wav_16k_mono(audio)
    total_seconds = len(samples) / rate if rate else 0.0

    if chunk_seconds <= 0:
        raise AsrError(f"片长必须为正（实际 {chunk_seconds}）")

    began = time.monotonic()
    torch.manual_seed(seed)
    try:
        model = AutoModel(model=model_id, disable_update=True, log_level="ERROR")
    except Exception as exc:  # funasr 内部异常类型杂，统一包起来
        raise AsrError(f"ASR 模型加载失败（{model_id}）：{exc}") from exc

    chunk_samples = int(chunk_seconds * rate)
    overlap_samples = int(max(0.0, overlap_seconds) * rate)

    sentences: list[Sentence] = []
    chunks = 0
    offset = 0
    while offset < len(samples):
        end = min(len(samples), offset + chunk_samples)
        chunk = samples[offset:end]
        chunks += 1

        try:
            raw = model.generate(
                input=chunk,
                batch_size_s=batch_size_s,
                use_itn=use_itn,
                output_timestamp=True,
            )
        except Exception as exc:  # funasr 内部异常类型杂，统一包起来
            raise AsrError(f"ASR 推理失败（{audio} 第 {chunks} 片）：{exc}") from exc

        if not raw:
            raise AsrError(f"ASR 返回空结果（{audio} 第 {chunks} 片）")
        payload = raw[0]
        if not isinstance(payload, dict):
            raise AsrError(f"ASR 返回结构异常（{audio} 第 {chunks} 片）：{type(payload).__name__}")

        text = strip_rich_tags(str(payload.get("text", "")))
        timestamps = payload.get("timestamp") or []
        words = payload.get("words") or None

        # ⚠️ **本片只输出「下一片起点之前」的内容** —— 用字符级时间戳精确截断，
        # ⇒ 各片内容天然不交叠、也不丢字（比事后判重可靠得多）。
        # 片内相对毫秒：本片只保留到「下一片起点」= chunk - overlap
        # （重叠区归下一片，避免同一句被识别两次）
        # 最后一片（没有下一片）⇒ 不截断。
        has_next = end < len(samples)
        time_limit_ms = int((chunk_seconds - overlap_seconds) * 1000) if has_next else None

        # 本片的时间戳是**片内相对毫秒** ⇒ 加偏移还原成全场绝对秒
        chunk_sentences = _build_sentences(
            text, timestamps, table, words, time_limit_ms=time_limit_ms
        )
        chunk_offset_ms = round(offset / rate * 1000.0)
        for sentence in chunk_sentences:
            char_spans = (
                tuple(
                    (span[0] + chunk_offset_ms, span[1] + chunk_offset_ms)
                    if span is not None
                    else None
                    for span in sentence.char_timestamps
                )
                if sentence.char_timestamps is not None
                else None
            )
            sentences.append(
                Sentence(
                    index=len(sentences) + 1,
                    start=round(sentence.start + offset / rate, 3),
                    end=round(sentence.end + offset / rate, 3),
                    text=sentence.text,
                    text_corrected=sentence.text_corrected,
                    char_timestamps=char_spans,
                )
            )

        if end >= len(samples):
            break
        # 下一片从「本片末尾 - 重叠」开始 ⇒ 跨界句在两片里都出现
        step = chunk_samples - overlap_samples
        if step <= 0:
            raise AsrError(
                f"片长 {chunk_seconds}s 必须大于重叠 {overlap_seconds}s（否则会原地打转）"
            )
        offset += step

    elapsed = time.monotonic() - began

    # ── 边界去重：同一句在相邻两片都出现时，只保留后一片的那句 ──────────
    sentences = _dedupe_boundary_sentences(
        sentences, chunk_seconds=chunk_seconds, overlap_seconds=overlap_seconds
    )

    full_text = normalize_text("".join(s.text for s in sentences))
    full_corrected = text_corrected_of(full_text, table)

    from liveclip.glossary import annotate

    hits = annotate(full_corrected, table)
    return AsrResult(
        source=str(audio),
        model_id=model_id,
        audio_duration_s=total_seconds,
        sentences=tuple(sentences),
        text=full_text,
        text_corrected=full_corrected,
        elapsed_s=elapsed,
        canonical_hits=sum(1 for h in hits if h.is_canonical),
        wrong_hits=sum(1 for h in hits if not h.is_canonical),
    )


def _dedupe_boundary_sentences(
    sentences: list[Sentence],
    *,
    chunk_seconds: float = 0.0,
    overlap_seconds: float = 0.0,
) -> list[Sentence]:
    """去掉分片边界处的重复句。

    **现象**（实测）：一句跨过片边界的句子，会在**相邻两片里各被识别一次**。
    - 前一片的那份是**被片边界切断的半句**（``end`` 紧贴片尾）
    - 后一片的那份是**完整句**（它有前置重叠区 ⇒ 识别得更全，``end`` 更靠后）

    ⇒ **丢弃前一片的半句、保留后一片的完整句**。
    ⚠️ **不丢内容**：后一片的完整句**包含**前半句的全部内容
    （实测逐字核对过）⇒ 丢弃不会造成内容损失。

    **判据**（三条同时满足）：
    1. 前一句的 ``end`` **紧贴某个片尾**（差 < 1 秒）⇒ 它被切断了
    2. 两句**真交叠**（区间相交，不是仅仅靠得近）
    3. 后一句的 ``end`` **更靠后**（说明它更完整）

    ⚠️ **为什么用时间而不是文本相似度**：主播**真的重复说同一句话**（复读）
    是真实内容，不该被删 —— 但复读的两句**时间不交叠** ⇒ 天然豁免。
    ⚠️ **为什么必须真交叠**：说话节奏快时相邻两句可能只隔 0.06 秒，
    若用「间隙 < 0.5 秒」判交叠，会把**正常的相邻句**也误判成重复
    （实测会丢掉一半文本）。

    :param sentences: 全部句子（可乱序）
    :return: 去重后的句列表（按时间排序、序号重排）
    """
    ordered = sorted(sentences, key=lambda s: (s.start, s.end))
    boundaries = _chunk_boundaries(
        total_end=max((s.end for s in ordered), default=0.0),
        chunk_seconds=chunk_seconds,
        overlap_seconds=overlap_seconds,
    )

    kept: list[Sentence] = []
    for sentence in ordered:
        if kept and _is_boundary_duplicate(kept[-1], sentence, boundaries):
            # 前一句是被切断的半句 ⇒ 丢掉它，保留当前这句（更完整）
            kept.pop()
        kept.append(sentence)

    return [
        Sentence(
            index=index,
            start=sentence.start,
            end=sentence.end,
            text=sentence.text,
            text_corrected=sentence.text_corrected,
            char_timestamps=sentence.char_timestamps,
        )
        for index, sentence in enumerate(kept, start=1)
    ]


def _chunk_boundaries(
    *,
    total_end: float,
    chunk_seconds: float,
    overlap_seconds: float,
) -> tuple[float, ...]:
    """算出每片的结束时刻（绝对秒）。

    与 :func:`transcribe_chunks` 的推进逻辑一致：第 k 片从
    ``k * (chunk - overlap)`` 开始、到 ``k * (chunk - overlap) + chunk`` 结束。
    """
    if chunk_seconds <= 0:
        return ()
    step = chunk_seconds - overlap_seconds
    if step <= 0:
        return ()
    boundaries: list[float] = []
    offset = 0.0
    while offset < total_end:
        # ⚠️ 片尾 = 片起点 + 片长（不是片起点）—— 下一片的起点才是 offset + step
        boundaries.append(offset + chunk_seconds)
        offset += step
    return tuple(boundaries)


def _is_boundary_duplicate(
    previous: Sentence,
    current: Sentence,
    boundaries: tuple[float, ...],
) -> bool:
    """判断「前一句是片边界的切断半句、当前句是它的完整版」。

    **判据**（三条同时满足）：
    1. 前一句的 end **紧贴某个片尾**（差 < 1 秒）⇒ 它被片边界截断了
    2. 当前句的 start **落在前一句区间内**（盖住了被截断的尾巴）
    3. 当前句的 end **更靠后**（说明它更完整）
    """
    # 1) 前一句的 end 紧贴某个片尾
    if not any(abs(previous.end - b) < 1.0 for b in boundaries):
        return False

    # 2) 当前句盖住了前一句被截断的尾巴
    if current.start >= previous.end - 0.01:
        return False

    # 3) 当前句更完整
    return current.end > previous.end + 0.01


def text_corrected_of(text: str, glossary: Glossary | None = None) -> str:
    """词表层校正后的文本（便捷入口）。"""
    return correct_text(text, glossary)


def _merge_words(words: list[Any]) -> list[tuple[str, int, int]]:
    """把 ``words`` 里的连续英文字符合并成完整单词。

    **为什么需要**：FunASR 的 ``words`` 字段是**逐字对齐**的（实测 747 项 ↔
    747 个时间戳），但**英文被按字母拆开**（``hello`` → ``h``/``e``/``l``/``l``/``o``），
    而 ``text`` 里是完整单词 ⇒ 直接对齐会错位。

    :param words: FunASR 的 ``words`` 字段
    :return: ``[(token 文本, 首个 word 下标, 末个 word 下标), ...]``
    """
    tokens: list[tuple[str, int, int]] = []
    index = 0
    while index < len(words):
        word = str(words[index])
        if word.isascii() and word.isalpha():
            end = index
            buffer = ""
            while end < len(words):
                candidate = str(words[end])
                if not (candidate.isascii() and candidate.isalpha()):
                    break
                buffer += candidate
                end += 1
            tokens.append((buffer, index, end - 1))
            index = end
        else:
            tokens.append((word, index, index))
            index += 1
    return tokens


def _align_char_timestamps(
    text: str,
    words: list[Any] | None,
    timestamps: list[Any],
) -> list[tuple[int, int] | None] | None:
    """把「token 级时间戳」展开成「字符级时间戳」。

    **对齐契约**（实测 8/8 chunk 全等）：把 ``words`` 里的连续英文字符合并后，
    拼出的字符流与 ``text`` **去掉空格后的字符串逐字相等**。
    ⇒ 用这个契约做校验，对不上就返回 ``None``（调用方退化为整段一句）。

    :param text: 已去 rich 标签的原始文本
    :param words: FunASR 的 ``words`` 字段（``None`` = 不可用）
    :param timestamps: 与 ``words`` 等长的逐项 ``[[start_ms, end_ms], ...]``
    :return: 与 ``text`` 等长的 ``[(start_ms, end_ms) | None, ...]``；失败返回 ``None``
    """
    if not words or len(words) != len(timestamps):
        return None

    tokens = _merge_words(words)
    stream = "".join(token[0] for token in tokens)
    text_no_space = text.replace(" ", "")
    if stream != text_no_space:
        return None

    # token → 时间戳区间
    token_spans: list[tuple[int, int]] = []
    for _token_text, first, last in tokens:
        try:
            start_ms = int(timestamps[first][0])
            end_ms = int(timestamps[last][1])
        except (TypeError, ValueError, IndexError):
            return None
        token_spans.append((start_ms, end_ms))

    # 文本字符 → 时间戳（空格无时间戳）
    # ⚠️ 一个 token 可能是**多字符**（英文单词）⇒ 整词共享同一个时间区间
    # （首个 word 的 start ~ 末个 word 的 end），并**按 token 的字符数消费文本**。
    aligned: list[tuple[int, int] | None] = []
    token_index = 0
    token_remaining = len(tokens[0][0]) if tokens else 0
    for char in text:
        if char == " ":
            aligned.append(None)
            continue
        if token_index >= len(token_spans):
            return None
        aligned.append(token_spans[token_index])
        token_remaining -= 1
        if token_remaining <= 0:
            token_index += 1
            token_remaining = len(tokens[token_index][0]) if token_index < len(tokens) else 0
            # 文本还有非空格字符但 token 已用尽 ⇒ 对齐失败
            if token_index >= len(token_spans) and any(c != " " for c in text[len(aligned) :]):
                return None
    return aligned


def _build_sentences(
    text: str,
    timestamps: list[Any],
    table: Glossary,
    words: list[Any] | None = None,
    *,
    time_limit_ms: int | None = None,
) -> tuple[Sentence, ...]:
    """把逐字时间戳合并成句级。

    **逐字时间戳对齐**：优先用 FunASR 的 ``words`` 字段做 token→时间戳映射
    （见 :func:`_align_char_timestamps`）；不可用时退化为「``text`` 字符 ↔
    ``timestamp`` 逐项一一对应」的旧口径。

    ⚠️ **旧口径在中英混说时会失效** —— ``text`` 里 ``hello`` 占 5 个字符、
    ``timestamp`` 里却拆成 5 项，但英文词数与汉字数不同 ⇒ 长度不等 ⇒
    退化为「整段一句」（实测 180s 的 chunk 只出 1 个巨型句，句边界完全失效）。

    :param text: 已去 rich 标签的原始文本
    :param timestamps: 逐项 ``[[start_ms, end_ms], ...]``
    :param table: 术语表（校正用）
    :param words: FunASR 的 ``words`` 字段（``None`` = 不用）
    :param time_limit_ms: **只保留 end 不超过这个毫秒的字符** —— 用于分片时
        把「下一片起点之前」的内容切出来（片内相对毫秒）。``None`` = 不截断
    """
    aligned = _align_char_timestamps(text, words, timestamps)
    if aligned is None:
        # 旧口径：字符数与时间戳数必须严格相等
        chars = list(text)
        if not timestamps or len(timestamps) != len(chars):
            # 退化为整段一句（对齐失败 ⇒ 字级时间戳置空）
            start = _ts_start(timestamps)
            end = _ts_end(timestamps)
            return (
                Sentence(
                    index=1,
                    start=start,
                    end=end,
                    text=text,
                    text_corrected=correct_text(text, table),
                    char_timestamps=None,
                ),
            )
        aligned = [(int(ts[0]), int(ts[1])) for ts in timestamps]

    # 分片截断：只保留「下一片起点之前」的字符 ⇒ 各片内容天然不交叠
    if time_limit_ms is not None:
        cut = 0
        for index, span in enumerate(aligned):
            if span is not None and span[1] > time_limit_ms:
                break
            cut = index + 1
        text = text[:cut]
        aligned = aligned[:cut]

    sentences: list[Sentence] = []
    buf: list[str] = []
    # 与 buf 逐字对齐的字级时间戳（空格 = None）—— 切句时按句带走
    buf_spans: list[tuple[int, int] | None] = []
    buf_start_ms: int | None = None
    buf_end_ms: int | None = None

    for char, span in zip(text, aligned, strict=True):
        if span is None:
            # 空格：进文本但不进时间轴
            buf.append(char)
            buf_spans.append(None)
            continue
        if buf_start_ms is None:
            buf_start_ms = span[0]
        buf_end_ms = span[1]
        buf.append(char)
        buf_spans.append((span[0], span[1]))

        if char in _SENTENCE_END:
            chunk = "".join(buf)
            sentences.append(
                Sentence(
                    index=len(sentences) + 1,
                    start=round((buf_start_ms or 0) / 1000.0, 3),
                    end=round((buf_end_ms or 0) / 1000.0, 3),
                    text=chunk,
                    text_corrected=correct_text(chunk, table),
                    char_timestamps=tuple(buf_spans),
                )
            )
            buf = []
            buf_spans = []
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
                char_timestamps=tuple(buf_spans),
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
