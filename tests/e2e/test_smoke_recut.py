"""2.0 recut 线 **接线级** smoke 测试（05 层）。

## 测什么（接线级）

04 已覆盖函数级（``_build_steps`` / ``_evaluate_release`` / ``_publish_gate_state``
/ ``_check_resume_match_mode`` 等，见 ``tests/test_orchestration.py``）。
**本文件测的是「真跑起来」这一层**：

- ``run_batch.main()`` 真的把编排循环驱动起来
- 产物真的在盘上流转（match → 精剪 → package → cover → upload_prepare 报告）
- 关口真的触发（全 auto 不停 / 有 manual 停）
- resume 真的跳过上游步骤

## 不烧豆的三层保证

1. **``--resume-from match``** ⇒ subcopy / scoring / recut_candidates 不执行
   （它们会调 MiniMax）；
2. **sitecustomize 打桩** ⇒ cover 的 M4 视觉 + 开拍出图全换成假实现
   （``tests/e2e/smoke_support.py``）；
3. **代理指向不可达地址** ⇒ 万一有漏网的 HTTP，也打不出去。

⚠️ **``sitecustomize`` 打桩清单比施工图多一项**：施工图只列了
``extract_visual_attrs``，但 cover 的真实路径是
``locate_torso_frame``（M4 挑帧）→ ``extract_visual_attrs``（M4 识别）
→ ``generate_cover``（开拍出图）。**漏掉前两个照样烧豆。**
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from smoke_fixtures import SmokeFixture, build_fixture
from smoke_support import StubEnv, build_stub_env, run_batch_cli

pytestmark = pytest.mark.e2e

#: StubEnv 缓存（key = stub 目录 ⇒ 同一用例复用，跨用例隔离）
_ENV_CACHE: dict[str, StubEnv] = {}


# ── fixtures ───────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _kaipai_trap_guard() -> Iterator[None]:
    """用例结束后统一断言 kaipai 一次都没被调（红线 1）。"""
    yield
    for env in _ENV_CACHE.values():
        assert not env.kaipai_calls.exists(), (
            f"kaipai 被调起了（会真烧豆）\n调用记录：{env.kaipai_calls.read_text()}"
        )


@pytest.fixture
def fixture(tmp_path: Path, ffmpeg_path: str) -> SmokeFixture:
    """造一个完整的 smoke 场次（临时 data 根 + 真实 config.toml 副本 + smoke_account 账号段）。"""
    root = tmp_path / "data"
    repo_root = Path(__file__).resolve().parents[2]
    config = repo_root / "config.toml"
    return build_fixture(root, config, ffmpeg_path)


def _env(fixture: SmokeFixture) -> StubEnv:
    """带打桩的子进程环境（含临时款图库路径 + kaipai 拦截）。

    ⚠️ **必须缓存**：每次新建会重写 sitecustomize + 重建拦截目录，
    拦截日志会被清掉 ⇒ 断言失效。
    """
    key = str(fixture.root)
    cached = _ENV_CACHE.get(key)
    if cached is None:
        cached = build_stub_env(
            gallery_dir=fixture.gallery_dir,
            source_video=fixture.source_video,
            # ⚠️ **每个用例一个 stub 目录** —— 拦截日志跨用例不污染
            stub_dir=fixture.root.parent / "stub",
        )
        _ENV_CACHE[key] = cached
    return cached


def _assert_no_kaipai(env: StubEnv, output: str) -> None:
    """断言 kaipai **一次都没被调**（红线 1：烧豆 = 越界）。

    ⚠️ ``kaipai`` 真在 PATH 上 ⇒ 靠函数级打桩「应该够了」是不够的，
    必须有进程级兜底：PATH 首位是留痕假命令，被调就留日志。
    """
    assert not env.kaipai_calls.exists(), (
        f"kaipai 被调起了（会真烧豆）\n调用记录：{env.kaipai_calls.read_text()}\n{output}"
    )


@pytest.fixture
def repo_root() -> Path:
    """仓库根目录。"""
    return Path(__file__).resolve().parents[2]


def _assert_packaged(fixture: SmokeFixture, output: str) -> None:
    """断言 package 真产出了成片（并给出可诊断的失败信息）。

    ⚠️ 曾经踩过的坑：失败时只看到 upload_prepare 报「待审目录不存在」，
    但真正的问题在 package 那步（没产出）⇒ 诊断信息必须把 package 段打出来。
    """
    if not fixture.packaged_dir.exists():
        pkg_section = ""
        marker = "▶ package"
        if marker in output:
            start = output.index(marker)
            pkg_section = output[start : start + 1500]
        raise AssertionError(
            f"package 没产出 _packaged/\n--- package 段输出 ---\n{pkg_section}\n--- 全量 ---\n{output}"
        )


def _cli_args(fixture: SmokeFixture, *extra: str) -> list[str]:
    """组装 run_batch CLI 参数（recut 线 + 从 match 续跑）。"""
    return [
        "--root",
        str(fixture.root),
        "--config",
        str(fixture.config),
        "--session",
        fixture.session,
        "--line",
        "recut",
        "--resume-from",
        "match",
        # ⚠️ **package 默认 dry-run**（不产 _packaged/ 真成片，ADR-013 决策 1）
        # ⇒ smoke 要验证「产物真流转」必须传 --submit 走真跑路径。
        # 本地 ffmpeg 合成 + 打桩的 cover ⇒ **不烧豆**。
        "--submit",
        # upload_prepare 要求目标账号（**幂等键的一半**：成片 hash + 账号）
        "--account",
        "smoke_account",
        *extra,
    ]


# ── 冒烟：编排层能起来 ─────────────────────────────────────────────────────


def test_run_batch_resume_from_match_runs_local_steps(
    fixture: SmokeFixture,
    repo_root: Path,
) -> None:
    """从 match 续跑：后半段本地 step 真跑，产物真落盘。

    这是本文件的核心用例 —— 覆盖施工图验收点 1（产物真流转）。
    """
    proc = run_batch_cli(
        _cli_args(fixture),
        env=_env(fixture).env,
        cwd=repo_root,
    )
    output = proc.stdout + proc.stderr

    # ── trim15concat 的产物：精剪成片 ────────────────────────────────
    trimmed = fixture.recut_dir / "trimmed"
    assert trimmed.exists(), f"trim15concat 没产出目录\n{output}"
    clips = sorted(trimmed.glob("group*_精剪.mp4"))
    assert clips, f"trim15concat 没产出精剪成片\n{output}"

    # ── package 的产物：_packaged/*.mp4 ──────────────────────────────
    _assert_packaged(fixture, output)
    packaged = sorted(fixture.packaged_dir.glob("*.mp4"))
    assert packaged, f"package 没产出成片\n{output}"

    # ── upload_prepare 的产物：报告 ──────────────────────────────────
    reports = sorted((fixture.root / "reports").glob("upload-prepare-*.json"))
    assert reports, f"upload_prepare 没产出报告\n{output}"
    payload = json.loads(reports[-1].read_text(encoding="utf-8"))
    assert payload.get("session") == fixture.session

    assert proc.returncode == 0, f"退出码非 0\n{output}"


def test_resume_from_match_skips_llm_steps(
    fixture: SmokeFixture,
    repo_root: Path,
) -> None:
    """resume 真跳过上游 LLM 步骤（施工图验收点 2）。

    判据：**编排输出里根本没有这三个步骤**（resume 从 match 开始）。

    ⚠️ **不能靠「改坏产物看它有没有被重写」来判** —— 改坏
    ``quality_score.json`` 会让 match 直接硬失败（它读这个文件），
    下游全不跑 ⇒ 测的就不是「跳过」而是「崩了」。踩过这个坑。
    """
    proc = run_batch_cli(
        _cli_args(fixture),
        env=_env(fixture).env,
        cwd=repo_root,
    )
    output = proc.stdout + proc.stderr

    # ✅ 编排输出里没有这三个步骤
    for skipped_step in ("recut_candidates", "subcopy", "scoring"):
        assert f"▶ {skipped_step}" not in output, (
            f"resume 没跳过 {skipped_step} —— 编排里出现了这一步\n{output}"
        )
    # 反证：真正跑的步骤要在输出里
    for ran_step in ("match", "trim15concat", "package", "cover", "upload_prepare"):
        assert f"▶ {ran_step}" in output, f"{ran_step} 没跑\n{output}"
    assert proc.returncode == 0, output


def test_no_llm_network_calls_in_smoke(
    fixture: SmokeFixture,
    repo_root: Path,
) -> None:
    """冒烟全程不调 LLM / 开拍 / 网络（红线 1）。

    ⚠️ **kaipai 那条线由 autouse 守卫 ``_kaipai_trap_guard`` 统一管**
    （PATH 首位是留痕假命令 + 每次独立目录）。本用例专测**另一条线**：
    **HTTP 出口**（LLM 走 httpx 直连 MiniMax）。

    做法：子进程环境里 ``HTTPS_PROXY`` 指向不可达地址 ⇒ 万一有漏网的
    HTTP 调用，会在几秒内失败（**不会烧豆**，也不会挂死）。
    """
    env_obj = _env(fixture)
    env = dict(env_obj.env)
    # 确认代理确实指向不可达地址（防环境里已有代理设置把它覆盖掉）
    assert env.get("HTTPS_PROXY") == "http://127.0.0.1:9", env.get("HTTPS_PROXY")
    assert env.get("NO_PROXY") == "", env.get("NO_PROXY")

    proc = run_batch_cli(_cli_args(fixture), env=env, cwd=repo_root)
    output = proc.stdout + proc.stderr

    # 全链路跑通 ⇒ 没有一步被 HTTP 阻断（若漏网调用，这里会失败）
    assert proc.returncode == 0, f"链路被网络阻断（可能有漏网的 HTTP 调用）\n{output}"
    assert "▶ upload_prepare" in output, output


# ── 关口 ───────────────────────────────────────────────────────────────────


def test_gate_publish_all_auto_does_not_stop(
    fixture: SmokeFixture,
    repo_root: Path,
) -> None:
    """全 auto 组 ⇒ 不停在上传点发布关口（施工图验收点 3 上半）。

    判据：输出里出现「条件关口：上传点发布」且明说「不停，继续」。
    """
    proc = run_batch_cli(_cli_args(fixture), env=_env(fixture).env, cwd=repo_root)
    output = proc.stdout + proc.stderr

    assert "条件关口：上传点发布" in output, f"没走到上传点发布关口\n{output}"
    assert "不停，继续" in output, f"全 auto 却停了关口\n{output}"
    assert proc.returncode == 0, output


def test_gate_publish_stops_on_manual_item(
    fixture: SmokeFixture,
    repo_root: Path,
) -> None:
    """有 needs_confirm 条目 ⇒ 停在上传点发布关口（施工图验收点 3 下半）。

    构造方式：把质检清单 verdict 改成非 pass_verdict（⇒ 主观层不过
    ⇒ 判为 manual ⇒ 条件关口要停）。
    """
    checklist_path = fixture.recut_dir / "quality_checklist.json"
    payload = json.loads(checklist_path.read_text(encoding="utf-8"))
    payload["checklist"][0]["verdict"] = "⚠️ 需人看"
    checklist_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    proc = run_batch_cli(_cli_args(fixture), env=_env(fixture).env, cwd=repo_root)
    output = proc.stdout + proc.stderr

    assert "【人工关口：上传点发布】" in output, f"manual 条目却没停关口\n{output}"
    assert "需人看" in output, f"停关口但没列出需人看条目\n{output}"
    # 停关口 = 正常返回（等人工决策），不是崩
    assert proc.returncode == 0, output


# ── skip-existing ──────────────────────────────────────────────────────────


def test_skip_existing_does_not_repackage(
    fixture: SmokeFixture,
    repo_root: Path,
) -> None:
    """``--skip-existing`` 不重跑已落盘产物（施工图验收点 4）。"""
    first = run_batch_cli(_cli_args(fixture), env=_env(fixture).env, cwd=repo_root)
    assert first.returncode == 0, first.stdout + first.stderr

    packaged = sorted(fixture.packaged_dir.glob("*.mp4"))
    assert packaged

    second = run_batch_cli(
        _cli_args(fixture, "--skip-existing"),
        env=_env(fixture).env,
        cwd=repo_root,
    )
    output = second.stdout + second.stderr

    # ⚠️ **不能断言 mtime 不变** —— upload_prepare 的「封面烧帧」会**重写**
    # 成片（把封面烧进 mp4）⇒ mtime 必变。真正的验收点是 **package 步骤
    # 跳过了已出片条目**（输出里的「跳过 N 条已出片」）。
    assert "跳过 1 条已出片" in output, (
        f"package 没跳过已出片条目 —— skip-existing 没生效\n{output}"
    )
    assert "全部条目已出片 —— 无需提交" in output, output
