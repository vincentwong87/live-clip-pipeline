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
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from smoke_fixtures import (
    DENSE_GROUP_LONG,
    DENSE_GROUP_OUT,
    DENSE_GROUP_SHORT,
    DENSE_LONG_RANGE,
    DENSE_SHORT_RANGE,
    DENSE_SUBSET_LONG_RANGE,
    DENSE_SUBSET_OUT_RANGE,
    SmokeFixture,
    build_dense_fixture,
    build_dense_fixture_kept_subset,
    build_fixture,
)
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


@pytest.fixture
def dense_fixture(tmp_path: Path, ffmpeg_path: str) -> SmokeFixture:
    """dense 风格 smoke 场次（两组：短组 < 地板跳过 / 长组 ≥ 地板出片）。"""
    root = tmp_path / "data"
    repo_root = Path(__file__).resolve().parents[2]
    config = repo_root / "config.toml"
    return build_dense_fixture(root, config, ffmpeg_path)


@pytest.fixture
def kept_subset_fixture(tmp_path: Path, ffmpeg_path: str) -> SmokeFixture:
    """T69 kept 对齐负路径 dense 场次（3 组：``dedup.kept=[1,2]``，组 3 在 kept 外）。"""
    root = tmp_path / "data"
    repo_root = Path(__file__).resolve().parents[2]
    config = repo_root / "config.toml"
    return build_dense_fixture_kept_subset(root, config, ffmpeg_path)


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


def _dense_cli_args(fixture: SmokeFixture, *extra: str) -> list[str]:
    """dense 线 run_batch 参数：从 scoring 续跑（必须重跑 scoring 才走 dense 分支）。"""
    return [
        "--root",
        str(fixture.root),
        "--config",
        str(fixture.config),
        "--session",
        fixture.session,
        "--line",
        "recut",
        # ⚠️ **必须从 scoring 续跑**：--resume-from match 会跳过 scoring ⇒
        # quality_score.json 不会重写 ⇒ 测不到 scoring dense 分支。
        "--resume-from",
        "scoring",
        "--style",
        "dense",
        "--submit",
        "--account",
        "smoke_account",
        *extra,
    ]


def _run_script(
    script: str,
    args: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    """直接跑一个 CLI 脚本（子进程；带 sitecustomize 打桩 + kaipai 拦截）。"""
    return subprocess.run(
        [sys.executable, script, *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )


def _trim_floor(fixture: SmokeFixture) -> float:
    """读 fixture config 的 dense 地板值（--style dense 的判定基准）。"""
    payload = tomllib.loads(fixture.config.read_text(encoding="utf-8"))
    steps = payload.get("steps", {})
    trim_cfg = steps.get("trim15concat", {}) if isinstance(steps, dict) else {}
    value = trim_cfg.get("dense_min_out_seconds") if isinstance(trim_cfg, dict) else None
    assert isinstance(value, int | float), f"config 缺 dense_min_out_seconds：{trim_cfg}"
    return float(value)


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
    # 跳过了已出片条目**（输出里的「跳过 N 条（--skip-existing…）」）。
    # ⚠️ 文案 2026-12-21 随 03 加入 submitted 跳过后更新（commit 3414b1e）：
    # 跳过原因现在是「已出片或已提交未完成」两态合并计数。
    assert "跳过 1 条（--skip-existing" in output, (
        f"package 没跳过已出片条目 —— skip-existing 没生效\n{output}"
    )
    assert "全部条目已出片 / 已提交 —— 无需提交" in output, output


# ── dense 风格（2.1）────────────────────────────────────────────────────────


def test_dense_style_e2e_chain(
    dense_fixture: SmokeFixture,
    repo_root: Path,
) -> None:
    """dense 风格端到端接线：scoring dense 分支 → trim15 地板 → package 出片。

    三点验证（prompt-05-dense-e2e-smoke）：
    1. scoring dense 分支：``quality_score.json`` rows 含 ``dense_estimate_seconds``（≥0）；
    2. trim15 dense 地板：拼接总时长 < ``dense_min_out_seconds`` 的组被跳过、
       ≥ 地板的组出片（``trim_report.json`` 的 ``skipped`` / ``succeeded`` 与 rows）；
    3. package 出片：只有长组进入成片（短组无精剪、无成片）。
    """
    floor = _trim_floor(dense_fixture)
    proc = run_batch_cli(
        _dense_cli_args(dense_fixture),
        env=_env(dense_fixture).env,
        cwd=repo_root,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output

    # ── 1. scoring dense 分支 ───────────────────────────────────────────
    score_path = dense_fixture.recut_dir / "scoring" / "quality_score.json"
    score_payload = json.loads(score_path.read_text(encoding="utf-8"))
    assert score_payload.get("params", {}).get("style") == "dense", score_payload
    score_rows = score_payload.get("scores")
    assert isinstance(score_rows, list) and len(score_rows) == 2, score_payload
    by_group = {int(row["group_id"]): row for row in score_rows}
    for row in score_rows:
        estimate = row.get("dense_estimate_seconds")
        assert isinstance(estimate, int | float), f"row 缺 dense_estimate_seconds：{row}"
        assert estimate >= 0, f"dense_estimate_seconds < 0：{row}"
    short_est = float(by_group[DENSE_GROUP_SHORT]["dense_estimate_seconds"])
    long_est = float(by_group[DENSE_GROUP_LONG]["dense_estimate_seconds"])
    assert short_est < floor, f"短组预估 {short_est} 应 < 地板 {floor}"
    assert long_est >= floor, f"长组预估 {long_est} 应 ≥ 地板 {floor}"

    # ── 2. trim15 dense 地板 ────────────────────────────────────────────
    trimmed = dense_fixture.recut_dir / "trimmed"
    trim_report = json.loads((trimmed / "trim_report.json").read_text(encoding="utf-8"))
    assert trim_report.get("style") == "dense", trim_report
    assert trim_report.get("groups_total") == 2, trim_report
    assert trim_report.get("skipped") == 1, trim_report
    assert trim_report.get("succeeded") == 1, trim_report
    assert trim_report.get("failed") == 0, trim_report
    trim_rows = trim_report.get("rows")
    assert isinstance(trim_rows, list) and len(trim_rows) == 1, trim_report
    long_row = trim_rows[0]
    assert int(long_row["group"]) == DENSE_GROUP_LONG, long_row
    assert long_row.get("status") == "ok", long_row
    assert long_row.get("style") == "dense", long_row
    assert float(long_row["duration"]) >= floor, long_row
    # 短组被跳过（< 地板）：实现把 skipped 记 summary，不写 rows、不产精剪文件
    assert not (trimmed / f"group{DENSE_GROUP_SHORT:02d}_精剪.mp4").exists()
    assert (trimmed / f"group{DENSE_GROUP_LONG:02d}_精剪.mp4").exists()

    # ── 3. package 出片（只有长组）──────────────────────────────────────
    _assert_packaged(dense_fixture, output)
    long_key = f"{dense_fixture.session}@{DENSE_LONG_RANGE[0]:.3f}"
    short_key = f"{dense_fixture.session}@{DENSE_SHORT_RANGE[0]:.3f}"
    assert (dense_fixture.packaged_dir / f"{long_key}.mp4").exists(), output
    assert not (dense_fixture.packaged_dir / f"{short_key}.mp4").exists(), output
    meta = json.loads((dense_fixture.packaged_dir / f"{long_key}.json").read_text(encoding="utf-8"))
    assert meta.get("title") == "香云纱盘扣上衣2", meta


def test_package_decoupled_from_copy_json(
    dense_fixture: SmokeFixture,
    repo_root: Path,
) -> None:
    """package 条目源 = ``trimmed/group<NN>_精剪.mp4``，copy.json 缺失也能出候选。

    做法：删掉 ``copy.json`` ⇒ 直接跑 trim15concat（dense）产出精剪成片 ⇒
    直接跑 ``run_package --recut-session``。判据：
    - 产物输出「未找到文案清单」但仍「待处理 1 条」；
    - 标题走卖点词兜底（来自 ``trim_report.json`` 的 ``selling_points_hit``）；
    - 成片落盘且 meta.title = 兜底标题（不是 copy.json 的标题）。
    """
    copy_path = dense_fixture.segments_dir / "copy.json"
    copy_path.unlink()
    env = _env(dense_fixture).env

    # ① trim15concat（dense）产出 trimmed/group02_精剪.mp4
    trim_proc = _run_script(
        "scripts/run_step.py",
        [
            "trim15concat",
            "--root",
            str(dense_fixture.root),
            "--config",
            str(dense_fixture.config),
            "--session",
            dense_fixture.session,
            "--style",
            "dense",
        ],
        env=env,
        cwd=repo_root,
    )
    assert trim_proc.returncode == 0, trim_proc.stdout + trim_proc.stderr
    trimmed_clip = dense_fixture.recut_dir / "trimmed" / f"group{DENSE_GROUP_LONG:02d}_精剪.mp4"
    assert trimmed_clip.exists()

    # ② package：copy.json 缺失仍能列出候选并出片
    pkg_proc = _run_script(
        "scripts/run_package.py",
        [
            "--root",
            str(dense_fixture.root),
            "--config",
            str(dense_fixture.config),
            "--session",
            dense_fixture.session,
            "--recut-session",
            dense_fixture.session,
            "--submit",
            "--max-items",
            "5",
        ],
        env=env,
        cwd=repo_root,
    )
    output = pkg_proc.stdout + pkg_proc.stderr
    assert pkg_proc.returncode == 0, output
    assert "未找到文案清单" in output, output
    assert "待处理 1 条" in output, output
    assert "group02 无文案 → 卖点词兜底标题" in output, output
    # copy.json 的标题已不存在；兜底标题来自卖点词
    assert "香云纱盘扣上衣2" not in output, output

    long_key = f"{dense_fixture.session}@{DENSE_LONG_RANGE[0]:.3f}"
    packaged = dense_fixture.packaged_dir / f"{long_key}.mp4"
    assert packaged.exists(), output
    meta = json.loads((dense_fixture.packaged_dir / f"{long_key}.json").read_text(encoding="utf-8"))
    assert meta.get("title") == "香云纱·盘扣·真丝", meta
    assert meta.get("style_code") == "SMOKE-SKU-001", meta


# ── T69：dense kept 对齐负路径（S-7 验收）──────────────────────────────────


def test_dense_style_kept_alignment(
    kept_subset_fixture: SmokeFixture,
    repo_root: Path,
) -> None:
    """T69：dense 精剪保留组 = 聚类组 ∩ match ``dedup.kept``（负路径端到端）。

    夹具 3 个 dense 区间 → 3 组，match ``dedup.kept = [1, 2]``：

    - 组 1 short（kept 内，锚定 1.2s < 地板）⇒ 被地板跳过；
    - 组 2 long（kept 内，锚定 11.4s ≥ 地板）⇒ 出片；
    - 组 3 long（kept 外，锚定 11.4s ≥ 地板）⇒ 应被 kept 对齐剔除。

    ⚠️ 组 3 时长 ≥ 地板是**区分度关键**：T69 未修（旧口径只按 dropped 反向过滤）
    时组 3 会真出片；kept 对齐后它不该出片。
    """
    floor = _trim_floor(kept_subset_fixture)
    proc = run_batch_cli(
        _dense_cli_args(kept_subset_fixture),
        env=_env(kept_subset_fixture).env,
        cwd=repo_root,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output

    trimmed = kept_subset_fixture.recut_dir / "trimmed"
    trim_report = json.loads((trimmed / "trim_report.json").read_text(encoding="utf-8"))

    # ── 1. kept 对齐口径（T69 新字段）──────────────────────────────────
    assert trim_report.get("style") == "dense", trim_report
    assert trim_report.get("candidate_source") == "match_kept", trim_report
    assert trim_report.get("clusters_total") == 3, trim_report
    assert trim_report.get("groups_total") == 2, trim_report
    assert trim_report.get("kept_aligned_dropped") == [DENSE_GROUP_OUT], trim_report
    assert DENSE_GROUP_SHORT not in trim_report.get("kept_aligned_dropped", []), trim_report
    assert DENSE_GROUP_LONG not in trim_report.get("kept_aligned_dropped", []), trim_report

    # ── 2. 正路径不受影响：组 1 被地板跳过、组 2 正常出片 ──────────────
    assert trim_report.get("skipped") == 1, trim_report
    assert trim_report.get("succeeded") == 1, trim_report
    assert trim_report.get("failed") == 0, trim_report
    trim_rows = trim_report.get("rows")
    assert isinstance(trim_rows, list) and len(trim_rows) == 1, trim_report
    long_row = trim_rows[0]
    assert int(long_row["group"]) == DENSE_GROUP_LONG, long_row
    assert long_row.get("status") == "ok", long_row
    assert long_row.get("style") == "dense", long_row
    assert float(long_row["duration"]) >= floor, long_row

    # ── 3. trimmed/ 只含 kept 内长组（组 2）；组 1（地板）/ 组 3（kept 外）无产物 ──
    trimmed_mp4s = sorted(p.name for p in trimmed.glob("*.mp4"))
    assert trimmed_mp4s == [f"group{DENSE_GROUP_LONG:02d}_精剪.mp4"], trimmed_mp4s
    assert not (trimmed / f"group{DENSE_GROUP_SHORT:02d}_精剪.mp4").exists()
    assert not (trimmed / f"group{DENSE_GROUP_OUT:02d}_精剪.mp4").exists()

    # ── 4. package 只出组 2 成片（组 3 无精剪 ⇒ 不进成片）──────────────
    _assert_packaged(kept_subset_fixture, output)
    long_key = f"{kept_subset_fixture.session}@{DENSE_SUBSET_LONG_RANGE[0]:.3f}"
    out_key = f"{kept_subset_fixture.session}@{DENSE_SUBSET_OUT_RANGE[0]:.3f}"
    short_key = f"{kept_subset_fixture.session}@{DENSE_SHORT_RANGE[0]:.3f}"
    # upload_prepare 会多产一份 ``<key>.published.mp4`` ⇒ 只比成片主文件
    packaged_names = sorted(
        p.name
        for p in kept_subset_fixture.packaged_dir.glob("*.mp4")
        if not p.name.endswith(".published.mp4")
    )
    assert packaged_names == [f"{long_key}.mp4"], packaged_names
    assert not (kept_subset_fixture.packaged_dir / f"{out_key}.mp4").exists()
    assert not (kept_subset_fixture.packaged_dir / f"{short_key}.mp4").exists()
    meta = json.loads(
        (kept_subset_fixture.packaged_dir / f"{long_key}.json").read_text(encoding="utf-8")
    )
    assert meta.get("title") == "香云纱盘扣上衣2", meta
