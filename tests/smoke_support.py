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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "StubEnv",
    "build_stub_env",
    "write_sitecustomize",
    "run_batch_cli",
]

#: 站点自定制脚本体（由 :func:`write_sitecustomize` 写出）
_SITECUSTOMIZE_TEMPLATE = '''\
"""smoke 测试子进程打桩入口（自动生成，勿手改）。

由 tests/smoke_support.write_sitecustomize 写出，经 PYTHONPATH 注入到
每个子进程。Python 启动时 site 模块会自动 import 本文件。
"""

import os

if os.environ.get("LIVE_CLIP_SMOKE_STUB") == "1":
    _patch_cover()


def _patch_cover():
    """把 cover 的全部外部依赖换成假实现。"""
    import liveclip.cover as cov

    def _fake_visual_attrs(*args, **kwargs):
        class _Attrs:
            missing = []
            vague = []
            category_issues = []
            category = "上装"
            values = {
                "category": "上装",
                "silhouette": "宽松直筒",
                "color": "象牙白",
                "material": "香云纱",
                "pattern": "暗纹提花",
            }
        return _Attrs()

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
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"\\xff\\xd8\\xff\\xe0stub-cover-jpeg")
        return dest

    def _fake_generate_cover_copy(title, basis=None, **kwargs):
        return (str(title or "钩子"), "副钩子")

    cov.extract_visual_attrs = _fake_visual_attrs
    cov.locate_torso_frame = _fake_locate_torso_frame
    cov.generate_cover = _fake_generate_cover
    cov.generate_cover_copy = _fake_generate_cover_copy
    if hasattr(cov, "generate_cover_copy_batch"):
        cov.generate_cover_copy_batch = lambda *a, **k: [("钩子", "副钩子")]
'''


@dataclass(frozen=True, slots=True)
class StubEnv:
    """子进程环境 + 打桩目录。

    :param env: 传给子进程的完整环境变量（含 PYTHONPATH / 打桩开关）
    :param stub_dir: 存放 sitecustomize.py 的目录
    """

    env: dict[str, str]
    stub_dir: Path


def write_sitecustomize(stub_dir: Path) -> Path:
    """把打桩脚本写到 ``stub_dir/sitecustomize.py``。

    :return: 写出的文件路径
    """
    stub_dir.mkdir(parents=True, exist_ok=True)
    target = stub_dir / "sitecustomize.py"
    target.write_text(_SITECUSTOMIZE_TEMPLATE, encoding="utf-8")
    return target


def build_stub_env(base_env: dict[str, str] | None = None) -> StubEnv:
    """构造带打桩的环境变量。

    打桩通过两层保证「子进程不碰网络」：

    1. ``LIVE_CLIP_SMOKE_STUB=1`` ⇒ sitecustomize 换掉 cover 的外部依赖；
    2. ``NO_PROXY`` / ``HTTP_PROXY`` 指向不可达地址 ⇒ 万一有漏网的
       HTTP 调用，也不会真连出去（只会在几秒内失败，不会烧豆）。
    """
    stub_dir = Path(os.environ.get("LIVE_CLIP_SMOKE_STUB_DIR", "/tmp/liveclip-smoke-stub"))
    write_sitecustomize(stub_dir)

    env = dict(base_env if base_env is not None else os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{stub_dir}{os.pathsep}{existing_pp}" if existing_pp else str(stub_dir)
    env["LIVE_CLIP_SMOKE_STUB"] = "1"
    # 网络兜底：任何漏网的 HTTP 都打不出去
    env["HTTP_PROXY"] = "http://127.0.0.1:9"
    env["HTTPS_PROXY"] = "http://127.0.0.1:9"
    env["NO_PROXY"] = ""
    return StubEnv(env=env, stub_dir=stub_dir)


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
