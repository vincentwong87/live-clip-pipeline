"""时间轴换算 —— ASR 解码音频轴 ↔ ``raw.mp4`` 容器 PTS 轴（B-3 / ADR-050）。

**为什么需要**（ADR-050 决策 1 + 取证 `archive/spikes/spike_two_bug_verify.py`）：

``raw.mp4`` 由 HLS 的 ts 分片 concat 合并而来，容器 PTS 轴比 ASR 解码音频轴长
约 0.5%，且漂移**不是全场平滑线性** —— 每个 ts 分片边界叠加 ~+24ms 台阶
（台阶式累积，逐边界 1~68ms 随机分布）。片内帧间隔恒定（干净线性），只有片边界
有台阶 ⇒ 用**逐片 offset 映射表**（帧级 <42.7ms）把两个轴对齐。

两个轴：

- **容器 PTS 轴**：concat 合并后的容器时间戳。``plan.json`` 的 ``segment.start``
  （``gap.py`` 用 ``pts_time``）、``cut_range`` 的 ``-ss`` 走这条轴。
- **解码音频轴**：ASR 解码出的真实样本时间。``transcript.json`` 的
  ``sentence.start/end`` 走这条轴。

本模块是**全项目唯一的时间轴换算真源**（ADR-050 决策 3）：别处不得重复实现。
纯计算 + 简单 IO（不 import 任何业务模块；PyAV 只在生成/读取时局部 import）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

__all__ = [
    "Timeline",
    "TimelineBuildError",
    "TimelinePart",
    "build_timeline",
    "convert_sentences",
    "load_timeline",
    "timeline_path_for",
]

#: 落盘浮点保留位数（微秒级，远细于帧级 42.7ms）
_ROUND = 6


class TimelineBuildError(RuntimeError):
    """逐片映射表生成失败（调用方如 ``fetch_hls`` 捕获后不阻断主流程）。"""


@dataclass(frozen=True, slots=True)
class TimelinePart:
    """一个 ts 分片在两条轴上的区间。

    :param index: 分片序号（``seg_XXXXX.ts`` 的 ``XXXXX``）
    :param decoded_start_s: 该片第一帧的解码音频轴起点（累积样本秒）
    :param decoded_end_s: 该片解码音频轴终点（= 下一片的 ``decoded_start_s``）
    :param pts_start_s: 该片第一帧在容器轴上的 PTS（首片即 ``first_audio_pts``）
    :param pts_end_s: 该片在容器轴上的结束 PTS（末帧 PTS + 片内帧间隔外推；
        与下一片 ``pts_start_s`` 的差就是分片边界的「台阶」）
    :param packet_count: 该片音频包数（= 帧数）
    """

    index: int
    decoded_start_s: float
    decoded_end_s: float
    pts_start_s: float
    pts_end_s: float
    packet_count: int = 0


@dataclass(frozen=True, slots=True)
class Timeline:
    """读自 ``raw/<id>.mp4.timeline.json`` 的逐片映射表。"""

    session_id: str
    sample_rate: int
    samples_per_frame: int
    parts: tuple[TimelinePart, ...]  # 按 decoded_start_s 升序

    def to_container_pts(self, decoded_s: float) -> float:
        """解码音频轴秒 → 容器 PTS 轴秒（片内线性插值 + 边界 clamp）。

        - ``decoded_s <= 首片起点``（含负数）→ clamp 到首片 ``pts_start_s``；
        - ``decoded_s >= 末片终点`` → clamp 到末片 ``pts_end_s``；
        - 其余：定位到 ``decoded_start_i <= decoded_s < decoded_start_{i+1}``
          的片，片内线性插值。
        """
        parts = self.parts
        if not parts:
            return decoded_s
        first = parts[0]
        if decoded_s <= first.decoded_start_s:
            return first.pts_start_s
        last = parts[-1]
        if decoded_s >= last.decoded_end_s:
            return last.pts_end_s
        for i, part in enumerate(parts):
            d_next = parts[i + 1].decoded_start_s if i + 1 < len(parts) else part.decoded_end_s
            if decoded_s < d_next:
                span = d_next - part.decoded_start_s
                if span <= 0:
                    return part.pts_start_s
                t = (decoded_s - part.decoded_start_s) / span
                return part.pts_start_s + t * (part.pts_end_s - part.pts_start_s)
        return last.pts_end_s

    def to_decoded_s(self, container_pts: float) -> float:
        """容器 PTS 轴秒 → 解码音频轴秒（反方向片内线性插值 + 边界 clamp）。

        - ``container_pts <= 首片 pts_start_s`` → 首片 ``decoded_start_s``；
        - ``container_pts >= 末片 pts_end_s`` → 末片 ``decoded_end_s``；
        - 落在两片之间的「台阶间隙」→ 归下一片起点（与上一片终点同值，单调连续）。
        """
        parts = self.parts
        if not parts:
            return container_pts
        if container_pts <= parts[0].pts_start_s:
            return parts[0].decoded_start_s
        last = parts[-1]
        if container_pts >= last.pts_end_s:
            return last.decoded_end_s
        for i, part in enumerate(parts):
            if container_pts < part.pts_start_s:
                return part.decoded_start_s
            if container_pts < part.pts_end_s:
                span_p = part.pts_end_s - part.pts_start_s
                if span_p <= 0:
                    return part.decoded_start_s
                t = (container_pts - part.pts_start_s) / span_p
                d_next = parts[i + 1].decoded_start_s if i + 1 < len(parts) else part.decoded_end_s
                return part.decoded_start_s + t * (d_next - part.decoded_start_s)
        return last.decoded_end_s


def timeline_path_for(raw_path: Path) -> Path:
    """时间轴映射表路径：``<raw>.timeline.json``（与 raw 同目录）。"""
    return raw_path.with_name(raw_path.name + ".timeline.json")


def convert_sentences(sentences: Iterable[Any], timeline: Timeline | None) -> tuple[Any, ...]:
    """把句级时间戳（音频轴 ``start/end``）批量换算到容器轴（ADR-050 决策 3 注入用）。

    对 frozen dataclass（``TranscriptSentence`` / ``SentenceSpan`` /
    ``MaterialSentence``）用 ``dataclasses.replace`` 生成新对象、保持原类型。
    ``timeline is None`` ⇒ 原样返回（降级恒等，调用方负责告警）。
    """
    if timeline is None:
        return tuple(sentences)
    return tuple(
        replace(
            sentence,
            start=timeline.to_container_pts(sentence.start),
            end=timeline.to_container_pts(sentence.end),
        )
        for sentence in sentences
    )


def load_timeline(raw_path: Path) -> Timeline | None:
    """读 ``<raw>.timeline.json``；不存在 / 损坏 / 字段缺失 → ``None``（调用方降级）。

    ⚠️ 不抛异常 —— 降级契约（ADR-050）：``None`` ⇒ 调用方跳过换算（恒等，现状行为）
    + 告警，不得阻断主流程。
    """
    path = timeline_path_for(raw_path)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return _timeline_from_payload(payload)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def _timeline_from_payload(payload: Any) -> Timeline | None:
    if not isinstance(payload, dict):
        return None
    sample_rate = int(payload["sample_rate"])
    samples_per_frame = int(payload["samples_per_frame"])
    if sample_rate <= 0 or samples_per_frame <= 0:
        return None
    raw_parts = payload.get("parts")
    if not isinstance(raw_parts, list) or not raw_parts:
        return None
    parts: list[TimelinePart] = []
    for row in raw_parts:
        if not isinstance(row, dict):
            return None
        parts.append(
            TimelinePart(
                index=int(row["index"]),
                decoded_start_s=float(row["decoded_start_s"]),
                decoded_end_s=float(row["decoded_end_s"]),
                pts_start_s=float(row["pts_start_s"]),
                pts_end_s=float(row["pts_end_s"]),
                packet_count=int(row.get("packet_count", 0) or 0),
            )
        )
    parts.sort(key=lambda p: p.decoded_start_s)
    for part in parts:
        if part.decoded_end_s < part.decoded_start_s:
            return None
    return Timeline(
        session_id=str(payload.get("session_id", "") or ""),
        sample_rate=sample_rate,
        samples_per_frame=samples_per_frame,
        parts=tuple(parts),
    )


def _part_sort_key(path: Path) -> tuple[int, str]:
    stem = path.stem
    if stem.startswith("seg_"):
        try:
            return int(stem[4:]), path.name
        except ValueError:
            pass
    return -1, path.name


def _part_index(path: Path) -> int:
    key = _part_sort_key(path)[0]
    return key if key >= 0 else -1


def build_timeline(raw_path: Path, parts_dir: Path, out_path: Path) -> Timeline:
    """从已合并的 ``raw.mp4`` + ``.parts/`` 分片生成逐片映射表，落 ``out_path``。

    生成算法（复用 ``archive/spikes/spike_drift_linearity.py`` 已跑通的方法）：

    1. PyAV demux ``seg_*.ts`` 逐片数**音频包数**（零解码）。
    2. 每片解码时长 = 包数 × ``samples_per_frame`` / ``sample_rate``，累积得
       ``decoded_start_s`` / ``decoded_end_s``。
    3. PyAV 解码 ``raw.mp4`` 音频流逐帧取 PTS，按「累积包数的帧索引」定位每个
       片的首帧 / 末帧容器 PTS → ``pts_start_s``；``pts_end_s`` = 末帧 PTS +
       片内平均帧间隔（片内线性外推；末帧与下一片首帧的差即边界台阶）。
    4. 落 ``out_path``（原子替换）。

    :raises TimelineBuildError: 分片缺失 / 无音频流 / 包数与解码帧数不一致等
    """
    import av

    if not raw_path.exists():
        raise TimelineBuildError(f"raw 不存在：{raw_path}")
    if not parts_dir.is_dir():
        raise TimelineBuildError(f"分片目录不存在：{parts_dir}")
    part_files = sorted(parts_dir.glob("seg_*.ts"), key=_part_sort_key)
    if not part_files:
        raise TimelineBuildError(f"分片目录里没有 seg_*.ts：{parts_dir}")

    # ① 逐片数音频包（只看容器包，不解码）
    part_counts: list[tuple[int, int]] = []
    for path in part_files:
        try:
            with av.open(str(path)) as container:
                if not container.streams.audio:
                    raise TimelineBuildError(f"分片无音频流：{path.name}")
                audio = container.streams.audio[0]
                count = sum(1 for pkt in container.demux(audio) if pkt.pts is not None)
        except TimelineBuildError:
            raise
        except Exception as exc:
            raise TimelineBuildError(f"读分片失败 {path.name}：{exc}") from exc
        if count > 0:
            part_counts.append((_part_index(path), count))
    if not part_counts:
        raise TimelineBuildError("所有分片的音频包数都是 0")

    # ② 读 raw.mp4 音频流：采样率 / 帧长 + 逐帧 PTS（按解码帧计，含 priming 对齐）
    try:
        with av.open(str(raw_path)) as container:
            if not container.streams.audio:
                raise TimelineBuildError(f"raw 无音频流：{raw_path}")
            audio = container.streams.audio[0]
            codec = audio.codec_context
            sample_rate = int(codec.sample_rate or getattr(audio, "rate", 0) or 0)
            samples_per_frame = int(getattr(codec, "frame_size", 0) or 0)
            raw_tb = audio.time_base
            if raw_tb is None:
                raise TimelineBuildError(f"raw 音频流缺 time_base：{raw_path}")
            time_base = float(raw_tb)
            pts_list: list[float] = []
            for frame in container.decode(audio):
                if frame.pts is None:
                    continue
                pts_list.append(float(frame.pts) * time_base)
                if samples_per_frame <= 0:
                    samples_per_frame = int(frame.samples)
                if sample_rate <= 0:
                    sample_rate = int(frame.sample_rate)
    except TimelineBuildError:
        raise
    except Exception as exc:
        raise TimelineBuildError(f"解码 raw 音频失败：{exc}") from exc
    if sample_rate <= 0 or samples_per_frame <= 0:
        raise TimelineBuildError(
            f"拿不到音频流参数（sample_rate={sample_rate}, frame_size={samples_per_frame}）"
        )

    total_packets = sum(count for _, count in part_counts)
    if len(pts_list) != total_packets:
        raise TimelineBuildError(
            f"分片音频包总数（{total_packets}）≠ raw 解码音频帧数（{len(pts_list)}）"
        )

    # ③ 逐片映射：decoded 累积区间 ↔ 容器 PTS 区间
    frame_size_s = samples_per_frame / sample_rate
    parts: list[TimelinePart] = []
    cursor = 0
    for index, count in part_counts:
        start_frame = cursor
        end_frame = cursor + count
        decoded_start_s = start_frame * frame_size_s
        decoded_end_s = end_frame * frame_size_s
        pts_start_s = pts_list[start_frame]
        pts_last_s = pts_list[end_frame - 1]
        # 片内平均帧间隔（片内是干净线性）；单片片退化为标称帧长
        local_step = (pts_last_s - pts_start_s) / (count - 1) if count > 1 else frame_size_s
        pts_end_s = pts_last_s + local_step
        parts.append(
            TimelinePart(
                index=index,
                decoded_start_s=round(decoded_start_s, _ROUND),
                decoded_end_s=round(decoded_end_s, _ROUND),
                pts_start_s=round(pts_start_s, _ROUND),
                pts_end_s=round(pts_end_s, _ROUND),
                packet_count=count,
            )
        )
        cursor = end_frame

    timeline = Timeline(
        session_id=raw_path.stem,
        sample_rate=sample_rate,
        samples_per_frame=samples_per_frame,
        parts=tuple(parts),
    )

    payload = {
        "session_id": timeline.session_id,
        "sample_rate": timeline.sample_rate,
        "samples_per_frame": timeline.samples_per_frame,
        "parts": [
            {
                "index": part.index,
                "decoded_start_s": part.decoded_start_s,
                "decoded_end_s": part.decoded_end_s,
                "pts_start_s": part.pts_start_s,
                "pts_end_s": part.pts_end_s,
                "packet_count": part.packet_count,
            }
            for part in timeline.parts
        ],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(out_path.name + ".tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(out_path)
    return timeline
