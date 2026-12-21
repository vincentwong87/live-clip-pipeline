"""预筛（A-1）端到端 smoke（RES-011 黄金用例，纯 ffmpeg 零 LLM）。

## 测什么

**接线级**：``ingest_local → segment → cut → prescreen`` 真跑一遍，
验证预筛在**真实视频输入**下按期望判定（不是 mock 出来的）。

黄金用例（RES-011 §二）：

| 样片 | 结构 | 期望 |
|---|---|---|
| ps4 | 段01 = 160 正常 + 340 噪点 + 160 正常 | 低信息 ≈51% ⇒ **软标记 F2**，硬淘汰 0 |
| ps5 | 段01 = 30 正常 + 320 噪点 | 低信息 ≈91% ⇒ **硬淘汰 P1** + 软删除到 ``clips/_rejected/`` |

## 素材：一次性生成、枚举复用（用户 2026-12-16 定）

素材落在 ``~/.cache/liveclip-test-media/``，按内容哈希命名 ⇒ **第二次跑直接命中**
（实测首次 9 秒生成、命中 2 秒复验）。**不入 git**（56MB × 2 个用例）。

分辨率从 RES-011 的 720x1280 降到 180x320 —— 依据见
``tests/e2e/prescreen_fixtures.py`` 顶部：低信息判据看逐帧 YAVG、运动量判据
内部缩到 96 宽做差分，**都与原始分辨率无关**（已实测 YAVG=19.3 < 30、
运动量 min=2.27 > 2.0）。体积 2.7GB → 50MB，耗时 4分20秒 → 4.2 秒。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from prescreen_fixtures import ensure_media

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="session")
def media_cache() -> Path:
    """素材缓存目录。"""
    from prescreen_fixtures import media_cache_dir

    return media_cache_dir()


@pytest.fixture(scope="session")
def ps4_sample(media_cache: Path) -> Path:
    """ps4 样片（半废段）。"""
    return ensure_media("ps4", cache_dir=media_cache)


@pytest.fixture(scope="session")
def ps5_sample(media_cache: Path) -> Path:
    """ps5 样片（全废段）。"""
    return ensure_media("ps5", cache_dir=media_cache)


def _run_step(
    repo_root: Path, root: Path, session: str, step: str
) -> subprocess.CompletedProcess[str]:
    """跑一个 step（``scripts/run_step.py <step>``）。"""
    proc = subprocess.run(
        [
            sys.executable,
            "scripts/run_step.py",
            step,
            "--root",
            str(root),
            "--config",
            "config.toml",
            "--session",
            session,
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    assert proc.returncode == 0, f"步骤 {step} 失败\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
    return proc


def _ingest(
    repo_root: Path, root: Path, session: str, sample: Path
) -> subprocess.CompletedProcess[str]:
    """登记样片（``scripts/ingest_local.py`` —— 软链，不复制大文件）。"""
    proc = subprocess.run(
        [
            sys.executable,
            "scripts/ingest_local.py",
            "--local",
            str(sample),
            "--session",
            session,
            "--root",
            str(root),
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert proc.returncode == 0, f"登记失败\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
    return proc


def _prescreen_json(root: Path, session: str) -> dict[str, object]:
    path = root / "sessions" / session / "segments" / "prescreen.json"
    assert path.exists(), f"prescreen.json 没产出：{path}"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict), f"prescreen.json 根节点不是对象：{path}"
    return payload


def _run_prescreen_chain(
    repo_root: Path, root: Path, session: str, sample: Path
) -> dict[str, object]:
    """跑完整链路：ingest → segment → cut → prescreen，返回 preselect 结果。"""
    _ingest(repo_root, root, session, sample)
    _run_step(repo_root, root, session, "segment")
    _run_step(repo_root, root, session, "cut")
    _run_step(repo_root, root, session, "prescreen")
    return _prescreen_json(root, session)


def test_ps4_half_dead_segment_only_flagged(
    tmp_path: Path,
    ps4_sample: Path,
) -> None:
    """ps4：半废段 ⇒ 只软标记（F2），硬淘汰 0（RES-011 §二）。

    ⚠️ **只验到 prescreen.json 为止** —— chat_analysis 会因样片体积超上游
    1024MB 上限而失败，那是样片体积问题、不是流水线缺陷（RES-011 §3.2 明确）。
    """
    repo_root = Path(__file__).resolve().parents[2]
    root = tmp_path / "data"

    result = _run_prescreen_chain(repo_root, root, "ps4", ps4_sample)

    # 段数：2 段（段01 = 0-661s 半废，段02 = 670-990s 正常）
    segments = result.get("segments")
    assert isinstance(segments, list), f"prescreen.json 结构不对：{result}"
    assert len(segments) == 2, f"段数不对（期望 2）：{result}"

    # 段01 = 半废 ⇒ flagged（不是 rejected）
    first = segments[0]
    assert first.get("decision") == "flagged", f"段01 应为 flagged：{first}"
    # 软标记的原因码是 F*（低信息嫌疑 F2），不是 P*
    assert "P1" not in first.get("reasons", []), f"段01 不该被硬淘汰：{first}"

    # 汇总在 summary 里（不是顶层）
    summary = result.get("summary")
    assert isinstance(summary, dict), f"summary 结构不对：{result}"
    assert summary.get("rejected") == 0, f"硬淘汰数不对：{summary}"
    assert summary.get("flagged") == 1, f"软标记数不对：{summary}"
    assert summary.get("kept") == 1, f"保留数不对：{summary}"


def test_ps5_all_dead_segment_rejected(
    tmp_path: Path,
    ps5_sample: Path,
) -> None:
    """ps5：全废段 ⇒ 硬淘汰（P1）+ 软删除到 ``clips/_rejected/``（RES-011 §二）。"""
    repo_root = Path(__file__).resolve().parents[2]
    root = tmp_path / "data"

    result = _run_prescreen_chain(repo_root, root, "ps5", ps5_sample)

    segments = result.get("segments")
    assert isinstance(segments, list), f"prescreen.json 结构不对：{result}"
    assert len(segments) == 2, f"段数不对（期望 2）：{result}"

    # 段01 = 全废 ⇒ rejected（P1）
    first = segments[0]
    assert first.get("decision") == "rejected", f"段01 应为 rejected：{first}"
    assert "P1" in first.get("reasons", []), f"段01 淘汰原因应含 P1：{first}"

    # 汇总：硬淘汰 1、软标记 0
    summary = result.get("summary")
    assert isinstance(summary, dict), f"summary 结构不对：{result}"
    assert summary.get("rejected") == 1, f"硬淘汰数不对：{summary}"
    assert summary.get("flagged") == 0, f"软标记数不对：{summary}"
    assert summary.get("kept") == 1, f"保留数不对：{summary}"

    # 软删除：clip 文件移到 _rejected/（**不物理删** —— ADR-024 决策 4）
    rejected_dir = root / "sessions" / "ps5" / "clips" / "_rejected"
    assert rejected_dir.exists(), f"软删除目录没建：{rejected_dir}"
    moved = list(rejected_dir.rglob("*.mp4"))
    assert moved, f"_rejected/ 里没有 clip 文件：{rejected_dir}"


def test_prescreen_is_zero_llm(
    tmp_path: Path,
    ps4_sample: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """预筛是纯本地信号，**零模型调用、零付费**（config.toml §steps.prescreen 头注）。

    判据：把 MiniMax 的 API key 环境变量清掉 + 代理指向不可达地址，
    链路仍应跑通 ⇒ 证明预筛没碰 LLM。
    """
    repo_root = Path(__file__).resolve().parents[2]
    root = tmp_path / "data"

    env = dict(**__import__("os").environ)
    env["MINIMAX_API_KEY"] = ""
    env["MINIMAX_M_PLAN_KEY"] = ""
    env["HTTPS_PROXY"] = "http://127.0.0.1:9"
    env["HTTP_PROXY"] = "http://127.0.0.1:9"
    env["NO_PROXY"] = ""

    _ingest(repo_root, root, "ps4", ps4_sample)
    for step in ("segment", "cut", "prescreen"):
        proc = subprocess.run(
            [
                sys.executable,
                "scripts/run_step.py",
                step,
                "--root",
                str(root),
                "--config",
                "config.toml",
                "--session",
                "ps4",
            ],
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
        )
        assert proc.returncode == 0, (
            f"步骤 {step} 在断网下失败 ⇒ 预筛碰了 LLM\n{proc.stderr[-2000:]}"
        )
