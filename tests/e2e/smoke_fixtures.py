"""smoke 测试的 fixture 构造器（最小但真实可跑）。

## 设计原则

**照真实产物的 schema 造，不照想象造** —— schema 取自真实 session
``7716544547778398996``（``data/sessions/.../segments/copy.json``、
``data/recut/.../match/match_result.json`` 等），字段名/层级完全对齐。

**最小可跑**：只造 1 个组 / 1 条成片，够驱动整条链路即可。造太多会让
smoke 变慢，且一旦失败难定位。

## 各产物的依赖关系（2.0 recut 线）

```
raw/<session>.mp4              ← lavfi 合成（真视频，trim15 按全局秒切它）
segments/analysis_llm.json     ← dense 区间（**相对段起点秒**）+ 卖点词
segments/plan.json             ← ledger.segments（段起点 = segment_starts 来源）
segments/transcript.json       ← sentences（卖点词要在句子里出现才命中）
segments/copy.json             ← 文案条目（package / cover 都读它）
recut/<session>/quality_checklist.json ← 质检清单 verdict（放行判据）
recut/<session>/scoring/quality_score.json ← 评分（match 的上游）
recut/<session>/match/match_result.json ← 匹配结果（params.mode 必填！）
```

⚠️ ``match_result.json`` 的 ``params.mode`` 必填 —— ``_check_resume_match_mode``
会比对它与 ``config.toml [steps.match].mode``，不一致直接报错退出。
"""

from __future__ import annotations

import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "DENSE_GROUP_LONG",
    "DENSE_GROUP_SHORT",
    "DENSE_LONG_RANGE",
    "DENSE_SHORT_RANGE",
    "GROUP_STYLE_INDEX",
    "SESSION",
    "SmokeFixture",
    "build_dense_fixture",
    "build_fixture",
]

#: 假场次 ID（不用真实 ID，避免误碰真实账本）
SESSION = "smoke_session_001"

#: 造的组号（match 的 group_id == copy 的 style_index == 精剪文件名 groupNN）
GROUP_STYLE_INDEX = 1

#: 款号（必须与 match_result 里的 sku 一致，cover 靠它找商品图）
_GALLERY_SKU = "SMOKE-SKU-001"

#: dense 两段布局：组 1 的锚定子句总时长 1.2s（< 默认地板 10s ⇒ 跳过），
#: 组 2 的总时长 11.4s（≥ 地板 ⇒ 出片）。两个 dense 区间相隔 2s，dense fixture
#: 会把 ``[steps.grouping].gap_seconds`` 调到 0.5 ⇒ 切成两组（复用同一段源视频）。
DENSE_SHORT_RANGE = (1.0, 3.0)
DENSE_LONG_RANGE = (5.0, 19.0)
DENSE_GROUP_SHORT = 1
DENSE_GROUP_LONG = 2

#: 卖点词（必须同时出现在 analysis 的 selling_points 和 transcript 句子里，
#: 否则 plan_trim_windows 匹配不上 → 精剪窗口为空 → 组被跳过）
_SELLING_POINTS = ("香云纱", "盘扣", "真丝")


@dataclass(frozen=True, slots=True)
class SmokeFixture:
    """造好的场次工作区。

    :param root: ``data`` 根（相当于 ``args.root``）
    :param session: 场次 ID
    :param config: config.toml 路径
    :param group_start: 组起始绝对秒
    :param group_end: 组结束绝对秒
    :param gallery_dir: 临时款图库目录（cover 打桩后从这里找商品图）
    """

    root: Path
    session: str
    config: Path
    group_start: float
    group_end: float
    gallery_dir: Path

    @property
    def session_dir(self) -> Path:
        return self.root / "sessions" / self.session

    @property
    def segments_dir(self) -> Path:
        return self.session_dir / "segments"

    @property
    def raw_dir(self) -> Path:
        return self.session_dir / "raw"

    @property
    def recut_dir(self) -> Path:
        return self.root / "recut" / self.session

    @property
    def packaged_dir(self) -> Path:
        return self.session_dir / "clips" / "_packaged"

    @property
    def source_video(self) -> Path:
        return self.raw_dir / f"{self.session}.mp4"


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    import json

    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _make_source_video(ffmpeg_path: str, dest: Path, duration: float) -> Path:
    """用 lavfi 合成源视频（带音轨，trim15 要按秒切）。

    ⚠️ 音轨必须有 —— trim15concat 的静音检测（``min_silence_dur``）依赖它。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_path,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=size=320x240:rate=25:duration={duration}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={duration}",
        "-shortest",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=False)
    if proc.returncode != 0 or not dest.exists():
        raise RuntimeError(f"合成源视频失败: {proc.stderr[-500:]}")
    return dest


def _write_real_jpeg(dest: Path) -> Path:
    """用 lavfi 合成一张真 JPEG（占位字节会被 ffmpeg 拒绝）。"""
    import subprocess

    from liveclip.core.ffmpeg import ffmpeg_binary

    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            ffmpeg_binary(),
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=green:s=320x320:d=1",
            "-frames:v",
            "1",
            str(dest),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0 or not dest.exists():
        dest.write_bytes(b"\xff\xd8\xff\xe0stub-product-jpeg")
    return dest


def build_fixture(
    root: Path,
    config: Path,
    ffmpeg_path: str,
    *,
    # ⚠️ **视频别太长** —— upload_prepare 的「封面烧帧」会用 libx265 重编码
    # 整条视频（实测 40s 视频 = 13.5s 编码）。smoke 要的是接线正确，
    # 不是压测性能 ⇒ 20s 足够（组 5→20s，三个卖点各占 ~5s）。
    video_duration: float = 20.0,
    group_start: float = 2.0,
    group_end: float = 18.0,
) -> SmokeFixture:
    """造一个完整的 smoke 场次。

    :param root: ``data`` 根目录
    :param config: 仓库 config.toml 路径（只读 —— 复制到临时目录并追加
        ``[accounts.smoke_account]`` 后给子进程用）
    :param ffmpeg_path: imageio-ffmpeg 的二进制路径
    :param video_duration: 源视频时长
    :param group_start: 组起始绝对秒
    :param group_end: 组结束绝对秒
    """
    # 临时 config 副本：真实 config.toml + 测试专用账号段
    # （ADR-048：``--account`` 必须是 ``[accounts.<name>]`` 配置 key，缺段硬报错 EXIT_USAGE）
    config_text = config.read_text(encoding="utf-8")
    loaded_accounts = tomllib.loads(config_text).get("accounts", {})
    accounts = loaded_accounts if isinstance(loaded_accounts, dict) else {}
    if "smoke_account" not in accounts:
        config_text = (
            config_text.rstrip("\n")
            + "\n\n# e2e 临时账号（ADR-048：--account 必须是 [accounts.<name>] 配置 key）\n"
            + '[accounts.smoke_account]\nplatform = "tiktok"\n'
        )
    fixture_config = root.parent / "config.smoke.toml"
    fixture_config.write_text(config_text, encoding="utf-8")

    # 临时款图库 —— cover 的商品图来源（不打桩就会读真实 data/cache/feishu_img）
    gallery_dir = root / "cache" / "feishu_img"
    gallery_dir.mkdir(parents=True, exist_ok=True)
    # ⚠️ 必须是**真 JPEG** —— 它会被烧进成片（burn step），占位字节会让 ffmpeg 失败
    _write_real_jpeg(gallery_dir / f"{_GALLERY_SKU}.jpg")

    fixture = SmokeFixture(
        root=root,
        session=SESSION,
        config=fixture_config,
        group_start=group_start,
        group_end=group_end,
        gallery_dir=gallery_dir,
    )

    # ① 源视频
    _make_source_video(ffmpeg_path, fixture.source_video, video_duration)

    # ② plan.json —— ledger.segments 决定 segment_starts（dense 相对秒的基准）
    _write_json(
        fixture.segments_dir / "plan.json",
        {
            "ledger": {
                "replay_id": SESSION,
                "total_duration": video_duration,
                "workspace_id": "default",
                "segments": [
                    {
                        "style_code": "",
                        "start": 0.0,
                        "end": video_duration,
                        "duration": video_duration,
                        "title": "",
                    }
                ],
            },
            "unmatched": [],
            "warnings": [],
        },
    )

    # ③ analysis_llm.json —— dense 区间是**相对段起点秒**（段起点=0 ⇒ 绝对秒）
    _write_json(
        fixture.segments_dir / "analysis_llm.json",
        {
            "source": "smoke",
            "model": "MiniMax-M3.1-Flash",
            "segments": [
                {
                    "segment_id": 1,
                    "dense_ranges": [
                        {
                            "start": group_start,
                            "end": group_end,
                            "selling_points": list(_SELLING_POINTS),
                        }
                    ],
                }
            ],
        },
    )

    # ④ transcript.json —— 句子里必须**含卖点词**（否则卖点匹配不上 → 无窗口）
    sentences = []
    step = (group_end - group_start) / (len(_SELLING_POINTS) + 1)
    for i, point in enumerate(_SELLING_POINTS):
        s = group_start + i * step
        e = s + step - 0.4
        sentences.append(
            {
                "start": round(s, 3),
                "end": round(e, 3),
                "text": f"这件{point}的设计很有讲究",
                "text_corrected": f"这件{point}的设计很有讲究",
            }
        )
    # 末尾补一句长句（覆盖「吸附句边界」逻辑）
    sentences.append(
        {
            "start": round(group_end - 0.3, 3),
            "end": round(group_end, 3),
            "text": "整体 版型 是 宽松 直筒 穿着 很 舒适",
            "text_corrected": "整体 版型 是 宽松 直筒 穿着 很 舒适",
        }
    )
    _write_json(
        fixture.segments_dir / "transcript.json",
        {
            "source": "smoke",
            "model_id": "smoke",
            "audio_duration_s": video_duration,
            "summary": {"sentence_count": len(sentences)},
            "text": "".join(str(s["text"]) for s in sentences),
            "text_corrected": "".join(str(s["text_corrected"]) for s in sentences),
            "sentences": sentences,
        },
    )

    # ⑤ copy.json —— 文案条目（package / cover 读它）
    _write_json(
        fixture.segments_dir / "copy.json",
        [
            {
                "style_index": GROUP_STYLE_INDEX,
                "style_code": "",
                "segment_id": 1,
                "start": group_start,
                "end": group_end,
                "title": "香云纱盘扣上衣，宽松直筒",
                "description": "真丝面料，宽松直筒版型，日常通勤都合适。",
                "hashtags": ["香云纱", "真丝", "盘扣"],
                "specific_tag": "盘扣",
                "basis": [
                    {
                        "start": group_start,
                        "end": group_end,
                        "claim": "主播讲到这件香云纱的盘扣工艺。",
                    }
                ],
                "risk_flags": [],
                "term_fixes": [],
            }
        ],
    )

    # ⑥ quality_checklist.json —— 放行判据的 verdict 来源
    _write_json(
        fixture.recut_dir / "quality_checklist.json",
        {
            "generated_at": "2026-01-01 00:00:00",
            "params": {
                "gap_seconds": 50.0,
                "max_group_duration": 60.0,
                "min_selling_points": 3,
            },
            "source": {"segments_dir": str(fixture.segments_dir)},
            "counts": {
                "dense_units": 1,
                "groups": 1,
                "kept": 1,
                "orphans": 0,
                "candidates": 1,
                "by_verdict": {"✅ 自动放行": 1},
            },
            "totals": {"input_s": group_end - group_start, "output_s": group_end - group_start},
            "notes": [],
            "checklist": [
                {
                    "group": GROUP_STYLE_INDEX,
                    "group_id": GROUP_STYLE_INDEX,
                    "verdict": "✅ 自动放行",
                    "duration": round(group_end - group_start, 2),
                }
            ],
        },
    )

    # ⑦ scoring/quality_score.json —— match 的上游产物
    _write_json(
        fixture.recut_dir / "scoring" / "quality_score.json",
        {
            "generated_at": "2026-01-01T00:00:00+08:00",
            "step": "scoring",
            "probe": False,
            "note": "smoke fixture",
            "params": {"gap_seconds": 50.0, "max_group_duration": 60.0},
            "ledger_note": "smoke",
            "scores": [
                {
                    "group_id": GROUP_STYLE_INDEX,
                    "group_range": [group_start, group_end],
                    "sku": "",
                    "verdict": "✅ 自动放行",
                    "duration": round(group_end - group_start, 2),
                    "raw": {},
                }
            ],
        },
    )

    # ⑧ match/match_result.json —— ⚠️ params.mode 必填（resume 校验要读它）
    _write_json(
        fixture.recut_dir / "match" / "match_result.json",
        {
            "generated_at": "2026-01-01T00:00:00+08:00",
            "session": SESSION,
            "model": "MiniMax-M4",
            "params": {
                "mode": "llm",
                "labels_source": "",
                "top_n": 7,
                "frame_interval": 1.0,
                "reasoning_effort": "low",
                "max_tokens": 8000,
            },
            "groups": [
                {
                    "group_id": GROUP_STYLE_INDEX,
                    "final_score": 90.0,
                    "assignment": {"status": "confirmed", "sku": _GALLERY_SKU},
                    "confidence": "高",
                    "reason": "smoke fixture",
                    "video_description": "象牙白长袖立领衬衫式上衣，宽松直筒廓形。",
                    "selected_frames": [1],
                    "cover_frame": 1,
                    "cover_sec": None,
                    "cover_desc": "smoke",
                    "no_match": False,
                    "retried": False,
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "reasoning_tokens": 10,
                        "cached_tokens": 0,
                        "total_tokens": 130,
                    },
                }
            ],
            "dedup": {"dropped": [], "kept": [GROUP_STYLE_INDEX]},
            "usage_total": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 130},
        },
    )

    return fixture


def build_dense_fixture(
    root: Path,
    config: Path,
    ffmpeg_path: str,
) -> SmokeFixture:
    """构造 **dense 风格** e2e 夹具（复用 :func:`build_fixture` 的合成媒体）。

    在标准 fixture 之上把上游产物改成「两组 dense」布局：

    - 组 1（``DENSE_GROUP_SHORT``）：三句各 0.4s ⇒ 锚定总时长 1.2s
      （< 默认 ``dense_min_out_seconds=10.0``）⇒ trim15 应跳过；
    - 组 2（``DENSE_GROUP_LONG``）：三句各 3.8s ⇒ 锚定总时长 11.4s
      （≥ 10.0）⇒ trim15 应产出精剪成片；
    - 两区间相隔 2s，把 ``[steps.grouping].gap_seconds`` 调成 0.5 ⇒ 切成两组
      （**不分段源视频**：仍复用 20s 合成视频）。

    同时补齐 scoring dense 分支需要的 ``quality_checklist.json`` 字段
    （``final_duration`` / ``selling_points`` / ``group_range`` 等）与
    两组 ``copy.json`` / ``quality_score.json`` / ``match_result.json``。
    """
    fixture = build_fixture(root, config, ffmpeg_path)

    # ① 切组 gap 调小（两个 dense 区间 2s 间隔 < 50 ⇒ 默认会并成一组）
    config_text = fixture.config.read_text(encoding="utf-8")
    replaced = config_text.replace("gap_seconds = 50.0", "gap_seconds = 0.5", 1)
    if replaced == config_text:
        raise RuntimeError("config.toml 里找不到 `gap_seconds = 50.0` —— dense fixture 无法缩 gap")
    fixture.config.write_text(replaced, encoding="utf-8")

    # ② analysis_llm.json —— 两个 dense 区间（各 3 个卖点，均非孤组）
    _write_json(
        fixture.segments_dir / "analysis_llm.json",
        {
            "source": "smoke",
            "model": "MiniMax-M3.1-Flash",
            "segments": [
                {
                    "segment_id": 1,
                    "dense_ranges": [
                        {
                            "start": DENSE_SHORT_RANGE[0],
                            "end": DENSE_SHORT_RANGE[1],
                            "selling_points": list(_SELLING_POINTS),
                        },
                        {
                            "start": DENSE_LONG_RANGE[0],
                            "end": DENSE_LONG_RANGE[1],
                            "selling_points": list(_SELLING_POINTS),
                        },
                    ],
                }
            ],
        },
    )

    # ③ transcript.json —— 短组 3×0.4s（总 1.2s）/ 长组 3×3.8s（总 11.4s）
    def _sentence(start: float, end: float, point: str) -> dict[str, object]:
        text = f"这件{point}的设计很有讲究"
        return {
            "start": round(start, 3),
            "end": round(end, 3),
            "text": text,
            "text_corrected": text,
        }

    sentences: list[dict[str, object]] = [
        _sentence(1.0, 1.4, _SELLING_POINTS[0]),
        _sentence(1.5, 1.9, _SELLING_POINTS[1]),
        _sentence(2.0, 2.4, _SELLING_POINTS[2]),
        _sentence(5.0, 8.8, _SELLING_POINTS[0]),
        _sentence(9.0, 12.8, _SELLING_POINTS[1]),
        _sentence(13.0, 16.8, _SELLING_POINTS[2]),
    ]
    _write_json(
        fixture.segments_dir / "transcript.json",
        {
            "source": "smoke",
            "model_id": "smoke",
            "audio_duration_s": 20.0,
            "summary": {"sentence_count": len(sentences)},
            "text": "".join(str(s["text"]) for s in sentences),
            "text_corrected": "".join(str(s["text_corrected"]) for s in sentences),
            "sentences": sentences,
        },
    )

    # ④ quality_checklist.json —— 两组（补齐 scoring 消费的字段）
    checklist: list[dict[str, object]] = []
    for group_id, (start, end) in (
        (DENSE_GROUP_SHORT, DENSE_SHORT_RANGE),
        (DENSE_GROUP_LONG, DENSE_LONG_RANGE),
    ):
        span = round(end - start, 2)
        checklist.append(
            {
                "group": group_id,
                "group_id": group_id,
                "verdict": "✅ 自动放行",
                "duration": span,
                "final_duration": span,
                "unit_count": 1,
                "selling_points": list(_SELLING_POINTS),
                "group_range": [start, end],
                "input_duration": span,
                "saved_seconds": 0.0,
            }
        )
    _write_json(
        fixture.recut_dir / "quality_checklist.json",
        {
            "generated_at": "2026-01-01 00:00:00",
            "params": {
                "gap_seconds": 0.5,
                "max_group_duration": 60.0,
                "min_selling_points": 3,
            },
            "source": {"segments_dir": str(fixture.segments_dir)},
            "counts": {
                "dense_units": 2,
                "groups": 2,
                "kept": 2,
                "orphans": 0,
                "candidates": 2,
                "by_verdict": {"✅ 自动放行": 2},
            },
            "totals": {
                "input_s": sum(end - start for start, end in (DENSE_SHORT_RANGE, DENSE_LONG_RANGE)),
                "output_s": sum(
                    end - start for start, end in (DENSE_SHORT_RANGE, DENSE_LONG_RANGE)
                ),
            },
            "notes": [],
            "checklist": checklist,
        },
    )

    # ⑤ copy.json —— 两组（标题源；package 解耦用例会在测试里删掉它）
    rows: list[dict[str, object]] = []
    for group_id, (start, end) in (
        (DENSE_GROUP_SHORT, DENSE_SHORT_RANGE),
        (DENSE_GROUP_LONG, DENSE_LONG_RANGE),
    ):
        rows.append(
            {
                "style_index": group_id,
                "style_code": "",
                "segment_id": 1,
                "start": start,
                "end": end,
                "title": f"香云纱盘扣上衣{group_id}",
                "description": "真丝面料，宽松直筒版型。",
                "hashtags": ["香云纱", "真丝", "盘扣"],
                "specific_tag": "盘扣",
                "basis": [{"start": start, "end": end, "claim": "主播讲到盘扣工艺。"}],
                "risk_flags": [],
                "term_fixes": [],
            }
        )
    _write_json(fixture.segments_dir / "copy.json", rows)

    # ⑥ scoring/quality_score.json —— 两组（scoring 重跑前的占位；package 直接跑也要它）
    _write_json(
        fixture.recut_dir / "scoring" / "quality_score.json",
        {
            "generated_at": "2026-01-01T00:00:00+08:00",
            "step": "scoring",
            "probe": False,
            "note": "smoke fixture",
            "params": {"gap_seconds": 0.5, "max_group_duration": 60.0},
            "ledger_note": "smoke",
            "scores": [
                {
                    "group_id": group_id,
                    "group_range": [start, end],
                    "sku": "",
                    "verdict": "✅ 自动放行",
                    "duration": round(end - start, 2),
                    "raw": {},
                }
                for group_id, (start, end) in (
                    (DENSE_GROUP_SHORT, DENSE_SHORT_RANGE),
                    (DENSE_GROUP_LONG, DENSE_LONG_RANGE),
                )
            ],
        },
    )

    # ⑦ match/match_result.json —— 两组都 confirmed（款号同图库款，便于 cover）
    match_payload: dict[str, object] = {
        "generated_at": "2026-01-01T00:00:00+08:00",
        "session": SESSION,
        "model": "MiniMax-M4",
        "params": {
            "mode": "llm",
            "labels_source": "",
            "top_n": 7,
            "frame_interval": 1.0,
            "reasoning_effort": "low",
            "max_tokens": 8000,
        },
        "groups": [
            {
                "group_id": group_id,
                "final_score": 90.0,
                "assignment": {"status": "confirmed", "sku": _GALLERY_SKU},
                "confidence": "高",
                "reason": "smoke fixture",
                "video_description": "象牙白长袖立领衬衫式上衣，宽松直筒廓形。",
                "selected_frames": [1],
                "cover_frame": 1,
                "cover_sec": None,
                "cover_desc": "smoke",
                "no_match": False,
                "retried": False,
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "reasoning_tokens": 10,
                    "cached_tokens": 0,
                    "total_tokens": 130,
                },
            }
            for group_id in (DENSE_GROUP_SHORT, DENSE_GROUP_LONG)
        ],
        "dedup": {"dropped": [], "kept": [DENSE_GROUP_SHORT, DENSE_GROUP_LONG]},
        "usage_total": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 130},
    }
    _write_json(fixture.recut_dir / "match" / "match_result.json", match_payload)

    return fixture
