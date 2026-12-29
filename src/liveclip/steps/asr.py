"""步骤：A-2a 本地 ASR 转写（SenseVoice-Small）。

**纯本地推理，零云端调用、零付费。**

流程：

```
data/raw/<unit_id>/<unit_id>.mp4        ← 整场回放（上游）
  │ ① 抽音频（ffmpeg → 16k 单声道 wav）
  ▼
data/work/<unit_id>/audio/<unit_id>.wav
  │ ② 转写（SenseVoice，output_timestamp=True → 逐字时间戳）
  │ ③ 逐字时间戳合并成句级 + STD-005 词表层校正
  ▼
data/work/<unit_id>/segments/transcript.json   ← 本步骤产出（**落盘一次、四处只读**）
```

**为什么整场一次**：四处消费（口播理解 / 句边界 / 文案引原话 / hashtag）
都需要**全场时间戳**（ADR-019 决策 2「一次转写全场」）。逐段转写还得再做偏移对齐。

**A-2a 不做理解、不判款、不生成** —— 只产出带时间戳的转写文本。
判断交给 A-2b（LLM 理解）。
"""

from __future__ import annotations

from pathlib import Path

from liveclip.asr import AsrError, extract_audio, transcribe_chunks, write_transcript
from liveclip.core.config import AsrConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.glossary import load_glossary

__all__ = ["TRANSCRIPT_NAME", "run"]

#: 转写结果文件名（场次内 ``segments/`` 下）
TRANSCRIPT_NAME = "transcript.json"


def run(ws: Workspace, cfg: AsrConfig, report: ReportWriter) -> StepOutcome:
    """跑 A-2a 本地 ASR 转写。

    :param ws: 落盘根（场次内聚）
    :param cfg: 本步骤配置（模型 ID 等全在 config.toml）
    :param report: 报告写入器
    """
    # ── 特性开关（Q-3）────────────────────────────────────────────────
    if not cfg.enabled:
        report.warning("asr", "disabled", "A-2a 已关闭（asr.enabled=false），跳过")
        return StepOutcome(
            status="ok",
            exit_code=0,
            message="A-2a 已关闭，跳过（asr.enabled=false）",
        )

    session_id = ws.session_id
    source = ws.raw / f"{session_id}.mp4"
    if not source.exists():
        raise HardFailure(f"缺少回放文件 {source}，请先跑 download 步骤")

    audio = ws.audio / f"{session_id}.wav"
    out_path = ws.segments / TRANSCRIPT_NAME

    # ── ① 抽音频 ──────────────────────────────────────────────────────
    try:
        extract_audio(source, audio, sample_rate=cfg.sample_rate)
    except AsrError as exc:
        raise HardFailure(f"抽取音频失败：{exc}") from exc

    # ── ②③ 转写 + 句级切分 + 术语校正 ─────────────────────────────────
    glossary = load_glossary(Path(cfg.glossary_path) if cfg.glossary_path else None)
    try:
        result = transcribe_chunks(
            audio,
            model_id=cfg.model_id,
            glossary=glossary,
            use_itn=cfg.use_itn,
            batch_size_s=cfg.batch_size_s,
            seed=cfg.seed,
            chunk_seconds=cfg.chunk_seconds,
            overlap_seconds=cfg.overlap_seconds,
        )
    except AsrError as exc:
        raise HardFailure(f"ASR 转写失败：{exc}") from exc
    finally:
        # 中间 wav 默认即用即删（不留大文件）
        if not cfg.keep_audio and audio.exists():
            audio.unlink()

    write_transcript(result, out_path)

    report.success(
        "asr",
        session_id,
        f"转写完成：{len(result.sentences)} 句，"
        f"正词命中 {result.canonical_hits}、残留错词 {result.wrong_hits}",
        elapsed_s=round(result.elapsed_s, 2),
    )

    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=(out_path,),
        message=(
            f"转写 {len(result.sentences)} 句（{result.audio_duration_s:.0f}s 音频，"
            f"耗时 {result.elapsed_s:.1f}s，正词命中 {result.canonical_hits}）"
        ),
    )
