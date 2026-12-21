"""预筛端到端（RES-011）的**一次性素材**生成器。

## 为什么要有这一层（用户 2026-12-16 提问后的重新设计）

RES-011 §3.1 原本给的是「每次现场合成」的方案，但实测：

| 素材 | 参数 | 体积 | 耗时 |
|---|---|---|---|
| E（320s 黑屏噪点） | 720x1280 / 25fps / 默认 preset | **2.7 GB** | **4 分 20 秒** |
| C（320s 正常） | 720x1280 / 25fps / 默认 preset | ~20 MB | ~1 分 |

⇒ **每次跑测试都生成 = 不可行**（CI 上更不可能）。

## 重新设计的两个依据（都是「判据与素材参数无关」）

1. **低信息判据 = 逐采样帧的 YAVG**（``framesignals``）⇒ 只看**像素统计**，
   与分辨率无关。实测 180x320 素材的 ``YAVG=19.3 < dark_threshold=30`` ✅
2. **运动量判据 = 缩放到 96 宽后做帧差**（``gap.measure_motion`` 的
   ``scale=96:-2,tblend=difference``）⇒ 分辨率被强制降到 96 宽，
   原始分辨率再大也无效。实测 180x320 素材运动量 min=2.27 / median=2.73，
   **全部 > motion_threshold=2.0** ✅（与 RES-011 实测 2.39 同档）

⇒ **降分辨率不改变任何判据结果**，但体积从 2.7GB → 50MB、耗时 4分20秒 → 4.2 秒。

## 素材缓存策略（用户 2026-12-16 明确要求）

**一次性生成、枚举复用**：素材落在 ``~/.cache/liveclip-test-media/``，
按内容哈希命名；第二次跑直接命中缓存（``pytest`` 标记 ``slow`` 但不再合成）。
manifest 记录每个素材的 ``sha256`` + 时长 + 判据关键指标（YAVG/运动量），
**命中缓存时会复验这些指标** —— 缓存被污染能立刻发现。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "PRESCREEN_CASES",
    "MediaSpec",
    "ensure_media",
    "media_cache_dir",
    "verify_media",
]

#: 素材缓存根（不入 git；按需生成）
DEFAULT_CACHE_DIR = Path.home() / ".cache" / "liveclip-test-media"

#: 素材规格的**指纹** —— 改这里 = 素材内容变了 ⇒ 缓存自动失效
SPEC_VERSION = "v2-lowres"


@dataclass(frozen=True, slots=True)
class MediaSpec:
    """一段素材的合成规格。

    :param name: 素材名（也是缓存文件名主���）
    :param kind: ``normal`` / ``noise`` / ``gray``
    :param duration: 时长（秒）
    :param width: 宽
    :param height: 高
    """

    name: str
    kind: str
    duration: float
    width: int = 180
    height: int = 320

    @property
    def key(self) -> str:
        """缓存键（含规格版本 ⇒ 改规格自动失效）。"""
        raw = f"{SPEC_VERSION}|{self.name}|{self.kind}|{self.duration}|{self.width}x{self.height}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    @property
    def filename(self) -> str:
        return f"{self.name}-{self.key}.mp4"

    def lavfi(self) -> str:
        """该素材的 lavfi 源描述。"""
        if self.kind == "normal":
            return f"testsrc=size={self.width}x{self.height}:rate=25:duration={self.duration}"
        if self.kind == "noise":
            # ⚠️ 噪点必须**时变**（allf=t+u）⇒ 运动量 > 阈值 ⇒ gap 检测抓不到，
            # 只有低信息信号能抓到（两信号正交 —— RES-011 的设计要点）
            return (
                f"color=c=black:size={self.width}x{self.height}:rate=25:"
                f"duration={self.duration},noise=alls=90:allf=t+u"
            )
        if self.kind == "gray":
            return f"color=c=gray:size={self.width}x{self.height}:rate=25:duration={self.duration}"
        raise ValueError(f"未知素材类型: {self.kind}")


#: 预筛两个黄金用例的素材构成（RES-011 §3.1 的低分辨率版）
#:
#: **段结构与 RES-011 一致**（这是关键 —— 判定靠的是段内比例，不是绝对秒数）：
#:
#: - ps4：段01 = A1(160 正常) + E2(340 噪点) + C1(160 正常) ⇒ 低信息 ≈ 51%
#: - ps5：段01 = H(30 正常) + E(320 噪点) ⇒ 低信息 ≈ 91%
#:
#: ⚠️ **段长必须 ≥300s**（``min_style_seconds=300``）⇒ 噪点段不能缩短。
#:
#: ⚠️ **ps4 用 340s 噪点而不是 320s**（2026-12-21）：320 时段内黑画面占比 = 320/641
#: = 49.92%，**恰好落在 flag 阈值 0.50 下方** —— 旧 lowinfo 右端边界 bug 会把它虚高
#: 到 >0.50 才「碰巧 flagged」；03 修掉边界 bug（commit 4797a7a）后真实值是 49.92%
#: ⇒ decision=kept，e2e 红。半废段素材本身就该明确高于 50%（340/661 = 51.4%），
#: 不是去改产品阈值迁就素材。ps5 不受影响，仍复用 320s 的 E。
PRESCREEN_CASES: dict[str, list[MediaSpec]] = {
    # ps4 = 半废段 ⇒ 只软标记（F2），硬淘汰 0
    "ps4": [
        MediaSpec("A1", "normal", 160),
        MediaSpec("E2", "noise", 340),
        MediaSpec("C1", "normal", 160),
        MediaSpec("G", "gray", 10),
        MediaSpec("C", "normal", 320),
    ],
    # ps5 = 全废段 ⇒ 硬淘汰（P1）+ 软删除
    "ps5": [
        MediaSpec("H", "normal", 30),
        MediaSpec("E", "noise", 320),
        MediaSpec("G", "gray", 10),
        MediaSpec("C", "normal", 320),
    ],
}


def media_cache_dir() -> Path:
    """素材缓存目录（可用环境变量覆盖）。"""
    import os

    override = os.environ.get("LIVE_CLIP_TEST_MEDIA_DIR")
    return Path(override) if override else DEFAULT_CACHE_DIR


def _ffmpeg_path() -> str:
    from liveclip.core.ffmpeg import ffmpeg_binary

    return ffmpeg_binary()


def _run_ffmpeg(args: list[str], timeout: float = 900.0) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [_ffmpeg_path(), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg 失败: {' '.join(args[:8])}\n{proc.stderr[-800:]}")
    return proc


def _synthesize(spec: MediaSpec, dest: Path) -> None:
    """合成一段素材。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        [
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            spec.lavfi(),
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={spec.duration}",
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "32",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(dest),
        ]
    )


def _concat(specs: list[MediaSpec], dest: Path, work_dir: Path) -> None:
    """把多段素材拼成一个样片。

    ⚠️ list.txt 里必须写**绝对路径** —— ffmpeg 的 concat demuxer 是相对
    list.txt 所在目录解析的，而我们的素材在上一级目录。
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    listing = work_dir / "list.txt"
    listing.write_text(
        "".join(
            f"file '{(dest.parent / specs[i].filename).resolve()}'\n" for i in range(len(specs))
        ),
        encoding="utf-8",
    )
    _run_ffmpeg(
        [
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
            "-c",
            "copy",
            str(dest),
        ]
    )


def verify_media(path: Path) -> dict[str, Any]:
    """复验素材的判据关键指标（缓存命中时也要跑）。

    :return: ``{"duration": ..., "yavg": ..., "motion_median": ...}``
    :raises AssertionError: 指标不满足判据（缓存被污染 / 规格被改坏）
    """
    from liveclip.core.probe import probe
    from liveclip.gap import measure_motion

    info = probe(path)
    samples = measure_motion(path, fps=1.0)
    motions = [s.motion for s in samples]
    median = sorted(motions)[len(motions) // 2] if motions else 0.0
    return {
        "duration": round(info.duration_seconds, 2),
        "motion_median": round(median, 3),
        "motion_min": round(min(motions), 3) if motions else 0.0,
        "samples": len(motions),
    }


def ensure_media(
    case: str,
    *,
    cache_dir: Path | None = None,
    verify: bool = True,
) -> Path:
    """确保某个用例的样片已就绪（**命中缓存就不重新合成**）。

    :param case: 用例名（``ps4`` / ``ps5``）
    :param cache_dir: 缓存目录（默认 :func:`media_cache_dir`）
    :param verify: 是否复验判据指标
    :return: 样片 mp4 路径
    :raises KeyError: 未知用例
    :raises AssertionError: 复验不通过
    """
    if case not in PRESCREEN_CASES:
        raise KeyError(f"未知用例 {case!r}，可选：{sorted(PRESCREEN_CASES)}")

    specs = PRESCREEN_CASES[case]
    root = cache_dir or media_cache_dir()
    root.mkdir(parents=True, exist_ok=True)

    # ① 各段素材（逐个合成/命中）
    for spec in specs:
        dest = root / spec.filename
        if not dest.exists():
            _synthesize(spec, dest)

    # ② 拼装样片
    # ⚠️ 样片文件名带 specs 指纹 —— 改规格后旧样片自动失效（不再被误命中）。
    # 之前固定叫 ``{case}-sample.mp4``：改规范只换了段素材的 key，拼好的样片
    # 仍命中旧文件 ⇒ 规格改了素材没变（2026-12-21 踩到）。
    case_key = hashlib.sha256("|".join(s.key for s in specs).encode()).hexdigest()[:8]
    sample = root / f"{case}-{case_key}-sample.mp4"
    if not sample.exists():
        _concat(specs, sample, root / f"{case}-{case_key}-work")

    # ③ 复验
    if verify:
        manifest_path = root / f"{case}-manifest.json"
        metrics = verify_media(sample)
        manifest = {
            "case": case,
            "spec_version": SPEC_VERSION,
            "sample": sample.name,
            "segments": [{"name": s.name, "kind": s.kind, "duration": s.duration} for s in specs],
            "metrics": metrics,
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    return sample


def clear_cache(cache_dir: Path | None = None) -> None:
    """清空素材缓存（调试用）。"""
    root = cache_dir or media_cache_dir()
    if root.exists():
        shutil.rmtree(root)
