"""2.0 smoke 测试的支撑设施（**只放测试侧，不碰 src/ scripts/**）。

## 为什么需要这个模块

``run_batch._run`` 用 ``subprocess.run([sys.executable, *argv_])`` 跑子脚本
⇒ **父进程的 monkeypatch 不会传导到子进程**。而 cover 是后半段唯一调
LLM / 开拍的步骤，不打桩就等于真烧豆。

解法：``sitecustomize.py``。

Python 启动时 ``site`` 模块会自动 import ``sitecustomize``（如果它在
``sys.path`` 上）。⇒ 把它放进临时目录 + 用 ``PYTHONPATH`` 指过去，
**每个子进程启动时自动执行**，无需改任何实现代码。

打桩方式选的是「直接 import 目标模块再替换属性」而不是 meta_path 钩子：
后者要自己实现 loader、容易丢模块其他属性；前者 import 正常执行模块，
再替换单个函数，子进程后续 ``import liveclip.cover`` 命中 ``sys.modules``
缓存即拿到已打桩版本。

## 打桩清单（cover 的全部外部依赖）

| 依赖 | 用途 | 打桩后 |
|---|---|---|
| ``liveclip.cover.extract_visual_attrs`` | M4 双图视觉识别 | 返回 fixture 视觉属性 |
| ``liveclip.cover.locate_torso_frame`` | M4 挑人台帧 | 返回假帧路径 |
| ``liveclip.cover.generate_cover`` | 开拍 chat + download 出图 | 落一张假 jpg |
| ``liveclip.cover.generate_cover_copy`` | Flash 生成封面钩子文案 | 返回固定两行文案 |
| ``liveclip.cover.generate_cover_copy_batch`` | 同上（批量版） | 返回固定文案 |

⚠️ **为什么必须打桩 ``locate_torso_frame``**：施工图只列了
``extract_visual_attrs``，但 cover 的真实执行路径是
``locate_torso_frame``（M4 挑帧）→ ``extract_visual_attrs``（M4 识别）
→ ``generate_cover``（开拍出图）。**漏掉第一个照样会真烧豆。**
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "StubEnv",
    "build_stub_env",
    "run_batch_cli",
    "write_sitecustomize",
]

#: 站点自定制脚本体（由 :func:`write_sitecustomize` 写出）
_SITECUSTOMIZE_TEMPLATE = '''\
"""smoke 测试子进程打桩入口（自动生成，勿手改）。

由 tests/e2e/smoke_support.write_sitecustomize 写出，经 PYTHONPATH 注入到
每个子进程。Python 启动时 site 模块会自动 import 本文件。
"""

import os


def _write_real_jpeg(dest):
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
            "color=c=blue:s=320x320:d=1",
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
        dest.write_bytes(b"\\xff\\xd8\\xff\\xe0stub-cover-jpeg")


def _patch_cover():
    """把 cover 的全部外部依赖换成假实现。"""
    from pathlib import Path

    import liveclip.cover as cov

    def _fake_visual_attrs(*args, **kwargs):
        """返回**真** VisualAttrs —— build_cover_prompt_from_attrs 会 isinstance 检查。"""
        return cov.VisualAttrs(
            {
                "category": "上装",
                "silhouette": "宽松直筒",
                "color": "象牙白",
                "material": "香云纱",
                "pattern": "暗纹提花",
            },
            category="上装",
        )

    def _fake_locate_torso_frame(*args, **kwargs):
        work_dir = kwargs.get("work_dir")
        if work_dir is None and len(args) > 1:
            work_dir = args[1]
        dest = Path(work_dir) / "stub-torso.jpg"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            dest.write_bytes(b"\\xff\\xd8\\xff\\xe0stub-jpeg-bytes")
        return dest, "人台"

    def _fake_generate_cover(frame, prompt, dest, **kwargs):
        """产出**真 JPEG**（不是占位字节）。

        ⚠️ 下游 upload_prepare 会把它**烧进成片**（burn step）⇒ 占位字节
        会让 ffmpeg 报「No JPEG data found」⇒ 条目停线。
        """
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        _write_real_jpeg(dest)
        return dest

    def _fake_generate_cover_copy(title, basis=None, **kwargs):
        return (str(title or "钩子"), "副钩子")

    def _fake_resolve_cover_reference(sku, color=None, *, gallery_dir=None):
        """商品图解析 —— 指向 smoke 的临时款图库。

        ⚠️ **为什么要打桩**：``cover.GALLERY_DIR`` 是**模块级硬编码常量**
        ``Path("data/cache/feishu_img")``（相对 cwd，不相对 ``--root``），
        不打桩就会去读**真实**款图库目录 ⇒ 污染真实数据 + 用例不确定。
        """
        base = Path(os.environ.get("LIVE_CLIP_SMOKE_GALLERY", ""))
        if not base or not base.exists():
            return None
        candidate = base / f"{sku}.jpg"
        return candidate if candidate.exists() else None

    cov.extract_visual_attrs = _fake_visual_attrs
    cov.locate_torso_frame = _fake_locate_torso_frame
    cov.generate_cover = _fake_generate_cover
    cov.generate_cover_copy = _fake_generate_cover_copy
    cov.resolve_cover_reference = _fake_resolve_cover_reference
    if hasattr(cov, "generate_cover_copy_batch"):
        cov.generate_cover_copy_batch = lambda *a, **k: [("钩子", "副钩子")]


def _patch_package():
    """把 package 的开拍 smartedit 换成假实现。

    ⚠️ **必须打桩，否则真烧豆**：``package --submit`` 会调
    ``kaipai smartedit``（开拍平台，8 豆/条，不可退）。实测真调会打到
    平台（504 Gateway Time-out）—— 这是真网络请求，只是恰好没成功。
    """
    from pathlib import Path

    import liveclip.package as pkg

    def _fake_submit_smartedit(*args, **kwargs):
        return ("smoke-session-id", ["smoke-task-id"])

    def _fake_smartedit_args(*args, **kwargs):
        return ["smartedit", "--stub"]

    def _fake_wait_for_artifact(session_id, task_ids, **kwargs):
        """立即返回假 URL —— 真实实现会轮询到 wait_timeout（默认 600s）。"""
        return "https://stub.invalid/smoke-artifact.mp4"

    def _fake_download_artifact(url, out_dir, **kwargs):
        """产出**真实可解码**的 mp4（不是 24 字节占位）。

        ⚠️ 下游 ``_finalize_package`` 会拷贝/叠加/探测它 ⇒ 占位字节会让
        ffmpeg 后续步骤失败。��源视频经 ffmpeg 转封装（不重编码，快）。
        """
        dest = Path(out_dir) / "stub-smartedit.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = os.environ.get("LIVE_CLIP_SMOKE_SOURCE", "")
        if src and Path(src).exists():
            import subprocess

            from liveclip.core.ffmpeg import ffmpeg_binary

            proc = subprocess.run(
                [
                    ffmpeg_binary(),
                    "-hide_banner",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    src,
                    "-c",
                    "copy",
                    str(dest),
                ],
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            if proc.returncode == 0 and dest.exists():
                return dest
        # 兜底：至少写个合法 mp4 头
        dest.write_bytes(b"\\x00\\x00\\x00\\x18ftypmp42stub-mp4")
        return dest

    pkg.submit_smartedit = _fake_submit_smartedit
    pkg.smartedit_args = _fake_smartedit_args
    pkg.wait_for_artifact = _fake_wait_for_artifact
    if hasattr(pkg, "download_artifact"):
        pkg.download_artifact = _fake_download_artifact


if os.environ.get("LIVE_CLIP_SMOKE_STUB") == "1":
    for _patcher in (_patch_cover, _patch_package):
        try:
            _patcher()
        except Exception:  # 打桩失败不该让子进程直接崩 —— 让测试自己断言
            import traceback

            traceback.print_exc()
'''


@dataclass(frozen=True, slots=True)
class StubEnv:
    """子进程环境 + 打桩目录。

    :param env: 传给子进程的完整环境变量（含 PYTHONPATH / 打桩开关）
    :param stub_dir: 存放 sitecustomize.py 的目录
    :param kaipai_calls: kaipai 拦截日志路径（存在 = 有漏网调用）
    """

    env: dict[str, str]
    stub_dir: Path
    kaipai_calls: Path


def write_sitecustomize(stub_dir: Path) -> Path:
    """把打桩脚本写到 ``stub_dir/sitecustomize.py``。

    :return: 写出的文件路径
    """
    stub_dir.mkdir(parents=True, exist_ok=True)
    target = stub_dir / "sitecustomize.py"
    target.write_text(_SITECUSTOMIZE_TEMPLATE, encoding="utf-8")
    return target


def build_stub_env(
    base_env: dict[str, str] | None = None,
    *,
    gallery_dir: Path | None = None,
    source_video: Path | None = None,
    trap_kaipai: bool = True,
    stub_dir: Path | None = None,
) -> StubEnv:
    """构造带打桩的环境变量。

    打桩通过两层保证「子进程不碰网络」：

    1. ``LIVE_CLIP_SMOKE_STUB=1`` ⇒ sitecustomize 换掉 cover 的外部依赖；
    2. ``NO_PROXY`` / ``HTTP_PROXY`` 指向不可达地址 ⇒ 万一有漏网的
       HTTP 调用，也不会真连出去（只会在几秒内失败，不会烧豆）。
    """
    # ⚠️ **目录由调用方给**（一般是「一个用例一个目录」）。
    # 共用目录会让上一个用例的拦截日志污染下一个用例的断言
    # （实测踩过：负向验证脚本留的日志让 6 个用例全 ERROR）。
    if stub_dir is None:
        stub_dir = Path(tempfile.mkdtemp(prefix="liveclip-smoke-"))
    write_sitecustomize(stub_dir)

    env = dict(base_env if base_env is not None else os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{stub_dir}{os.pathsep}{existing_pp}" if existing_pp else str(stub_dir)
    env["LIVE_CLIP_SMOKE_STUB"] = "1"
    if gallery_dir is not None:
        env["LIVE_CLIP_SMOKE_GALLERY"] = str(gallery_dir)
    if source_video is not None:
        # 开拍成片的替身：源视频转封装（package 下游要真的能解码）
        env["LIVE_CLIP_SMOKE_SOURCE"] = str(source_video)
    if trap_kaipai:
        # ⚠️ **进程级硬防线** —— ``kaipai`` 真在 PATH 上（/Users/vincent/.workbuddy/binaries/...）
        # ⇒ 任何漏网的函数级打桩都会**真烧豆**（8 豆/条，不可退）。
        # 把 PATH 首位换成「留痕并失败」的假命令 ⇒ 漏网调用立刻暴露。
        trap_dir = stub_dir / "trapbin"
        trap_dir.mkdir(parents=True, exist_ok=True)
        trap = trap_dir / "kaipai"
        trap.write_text(
            "#!/bin/sh\n"
            f"echo \"kaipai called: $*\" >> '{stub_dir / 'kaipai_calls.log'}'\n"
            "exit 97\n",
            encoding="utf-8",
        )
        trap.chmod(0o755)
        calls_log = stub_dir / "kaipai_calls.log"
        if calls_log.exists():
            calls_log.unlink()
        env["PATH"] = f"{trap_dir}{os.pathsep}{env.get('PATH', '')}"
    # 网络兜底：任何漏网的 HTTP 都打不出去
    env["HTTP_PROXY"] = "http://127.0.0.1:9"
    env["HTTPS_PROXY"] = "http://127.0.0.1:9"
    env["NO_PROXY"] = ""
    return StubEnv(
        env=env,
        stub_dir=stub_dir,
        kaipai_calls=stub_dir / "kaipai_calls.log",
    )


def run_batch_cli(
    argv: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
    timeout: float = 900.0,
) -> subprocess.CompletedProcess[str]:
    """跑一次 ``scripts/run_batch.py``（子进程）。

    ⚠️ 用 ``sys.executable`` 而非 ``uv run`` —— 测试跑在 uv 管理的
    虚拟环境里，``sys.executable`` 已经是那个解释器；再套 uv 会多一层
    进程且可能吃掉 stderr。
    """
    cmd = [sys.executable, "scripts/run_batch.py", *argv]
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def write_json(path: Path, payload: Any) -> Path:
    """写 JSON 文件（自动建目录）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
