"""环节 3 包装：开拍 ``smartedit`` → 下载成片 → 本地标题覆盖（ADR-012）。

**链路定式**（ADR-012 决策 1）：

```
① chat 分析（0 豆）        ← 上游（不在本模块）
② 本地 ffmpeg 精确切（0 豆）  ← 上游（环节 2）
③ smartedit 包装（8 豆）   ← 本模块
④ 本地标题覆盖（0 豆）      ← 本模块
```

**四条硬要求**（交接文档 §1.2）：

1. ``smartedit`` **不传** ``--template-material-id`` —— 模板随机
   （用户 2026-12-08 定：锁一个未经比选的模板是伪确定性）。
2. **顺序提交，不并发**。单条失败立即停下 —— 不能让 5 条里已经扣了 3 条
   才发现问题（ADR-013 决策 6 Step 6）。
3. 标题覆盖矩形 **必须可配置**，不能 hard code —— 随机模板下标题区位置不同
   （STD-006 §2.1）。
4. **提交前必须能 dry-run** —— ``smartedit`` 扣费在提交时、不可退。

**记账时机 = 覆盖成功之后**（ADR-013 决策 6 Step 6）：
失败不记账，允许重试。否则失败会留下假记录，导致后续误判为「已剪过」而漏剪。

**⚠️ HTTP 504 的坑**（交接文档 §5）：``smartedit`` 超时后 CLI 会警告
「可能已被接受」⇒ **必须先查会话是否已建，再决定是否重发**。直接重发可能重复扣费。
本模块因此把「提交」与「等待结果」分成两步，``wait_timeout`` 到了就返回
``submitted`` 状态（交由调用方查会话），**不自动重发**。

纯计算 + CLI 调用模块：不含落盘策略决策，落盘由调用方决定。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from liveclip.core.meta import MediaMeta, write_media_meta
from liveclip.download import remove_tree

__all__ = [
    "KaipaiError",
    "PackageError",
    "PackageResult",
    "TitleOverlay",
    "build_title_overlay_args",
    "compute_template_version",
    "download_artifact",
    "extract_frames",
    "load_submitted",
    "package_clip",
    "record_submitted",
    "smartedit_args",
    "submit_smartedit",
    "wait_for_artifact",
    "write_meta_sidecar",
]


class PackageError(RuntimeError):
    """环节 3 包装失败。"""


class KaipaiError(PackageError):
    """``kaipai`` CLI 调用失败。"""


# ══════════════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class TitleOverlay:
    """标题覆盖矩形与样式（STD-006 §2.1）。

    **必须可配置** —— 随机模板下标题行数/字号/位置都不同，
    写死矩形会导致覆盖不到（ADR-012 决策 4 残留风险）。

    坐标基于**输出分辨率**（``smartedit`` 实测输出 1080×1920）。
    默认值给保守的小高度 —— 底条会遮主播面部上缘
    （ADR-012 决策 4：300px 底条遮住 15.6% 画面）。

    :param x: 底条左边距（像素）
    :param y: 底条上边距（像素）
    :param width: 底条宽度（像素）
    :param height: 底条高度（像素）。**保守值，别遮脸**
    :param fontfile: 字体文件路径
    :param title_size: 主标题字号
    :param subtitle_size: 副标题字号
    :param title_color: 主标题颜色（RRGGBB）
    :param subtitle_color: 副标题颜色（RRGGBB）
    :param title_y: 主标题基线纵坐标（None = 底条内自动居中）
    :param subtitle_y: 副标题基线纵坐标（None = 底条内自动居中）
    :param draw_box: True = 画黑色底条；False = **只用描边字覆盖**。

        ⚠️ **默认 False**（用户 2026-12-08 定：「不用黑色矩形框就好了」）。理由：
        - 底条 300px 遮画面 15.6%，会遮主播面部上缘（ADR-012 决策 4 残留问题）
        - 随机模板下标题行数/位置不可预知，底条容易盖不全还留残影
        - 描边字（``borderw``）能精确盖住原字，不遮画面

        📌 **封面不再是「开拍随剪辑附送」**（2026-12-09 实测纠正）：
        开拍 ``smartedit`` 契约里**没有任何封面参数**；``tool`` 只有修复/移除。
        封面必须**单独调用** ``chat``（选帧 + 提示词）才会产出，且首次调用会停在
        「提案」确认点（CLI ``reply --approve`` 报 ``no pending interrupt``），
        需在提示词里显式写「不需要提案，直接生成」才跳过。
        ⇒ 本地描边字覆盖与开拍 chat 封面是**两条独立路线**，不是同一件事。
    """

    x: int = 100
    y: int = 140
    width: int = 940
    height: int = 300
    draw_box: bool = False
    fontfile: str = "/System/Library/Fonts/STHeiti Medium.ttc"
    title_size: int = 110
    subtitle_size: int = 96
    title_color: str = "white"
    subtitle_color: str = "0xFFE08A"
    title_y: int | None = 165
    subtitle_y: int | None = 305

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "fontfile": self.fontfile,
            "title_size": self.title_size,
            "subtitle_size": self.subtitle_size,
            "title_color": self.title_color,
            "subtitle_color": self.subtitle_color,
            "title_y": self.title_y,
            "subtitle_y": self.subtitle_y,
        }


@dataclass(frozen=True, slots=True)
class PackageResult:
    """一次包装的结果。

    :param status: ``packaged`` = 成功并已记账 / ``submitted`` = 已提交但未拿到成片
        （需要查会话，**不能重发**）/ ``dry_run`` = 只做了预检 /
        ``dropped`` = 成片时长低于下限，**判异常直接丢弃**（2.1 B-2：不记账、
        不产出、不停批）/ ``failed`` = 失败
    :param clip_path: 原切片
    :param output_path: 成片路径（``submitted`` 时为 None）
    :param meta_path: 同名元数据路径（``submitted`` / ``dry_run`` 时为 None）
    :param ledger_key: 台账 key
    :param recorded: 是否已写台账
    :param session_id: kaipai 会话 ID
    :param task_ids: kaipai 任务 ID
    :param message: 人类可读说明
    """

    status: str
    clip_path: Path
    output_path: Path | None = None
    meta_path: Path | None = None
    ledger_key: str = ""
    recorded: bool = False
    session_id: str | None = None
    task_ids: tuple[str, ...] = field(default_factory=tuple)
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("packaged", "dry_run")

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "clip_path": str(self.clip_path),
            "output_path": str(self.output_path) if self.output_path else None,
            "meta_path": str(self.meta_path) if self.meta_path else None,
            "ledger_key": self.ledger_key,
            "recorded": self.recorded,
            "session_id": self.session_id,
            "task_ids": list(self.task_ids),
            "message": self.message,
        }


# ══════════════════════════════════════════════════════════════════════════
# smartedit 调用
# ══════════════════════════════════════════════════════════════════════════


def smartedit_args(
    clip: Path,
    *,
    enable_quick_cut: int = 1,
    lang: str = "zh-Hans",
    template_material_id: str | None = None,
    dry_run: bool = False,
) -> list[str]:
    """生成 ``kaipai smartedit`` 的参数。

    **默认不传 ``--template-material-id``** —— 模板随机
    （用户 2026-12-08 定，ADR-012 决策 4 / STD-006 §2）。
    需要可复现时才显式传。

    :param dry_run: True 时加 ``--validate-only``（本地预检，不认证不上传不提交）
    """
    args = [
        "kaipai",
        "smartedit",
        "--video-file",
        str(clip),
        "--enable-quick-cut",
        str(enable_quick_cut),
        "--lang",
        lang,
    ]
    if template_material_id:
        args += ["--template-material-id", template_material_id]
    if dry_run:
        args.append("--validate-only")
    return args


def _ffmpeg_binary() -> str:
    """定位 ffmpeg 二进制。

    **刻意不 import ``liveclip.ffmpeg``** —— plan §3.1 规定原语层
    「纯计算 / IO，无状态，**零互相 import**」。
    """
    import os

    override = os.environ.get("LIVE_CLIP_FFMPEG")
    if override:
        return override
    try:
        import imageio_ffmpeg
    except ImportError as exc:  # pragma: no cover - 依赖缺失属于环境错误
        raise PackageError(
            "imageio-ffmpeg 未安装，无法调用 ffmpeg；请用 `uv sync` 安装依赖"
        ) from exc
    return str(imageio_ffmpeg.get_ffmpeg_exe())


def _run_cli(
    args: Sequence[str],
    *,
    timeout: float = 600.0,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """跑一次 CLI。"""
    try:
        return subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            cwd=str(cwd) if cwd else None,
        )
    except subprocess.TimeoutExpired as exc:
        raise KaipaiError(f"CLI 超时（{timeout}s）：{' '.join(args[:2])}") from exc
    except FileNotFoundError as exc:
        raise KaipaiError(f"找不到可执行文件：{args[0]}") from exc
    except OSError as exc:
        raise KaipaiError(f"CLI 执行失败：{exc}") from exc


def _parse_event_stream(text: str) -> list[dict[str, Any]]:
    """解析 CLI 输出（每行一个 JSON 值）。

    ``smartedit`` 的 stdout 是「每个 JSON 值一行」或 SSE 记录
    ``{event?, id?, data}``（见 ``kaipai smartedit --help``）。
    """
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            out.append(payload)
    return out


def submit_smartedit(
    clip: Path,
    *,
    enable_quick_cut: int = 1,
    lang: str = "zh-Hans",
    template_material_id: str | None = None,
    dry_run: bool = False,
    timeout: float = 600.0,
) -> tuple[str | None, tuple[str, ...]]:
    """提交一次 ``smartedit``，返回 ``(session_id, task_ids)``。

    :param dry_run: True 时只做本地预检（``--validate-only``），**不扣费**
    :raises KaipaiError: CLI 失败或输出无法解析
    """
    args = smartedit_args(
        clip,
        enable_quick_cut=enable_quick_cut,
        lang=lang,
        template_material_id=template_material_id,
        dry_run=dry_run,
    )
    proc = _run_cli(args, timeout=timeout)
    if proc.returncode != 0:
        raise KaipaiError(
            f"smartedit 失败（退出码 {proc.returncode}）\n"
            f"stdout: {proc.stdout[-500:]}\nstderr: {proc.stderr[-500:]}"
        )

    events = _parse_event_stream(proc.stdout or "")
    session_id = _extract_session_id(events)
    task_ids = _extract_task_ids(events)

    if dry_run:
        return session_id, task_ids

    if not session_id:
        raise KaipaiError(
            f"smartedit 输出里没有会话 ID，无法追踪结果\nstdout: {(proc.stdout or '')[-500:]}"
        )
    return session_id, task_ids


def _extract_session_id(events: Sequence[dict[str, Any]]) -> str | None:
    """从事件流里找会话 ID。"""
    for event in events:
        for key in ("sessionId", "session_id", "roomId", "room_id"):
            value = event.get(key)
            if isinstance(value, str) and value:
                return value
        data = event.get("data")
        if isinstance(data, dict):
            for key in ("sessionId", "session_id", "roomId", "room_id"):
                value = data.get(key)
                if isinstance(value, str) and value:
                    return value
    return None


def _extract_task_ids(events: Sequence[dict[str, Any]]) -> tuple[str, ...]:
    """从事件流里找任务 ID（``execution.result`` 里的真实 Task ID）。"""
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("taskId", "task_id") and isinstance(value, str) and value:
                    if value not in found:
                        found.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for event in events:
        walk(event)
    return tuple(found)


def wait_for_artifact(
    session_id: str,
    task_ids: Sequence[str],
    *,
    timeout: float = 600.0,
    poll_interval: float = 10.0,
) -> str | None:
    """等任务完成，返回成片的 artifact URL。

    **不重发** —— 只查进度。HTTP 504 / 超时都可能意味着服务端已在跑，
    重发会重复扣费（ADR-013 决策 6 Step 6 / 交接文档 §5）。

    :return: artifact URL；超时或未产出返回 None
    """
    import time

    if not task_ids:
        return None

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        proc = _run_cli(
            [
                "kaipai",
                "task-progress",
                "-r",
                session_id,
                "--task-id",
                *task_ids,
            ],
            timeout=min(120.0, max(30.0, timeout)),
        )
        if proc.returncode == 0:
            url = _extract_artifact_url(_parse_event_stream(proc.stdout or ""))
            if url:
                return url
        time.sleep(poll_interval)
    return None


def _extract_artifact_url(events: Sequence[dict[str, Any]]) -> str | None:
    """从事件流里找 A2A Artifact 的下载 URL。"""
    candidates: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("url", "downloadUrl", "download_url") and isinstance(value, str):
                    if value.startswith("http"):
                        candidates.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for event in events:
        walk(event)
    return candidates[0] if candidates else None


def download_artifact(url: str, out_dir: Path, *, timeout: float = 600.0) -> Path:
    """下载成片。

    走 ``kaipai download --url <url> --output-dir <dir>``（读接口，不扣费）。

    ⚠️ **必须返回「刚下载的那个」文件** —— 不能在 ``out_dir`` 里按名字排序取
    第一个 mp4（``_raw/`` 会**累积多个场次/多条的原片**，排序取第一个会拿到
    **别人的旧原片** ⇒ 成片内容与元数据对不上，且幂等身份算错）。
    ⇒ 先下载到临时子目录，再把唯一产物移进 ``out_dir``。

    :raises KaipaiError: 下载失败
    """
    import shutil
    import time

    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = out_dir / f"_dl_{int(time.time() * 1000)}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = _run_cli(
            ["kaipai", "download", "--url", url, "--output-dir", str(tmp_dir)],
            timeout=timeout,
        )
        if proc.returncode != 0:
            raise KaipaiError(f"下载成片失败（退出码 {proc.returncode}）\n{proc.stderr[-500:]}")

        files = sorted(
            p
            for p in tmp_dir.iterdir()
            if p.is_file() and p.suffix.lower() in (".mp4", ".mov", ".mkv")
        )
        if not files:
            raise KaipaiError(f"下载后目录里没有视频文件：{tmp_dir}")

        dest = out_dir / files[0].name
        if dest.exists():
            # 同名不覆盖（旧原片还在）—— 加短后缀区分
            dest = out_dir / f"{files[0].stem}_{uuid4().hex[:8]}{files[0].suffix}"
        shutil.move(str(files[0]), str(dest))
        return dest
    finally:
        # ⚠️ **不用 shutil.rmtree** —— 沙箱 hook 了它，删 >50 个文件时抛
        # ``SystemExit(1)``（穿透 except Exception ⇒ 静默退 1）。
        # 详见 liveclip.download.remove_tree 的 docstring。
        remove_tree(tmp_dir)


# ══════════════════════════════════════════════════════════════════════════
# 标题覆盖
# ══════════════════════════════════════════════════════════════════════════


def build_title_overlay_args(
    source: Path,
    dest: Path,
    title: str,
    subtitle: str = "",
    overlay: TitleOverlay | None = None,
) -> list[str]:
    """生成标题覆盖的 ffmpeg 参数（STD-006 §2.1）。

    **矩形来自配置**，不 hard code —— 随机模板下标题区位置不同。

    :param source: smartedit 成片
    :param dest: 输出
    :param title: 主标题（术语表正词）
    :param subtitle: 副标题
    :param overlay: 覆盖配置
    :raises PackageError: 标题为空
    """
    if not title.strip():
        raise PackageError("标题不能为空 —— 覆盖没有意义")

    cfg = overlay or TitleOverlay()

    filters: list[str] = []
    if cfg.draw_box:
        filters.append(
            f"drawbox=x={cfg.x}:y={cfg.y}:w={cfg.width}:h={cfg.height}:color=black@0.9:t=fill"
        )

    title_y = cfg.title_y if cfg.title_y is not None else cfg.y + 25
    if not cfg.draw_box and overlay is None:
        # 默认配置无底条 ⇒ 用画面顶部起算的坐标（不是"底条内居中"）
        title_y = 120
    filters.append(
        f"drawtext=fontfile={_escape(cfg.fontfile)}:text='{_escape(title)}':"
        f"fontsize={cfg.title_size}:fontcolor={cfg.title_color}:"
        f"x=(w-text_w)/2:y={title_y}:borderw=4"
    )

    if subtitle.strip():
        sub_y = cfg.subtitle_y if cfg.subtitle_y is not None else cfg.y + cfg.height - 40
        if not cfg.draw_box and overlay is None:
            sub_y = 260
        filters.append(
            f"drawtext=fontfile={_escape(cfg.fontfile)}:text='{_escape(subtitle)}':"
            f"fontsize={cfg.subtitle_size}:fontcolor={cfg.subtitle_color}:"
            f"x=(w-text_w)/2:y={sub_y}:borderw=4"
        )

    return [
        _ffmpeg_binary(),
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-vf",
        ",".join(filters),
        "-c:v",
        "libx264",
        "-crf",
        "20",
        "-c:a",
        "copy",
        "-y",
        str(dest),
    ]


def _escape(text: str) -> str:
    """转义 ffmpeg filtergraph 里的特殊字符。

    **冒号与单引号是 filtergraph 的分隔符**，标题里有就会破图。
    """
    return (
        text.replace("\\", "\\\\")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace("%", r"\%")
        .replace(",", r"\,")
    )


def apply_title_overlay(
    source: Path,
    dest: Path,
    title: str,
    subtitle: str = "",
    overlay: TitleOverlay | None = None,
    *,
    timeout: float = 600.0,
) -> Path:
    """执行标题覆盖。

    :raises PackageError: ffmpeg 失败
    """
    args = build_title_overlay_args(source, dest, title, subtitle, overlay)
    proc = _run_cli(args, timeout=timeout)
    if proc.returncode != 0:
        raise PackageError(f"标题覆盖失败（退出码 {proc.returncode}）\n{proc.stderr[-500:]}")
    if not dest.exists():
        raise PackageError(f"标题覆盖未产出文件：{dest}")
    return dest


# ══════════════════════════════════════════════════════════════════════════
# 编排
# ══════════════════════════════════════════════════════════════════════════


def record_submitted(
    out_dir: Path,
    ledger_key: str,
    session_id: str,
    task_ids: Sequence[str],
) -> None:
    """把「已提交未完成」追加落盘到 ``out_dir/_submitted.jsonl``。

    这是**防重复扣豆**的持久化：进程退出后重跑，``--skip-existing`` 据此跳过。
    jsonl 每行一条：``{"ledger_key", "session_id", "task_ids", "submitted_at"}``。
    """
    path = out_dir / "_submitted.jsonl"
    line = {
        "ledger_key": ledger_key,
        "session_id": session_id,
        "task_ids": list(task_ids),
        "submitted_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def load_submitted(out_dir: Path) -> dict[str, dict[str, Any]]:
    """读 ``out_dir/_submitted.jsonl`` → ``{ledger_key: record}``。

    容错：坏行（JSON 解析失败 / 缺字段）**跳过不崩** —— submitted 账本不是
    关键账本（不像 upload.json），坏一行不该让整个 package 崩。
    同 key 多行：**后写覆盖先写**（最后一次提交信息最新）。
    """
    path = out_dir / "_submitted.jsonl"
    if not path.exists():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            lk = str(rec.get("ledger_key", "") or "")
            if lk:
                out[lk] = rec
        except (json.JSONDecodeError, AttributeError, TypeError):
            continue
    return out


def package_clip(
    clip: Path,
    out_dir: Path,
    *,
    ledger_key: str,
    title: str,
    subtitle: str = "",
    sku: str = "",
    platform_title: str = "",
    description: str = "",
    hashtags: Sequence[str] = (),
    specific_tag: str = "",
    apply_overlay: bool = False,
    overlay: TitleOverlay | None = None,
    enable_quick_cut: int = 1,
    lang: str = "zh-Hans",
    template_material_id: str | None = None,
    dry_run: bool = False,
    wait_timeout: float = 600.0,
    raw_clip: Path | None = None,
    ledger_writer: Any = None,
    min_final_duration: float = 3.0,
) -> PackageResult:
    """包装一条切片。

    流程：``smartedit`` → 下载成片 → 标题覆盖 → **成功后**写台账。

    :param clip: 原切片
    :param out_dir: 成片输出目录
    :param ledger_key: 台账 key（``场次ID + 款起始时间戳``，V1 退化方案）
    :param title: **画面标题**（烧进视频的，术语表正词）
    :param subtitle: 画面副标题
    :param sku: 款号。写进台账的 ``sku`` 字段 ——
        **R5 跨场去重靠它**（ADR-013 决策 2.5：人工补的款号让 R5 真能用）
    :param platform_title: **平台标题**（写进元数据的 ``title`` 字段）。
        ⚠️ **与 ``title``（画面标题）是两回事**（spec §3.3）——
        画面标题是模板与 ASR 的产物，平台标题来自环节 2.6 的文案。
        **不给就留空**（不拿画面标题冒充平台标题）
    :param hashtags: **平台话题标签**（环节 2.6 产出）。与画面字幕无关
    :param specific_tag: **视频特有词**（ADR-017 固定 5 格里那 1 个 LLM 产的词）
        —— 单独落 meta，便于核对「固定格 + 特有词」是不是 5 个
    :param apply_overlay: 是否做本地标题覆盖。**默认 False —— 不动画面。**

        ⚠️ **用户 2026-12-08 定：「不要对画面处理」**（无论是加标题还是别的）。
        ⇒ 默认直接用开拍原片；只有明确需要纠错（ASR 认错正词）时才开。

        📌 **2026-12-09 实测纠正**：原先写的「开拍自己的 AI 封面 + ASR 标题本来就挺好」
        **是错的** —— ``smartedit`` 契约无封面参数（见 docs/research/005 §4），
        开拍成片**不带封面**。封面要单独调 ``chat``（选帧 + 提示词）才有，
        属独立环节，不在本函数范围内。ASR 标题识别正确 ≠ 有封面。
    :param overlay: 标题覆盖配置
    :param dry_run: True 时只做本地预检（``--validate-only``），**不扣费不提交**
    :param raw_clip: **复用已有的开拍原片**（本地文件）⇒ **不提交 smartedit、
        不扣豆**，直接拿它当成片源。

        📌 **这是「已提交但没拿到成片」的补救路径**（见下方 ``submitted``
        状态说明）：提交成功、但 ``wait_for_artifact`` 超时没拿到成片时，
        **不能重发**（会重复扣费）—— 人从后台把成片下下来，放进
        ``_packaged/_raw/``，再用这个参数把成片/meta/台账补齐。
    :param ledger_writer: 台账写入回调 ``(key, record) -> None``。
        **只在覆盖成功后调用** —— 失败不记账，允许重试
    :param min_final_duration: **成片时长下限（秒，2.1 B-2）** —— 成片实测
        时长低于此值判异常 **直接丢弃**（返回 ``status="dropped"``，不记账、
        不产出、不停批）；``<= 0`` 关闭该校验。⚠️ 与 prescreen P3 / preselect R6
        是不同阶段的判据，各自独立。
        2026-12-20 由 15s 改为 3s：只兜「完全不可用」废片，卡在剪辑前
        （挑句层 ``_DENSE_MIN_OUT_SECONDS=15s``，B-2）
    :raises PackageError: 任一步失败
    """
    if not clip.exists():
        raise PackageError(f"切片不存在：{clip}")

    # ── 复用已有开拍原片（**零豆**：不提交、不等待、不下载）──────────────
    if raw_clip is not None:
        if not raw_clip.exists():
            raise PackageError(f"要复用的开拍原片不存在：{raw_clip}")
        if dry_run:
            return PackageResult(
                status="dry_run",
                clip_path=clip,
                ledger_key=ledger_key,
                message=f"预检通过（复用原片 {raw_clip.name}，未提交、未扣费）",
            )
        return _finalize_package(
            clip,
            out_dir,
            raw=raw_clip,
            ledger_key=ledger_key,
            title=title,
            subtitle=subtitle,
            sku=sku,
            platform_title=platform_title,
            description=description,
            hashtags=hashtags,
            specific_tag=specific_tag,
            apply_overlay=apply_overlay,
            overlay=overlay,
            enable_quick_cut=enable_quick_cut,
            lang=lang,
            template_material_id=template_material_id,
            ledger_writer=ledger_writer,
            session_id=None,
            task_ids=(),
            min_final_duration=min_final_duration,
        )

    # ── dry-run：只预检，不提交不扣费 ──────────────────────────────────
    if dry_run:
        session_id, task_ids = submit_smartedit(
            clip,
            enable_quick_cut=enable_quick_cut,
            lang=lang,
            template_material_id=template_material_id,
            dry_run=True,
        )
        return PackageResult(
            status="dry_run",
            clip_path=clip,
            ledger_key=ledger_key,
            session_id=session_id,
            task_ids=task_ids,
            message="预检通过（未提交、未扣费）",
        )

    # ── ① smartedit（这一步开始扣费）──────────────────────────────────
    # ⚠️ **submit 的 timeout 也用 wait_timeout** —— 实测提交阶段（上传 + 服务端
    # 开工）也可能超过默认 600s（8 分钟/条：13:38 → 13:46 → 第 3 条撞 600s
    # 被 `_run_cli` 杀掉 ⇒ 日志「CLI 超时（600.0s）：kaipai smartedit」）。
    # 只调 --wait-timeout 不覆盖这一步 ⇒ 必须一起传。
    session_id, task_ids = submit_smartedit(
        clip,
        enable_quick_cut=enable_quick_cut,
        lang=lang,
        template_material_id=template_material_id,
        timeout=wait_timeout,
    )
    # submit_smartedit 在非 dry-run 时保证有 session_id（无则抛错）
    assert session_id is not None

    # ── ② 等成片 ────────────────────────────────────────────────────────
    url = wait_for_artifact(session_id, task_ids, timeout=wait_timeout)
    if url is None:
        # **不重发** —— 可能是服务端仍在跑。重发会重复扣费。
        # ⚠️ 先把「已提交（已扣豆）」落盘 —— 否则进程退出后这条状态丢失，
        # 重跑会再提交再扣费（05 洞 2：submitted 持久化）。
        record_submitted(out_dir, ledger_key, session_id, task_ids)
        return PackageResult(
            status="submitted",
            clip_path=clip,
            ledger_key=ledger_key,
            session_id=session_id,
            task_ids=task_ids,
            message=(
                f"已提交但未在 {wait_timeout:.0f}s 内拿到成片。"
                f"**不要重发** —— 先查 `kaipai history-detail -r {session_id}` "
                "确认任务状态"
            ),
        )

    raw_dir = out_dir / "_raw"
    raw = download_artifact(url, raw_dir)

    return _finalize_package(
        clip,
        out_dir,
        raw=raw,
        ledger_key=ledger_key,
        title=title,
        subtitle=subtitle,
        sku=sku,
        platform_title=platform_title,
        description=description,
        hashtags=hashtags,
        specific_tag=specific_tag,
        apply_overlay=apply_overlay,
        overlay=overlay,
        enable_quick_cut=enable_quick_cut,
        lang=lang,
        template_material_id=template_material_id,
        ledger_writer=ledger_writer,
        session_id=session_id,
        task_ids=task_ids,
        min_final_duration=min_final_duration,
    )


def _finalize_package(
    clip: Path,
    out_dir: Path,
    *,
    raw: Path,
    ledger_key: str,
    title: str,
    subtitle: str,
    sku: str,
    platform_title: str,
    description: str,
    hashtags: Sequence[str],
    specific_tag: str,
    apply_overlay: bool,
    overlay: TitleOverlay | None,
    enable_quick_cut: int,
    lang: str,
    template_material_id: str | None,
    ledger_writer: Any,
    session_id: str | None,
    task_ids: tuple[str, ...],
    min_final_duration: float = 3.0,
) -> PackageResult:
    """**成片落地那一步**：时长下限校验 → 拷贝 → 可选标题覆盖 → 写 meta → 记账。

    ⚠️ **记账时机 = 覆盖成功之后**（ADR-013 决策 6 Step 6）：失败不记账，
    允许重试（否则失败会留下假记录，导致后续误判为「已剪过」而漏剪）。
    """
    # ── ②.5 成片时长下限（2.1 B-2）──────────────────────────────────────
    # ⚠️ 直接调 ``probe``（**不走 ``_probe_duration``** —— 后者把「探测失败」
    # 与「时长 0」都归成 0.0，无法区分）：
    # - probe 抛 ProbeError ⇒ 记 warning，**跳过校验**（宁漏勿杀，不误判）；
    # - probe 成功且 < 下限 ⇒ 返回 ``dropped``：不写台账、不产出成片、不覆盖
    #   （跳过这一条继续下一条，不是失败）。
    if min_final_duration > 0:
        try:
            from liveclip.core.probe import ProbeError, probe
        except ImportError as exc:  # pragma: no cover - 依赖缺失属于环境错误
            print(f"⚠️ 成片时长校验跳过（探测依赖不可用）：{exc}", file=sys.stderr)
        else:
            try:
                info = probe(raw)
            except ProbeError as exc:
                print(f"⚠️ 成片时长校验跳过（探测失败，不误判）：{exc}", file=sys.stderr)
            else:
                duration = info.duration_seconds
                if duration < min_final_duration:
                    return PackageResult(
                        status="dropped",
                        clip_path=clip,
                        ledger_key=ledger_key,
                        message=f"成片时长 {duration:.1f}s < {min_final_duration}s，丢弃",
                    )

    # ── ③ 标题覆盖 ──────────────────────────────────────────────────────
    final = out_dir / f"{ledger_key}.mp4"
    if apply_overlay:
        apply_title_overlay(raw, final, title, subtitle, overlay)
    else:
        # ⚠️ **默认不动画面**（用户 2026-12-08 定）—— 直接用开拍原片。
        # 📌 2026-12-09 纠正：原注释「开拍的 AI 封面与 ASR 标题本就可用」不成立，
        #    开拍成片**不带封面**（smartedit 无封面参数）。封面是独立环节。
        import shutil

        shutil.copyfile(raw, final)

    # ── ③.5 写同名元数据（环节 4 的机械校验输入）────────────────────────
    # ⚠️ **文案取自环节 2.6**（ADR-016 决策 2）：``segments/<id>/copy.json``
    # 按款号 / 款式序号索引。**取不到 ⇒ 留空 + 警告，不编造**
    # （spec §3.3 环节 4：文案为空是警告不是硬失败）。
    meta_platform, meta_item_id, meta_source_id = _unit_from_key(ledger_key)
    meta_path = write_meta_sidecar(
        final,
        clip,
        sku=sku,
        replay_id=meta_source_id or _replay_id_from_key(ledger_key),
        platform=meta_platform,
        source_id=meta_source_id,
        # 快手链路：挂车商品 ID = itemId（ADR-058 决策 2 / ADR-061）；TikTok 仍恒空
        product_id=meta_item_id,
        title=platform_title,
        description=description,
        hashtags=hashtags,
        specific_tag=specific_tag,
        template_version=compute_template_version(
            enable_quick_cut=enable_quick_cut,
            lang=lang,
            template_material_id=template_material_id,
        ),
    )

    # ── ④ 成功才写台账 ──────────────────────────────────────────────────
    recorded = False
    if ledger_writer is not None:
        ledger_writer(
            ledger_key,
            {
                "edited_count": 1,
                "last_edited_at": _today(),
                "clip_paths": [str(final)],
                # ⚠️ **开拍原片路径**（ADR-015 决策 5）。
                # 上传幂等身份 = 原片 hash ⇒ 必须能从台账 key 找回原片。
                # `_raw/` 里的文件名是开拍 artifact ID，**与台账 key 无关**，
                # 所以映射关系必须**在包装时就记下来**，不能靠事后猜。
                "raw_clip_path": str(raw),
                "source_session": _session_of(clip),
                "sku": sku,
            },
        )
        recorded = True

    return PackageResult(
        status="packaged",
        clip_path=clip,
        output_path=final,
        meta_path=meta_path,
        ledger_key=ledger_key,
        recorded=recorded,
        session_id=session_id,
        task_ids=task_ids,
        message=f"包装完成：{final}（元数据 {meta_path.name}）",
    )


def extract_frames(video: Path, times: Sequence[float], out_dir: Path) -> list[Path]:
    """从成片抽几帧（**只用于核对覆盖矩形**，不用于替用户决策）。

    :param times: 抽帧时间点（秒）
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    import subprocess

    ffmpeg = _ffmpeg_binary()
    out: list[Path] = []
    for index, moment in enumerate(times, start=1):
        dest = out_dir / f"frame_{index:02d}_{moment:g}s.jpg"
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{moment:.3f}",
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-y",
                str(dest),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and dest.exists():
            out.append(dest)
    return out


def _today() -> str:
    """今天的日期（ISO）。"""
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%d")


def _session_of(clip: Path) -> str:
    """从切片路径推断场次 ID（``.../<session_id>/...``）。"""
    for part in reversed(clip.parts):
        if part.isdigit() and len(part) == 8:
            return part
    return ""


def _unit_from_key(ledger_key: str) -> tuple[str, str, str]:
    """从台账 key 前缀拆出 ``(platform, item_id, source_id)``（ADR-058 / ADR-060）。

    3.0 前缀 = ``unit_id``（``tt_<replay_id>`` 单段 / ``ks_<itemId>_<videoId>`` 两段）；
    旧数据 key 前缀是裸数字（无平台前缀）或旧快手单段 ``ks_<videoId>`` ⇒ item_id 空串。
    """
    from liveclip.core.workspace import parse_unit_key

    prefix = ledger_key.split("@", 1)[0].strip()
    key = parse_unit_key(prefix)
    return key.platform, key.item_id, key.source_id


def _replay_id_from_key(ledger_key: str) -> str:
    """从台账 key 推断回放 / 素材 ID（兼容旧格式：key 前缀是 ID）。"""
    prefix = ledger_key.split("@", 1)[0].strip()
    _platform, _item_id, source_id = _unit_from_key(ledger_key)
    if source_id and source_id != prefix:
        return source_id
    return prefix if prefix.isdigit() else ""


# ══════════════════════════════════════════════════════════════════════════
# 同名元数据（环节 4 的机械校验输入）
# ══════════════════════════════════════════════════════════════════════════


def compute_template_version(
    *,
    enable_quick_cut: int = 1,
    lang: str = "zh-Hans",
    template_material_id: str | None = None,
    target_duration: tuple[float, float] | None = None,
    subtitle_mode: str = "kaipai-zh",
    copy_source: str = "kaipai-raw",
) -> str:
    """算「配置版本」—— spec §3.5「配置版本变 → 出新版，不覆盖旧版」的依据。

    **Q21 已关闭**：配置版本 = ``hash(开拍 prompt, target-duration, 字幕/模板参数, 文案来源)``。
    这里取该四项的可稳定重算的子集（prompt 本身本轮无输入 —— Q20 文案来源未定），
    哈希前 12 位足够区分版本（只需「能区分版本即可」）。

    ⚠️ **模板随机**：``template_material_id`` 为空时，模板由服务端随机决定
    ⇒ 版本号**不随成片变化**（同一配置产出的成片算同一版本）。这是刻意的：
    版本号标识的是「配置」，不是「这一条成片」。
    """
    payload = json.dumps(
        {
            "enable_quick_cut": enable_quick_cut,
            "lang": lang,
            "template_material_id": template_material_id or "",
            "target_duration": list(target_duration) if target_duration else None,
            "subtitle_mode": subtitle_mode,
            "copy_source": copy_source,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _probe_duration(video: Path) -> float:
    """实测成片时长（秒）。

    ⚠️ **实测不是估算，也不是切前时长** —— 环节 3 判据「成片时长 20–60s」
    量的是**成片**，填切前时长会骗过环节 4 的机械校验。

    探测走 PyAV（``probe.py``）—— imageio-ffmpeg 不带 ffprobe（STD-001）。
    探测失败返回 0.0（调用方记警告，不阻断）。
    """
    try:
        from liveclip.core.probe import ProbeError, probe

        return probe(video).duration_seconds
    except (ProbeError, OSError, ImportError):
        return 0.0


def write_meta_sidecar(
    clip_path: Path,
    source_clip: Path,
    *,
    sku: str = "",
    title: str = "",
    description: str = "",
    hashtags: Sequence[str] = (),
    specific_tag: str = "",
    template_version: str = "",
    product_id: str = "",
    replay_id: str = "",
    platform: str = "",
    source_id: str = "",
) -> Path:
    """为成片写同名元数据 ``<同名>.json``。

    **字段来源（无来源就留空，绝不编造）**：

    | 字段 | 来源 |
    |---|---|
    | ``style_code`` | 台账 ``sku`` 字段。**为空就写空串** —— 匹配未落地是已知状态 |
    | ``replay_id`` | 场次 ID（台账 key 前缀，其次从切片路径推断） |
    | ``duration_seconds`` | **实测成片时长**（不是切前时长） |
    | ``template_version`` | 配置版本哈希（能区分版本即可） |
    | ``title`` / ``description`` / ``hashtags`` | 环节 2.6 的文案 |
    | ``specific_tag`` | 环节 2.6 的**视频特有词**（ADR-017）—— 没有就留空 |
    | ``product_id`` | 快手链路 = ``itemId``（挂车商品 ID，从 unit_id 第一段拆）；TikTok V1 不挂车 → 恒空 |

    :param replay_id: 显式给场次 ID；不给则从切片路径推断
    :return: 元数据文件路径
    """
    meta = MediaMeta(
        style_code=sku or "",
        replay_id=replay_id or _session_of(source_clip),
        title=title,
        description=description,
        hashtags=tuple(hashtags),
        specific_tag=specific_tag,
        duration_seconds=_probe_duration(clip_path),
        template_version=template_version,
        product_id=product_id,
        platform=platform,
        source_id=source_id,
    )
    return write_media_meta(clip_path, meta)


def load_copy_for_style(
    copy_index: dict[str, Any],
    *,
    sku: str = "",
    style_index: int = 0,
) -> tuple[str, str, tuple[str, ...], str]:
    """从文案索引里取一条文案 → ``(title, description, hashtags, specific_tag)``。

    **取不到就返回空值**（ADR-016 决策 2：「取不到 ⇒ title 留空 + 警告，
    **不编造**」）。调用方拿到空 title 即知该款没有文案。

    ⚠️ 查两个键：**款号**优先（更可靠 —— 款号是人工确认过的），
    款式序号兜底（款号未落地时）。

    :param copy_index: :func:`liveclip.copy.load_copy_index` 的返回值
    """
    item = None
    if sku:
        item = copy_index.get(sku)
    if item is None and style_index:
        item = copy_index.get(str(style_index))
    if item is None:
        return "", "", (), ""

    return (
        str(getattr(item, "title", "") or ""),
        str(getattr(item, "description", "") or ""),
        tuple(str(t) for t in getattr(item, "hashtags", ()) or ()),
        # ⚠️ **特有词**（ADR-017）—— 固定 5 格里那 1 个 LLM 产的词。
        # 单独带出来是为了 meta 能标出它（``specific_tag`` 字段）。
        str(getattr(item, "specific_tag", "") or ""),
    )


def package_many(
    items: Sequence[dict[str, Any]],
    out_dir: Path,
    *,
    dry_run: bool = False,
    stop_on_failure: bool = True,
    overlay: TitleOverlay | None = None,
    enable_quick_cut: int = 1,
    lang: str = "zh-Hans",
    template_material_id: str | None = None,
    wait_timeout: float = 600.0,
    ledger_path: Path | None = None,
    min_final_duration: float = 3.0,
) -> list[PackageResult]:
    """**顺序**包装多条（ADR-013 决策 6 Step 6：不并发）。

    :param items: 每项含 ``clip`` / ``ledger_key`` / ``title`` / 可选 ``subtitle``
    :param stop_on_failure: True 时单条失败立即停（默认）；
        False 时继续下一条
    :param ledger_path: 台账文件路径。给了就在成功后写进去
    :param min_final_duration: 成片时长下限（秒，2.1 B-2）—— 透传 ``package_clip``；
        低于下限的成片返回 ``dropped``（照常 append 进结果、**不停批**）。
        2026-12-20 由 15s 改为 3s：只兜废片，卡在剪辑前（挑句层 15s）
    """
    writer = _make_ledger_writer(ledger_path) if ledger_path else None

    results: list[PackageResult] = []
    for item in items:
        try:
            sku = str(item.get("style_code", "") or "")
            # ── 取文案（环节 2.6，ADR-016 决策 2）────────────────────────
            # 取不到 ⇒ 留空（**不编造**）—— 由环节 4 记警告。
            platform_title = str(item.get("platform_title", "") or "")
            description = str(item.get("description", "") or "")
            hashtags = tuple(str(h) for h in (item.get("hashtags", []) or []))
            specific_tag = str(item.get("specific_tag", "") or "")
            copy_index = item.get("copy_index")
            if isinstance(copy_index, dict) and copy_index:
                # ⚠️ **平台标题 ≠ 画面标题**（spec §3.3）：``title`` 是**烧进画面**的
                # 标题（模板与 ASR 的产物），平台标题字段来自环节 2.6 的文案。
                copy_title, copy_desc, copy_tags, copy_specific = load_copy_for_style(
                    copy_index,
                    sku=sku,
                    style_index=int(item.get("style_index", 0) or 0),
                )
                platform_title = platform_title or copy_title
                description = description or copy_desc
                hashtags = hashtags or copy_tags
                specific_tag = specific_tag or copy_specific

            result = package_clip(
                Path(str(item["clip"])),
                out_dir,
                ledger_key=str(item["ledger_key"]),
                title=str(item.get("title", "")),
                subtitle=str(item.get("subtitle", "")),
                sku=sku,
                platform_title=platform_title,
                description=description,
                hashtags=hashtags,
                specific_tag=specific_tag,
                apply_overlay=bool(item.get("apply_overlay", False)),
                overlay=overlay,
                enable_quick_cut=enable_quick_cut,
                lang=lang,
                template_material_id=template_material_id,
                dry_run=dry_run,
                wait_timeout=wait_timeout,
                raw_clip=(Path(str(item["raw_clip"])) if item.get("raw_clip") else None),
                ledger_writer=writer,
                min_final_duration=min_final_duration,
            )
        except PackageError as exc:
            results.append(
                PackageResult(
                    status="failed",
                    clip_path=Path(str(item["clip"])),
                    ledger_key=str(item["ledger_key"]),
                    message=str(exc),
                )
            )
            if stop_on_failure:
                break
            continue
        results.append(result)

        # 单条失败（非 submitted）立即停 —— 别让后面几条继续扣费。
        # ⚠️ ``dropped``（成片时长低于下限）**不算失败** —— 不停批，继续下一条。
        if result.status == "failed" and stop_on_failure:
            break
    return results


def _make_ledger_writer(ledger_path: Path) -> Any:
    """造一个台账写入回调（成功后才调用）。

    **幂等**：同 key 已存在时 ``edited_count += 1``，而不是覆盖成 1。
    """

    def _write(key: str, record: dict[str, Any]) -> None:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        entries: dict[str, Any] = {}
        if ledger_path.exists():
            try:
                loaded = json.loads(ledger_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    entries = {k: v for k, v in loaded.items() if isinstance(v, dict)}
            except (OSError, json.JSONDecodeError):
                entries = {}

        existing = entries.get(key, {})
        count = 0
        try:
            count = int(existing.get("edited_count", 0))
        except (TypeError, ValueError):
            count = 0

        clip_paths = list(existing.get("clip_paths", []) or [])
        clip_paths.append(record.get("clip_paths", [""])[0])

        entries[key] = {
            "edited_count": count + 1,
            "last_edited_at": record.get("last_edited_at", ""),
            "source_session": record.get("source_session", ""),
            "clip_paths": clip_paths,
            # ⚠️ **raw_clip_path**（ADR-015 决策 5）：开拍原片路径。
            # 上传幂等身份 = 原片 hash ⇒ 必须能从台账 key 找回原片。
            # 已有值不覆盖（首次包装记的就是对的）。
            "raw_clip_path": record.get("raw_clip_path") or existing.get("raw_clip_path", ""),
            # ⚠️ **sku**（ADR-013 决策 2.5）：台账 key 是「场次ID + 款起始时间戳」，
            # 跨场同款去不掉 —— 人工补上的款号记在这里，**靠它比对识别重复款**。
            # 已有值不覆盖（人工补的优先）。
            "sku": record.get("sku") or existing.get("sku", ""),
        }
        ledger_path.write_text(
            json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    return _write
