#!/usr/bin/env python
"""prompt-03-account-config 验收真跑脚本（ADR-048）。

产出 ``data/spike/account-config/verify.json``。全部在临时目录操作，不修改仓库
``config.toml`` / 不写 ``data/sessions``（仅读源场次数据 + 拷贝/软链）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
SESSION = "7719888801599179541"
COPY_SESSION = "7716544547778398996"
OUT = REPO / "data/spike/account-config"
REAL_CFG = REPO / "config.toml"
REAL_SESSION = REPO / "data/sessions" / SESSION
REAL_RECUT = REPO / "data/recut" / SESSION
NOW = "2026-12-19T09:00:00+08:00"

KL_SECTION = """
# —— 验证用临时第二账号（只写临时 config，不改仓库 config.toml）——
[accounts.tiktok_kl]
platform = "tiktok"
hashtag_base = ["香云纱", "丝绸", "吉隆坡", "马来西亚"]
location = "吉隆坡双子塔"
location_expect = "吉隆坡双子塔"
schedule_slots = ["09:30", "18:30"]
max_per_day = 2
style = "original"
glossary = "docs/standards/005-fabric-glossary-kl.md"
"""


def _run(argv: list[str]) -> dict[str, Any]:
    proc = subprocess.run(argv, cwd=REPO, capture_output=True, text=True)
    return {
        "argv": argv,
        "returncode": proc.returncode,
        "stdout_head": proc.stdout[:1200],
        "stdout_tail": proc.stdout[-1200:],
        "stderr_tail": proc.stderr[-1200:],
    }


def _prepare_root(tmp: Path) -> Path:
    root = tmp / "data"
    pkg_real = REAL_SESSION / "clips/_packaged"
    pkg = root / "sessions" / SESSION / "clips/_packaged"
    pkg.mkdir(parents=True)
    for j in pkg_real.glob("*.json"):
        shutil.copy(j, pkg / j.name)
    for c in pkg_real.glob("*.cover.jpg"):
        shutil.copy(c, pkg / c.name)
    for mp4 in pkg_real.glob("*.mp4"):
        os.symlink(mp4, pkg / mp4.name)
    raw_dir = pkg / "_raw"
    raw_dir.mkdir()
    # 每条成片一个不同的假原片（否则 plan_upload_batch 判「原片重复」硬阻断）
    edited: dict[str, dict[str, str]] = {}
    raws = tmp / "raws"
    raws.mkdir()
    for idx, j in enumerate(sorted(pkg_real.glob("*.json"))):
        raw = raws / f"{j.stem}_raw.mp4"
        raw.write_bytes(f"raw-{j.stem}".encode() * 128)
        edited[j.stem] = {"raw_clip_path": str(raw)}
    ledger_dir = root / "ledger"
    ledger_dir.mkdir(parents=True)
    (ledger_dir / "edited.json").write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")
    seg = root / "sessions" / SESSION / "segments"
    seg.mkdir(parents=True)
    shutil.copy(REAL_SESSION / "segments/copy.json", seg / "copy.json")
    recut = root / "recut" / SESSION
    recut.mkdir(parents=True)
    shutil.copy(REAL_RECUT / "quality_checklist.json", recut / "quality_checklist.json")
    return root


def proc_stdout(argv: list[str]) -> str:
    return subprocess.run(argv, cwd=REPO, capture_output=True, text=True).stdout


def _upload_prepare(
    root: Path, cfg: Path, tmp: Path, *, account: str | None, tag: str
) -> dict[str, Any]:
    report_dir = root / "reports"
    if report_dir.exists():
        shutil.rmtree(report_dir)
    argv = [
        sys.executable,
        "scripts/run_upload_prepare.py",
        "--root",
        str(root),
        "--config",
        str(cfg),
        "--session",
        SESSION,
        "--dry-run",
        "--now",
        NOW,
        "--ledger",
        str(tmp / f"upload_{tag}.json"),
        "--deleted",
        str(tmp / f"deleted_{tag}.jsonl"),
    ]
    if account is not None:
        argv += ["--account", account]
    res = _run(argv)
    reports = sorted(report_dir.glob("upload-prepare-*.json")) if report_dir.exists() else []
    payload = json.loads(reports[-1].read_text(encoding="utf-8")) if reports else None
    res["report"] = (
        {
            "account": payload["account"],
            "summary": payload["summary"],
            "scheduled_at": [i.get("scheduled_at") for i in payload["items"]],
            "keys": [i["key"] for i in payload["items"]],
            "release": [i.get("release") for i in payload["items"]],
        }
        if payload
        else None
    )
    return res


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="acct_cfg_"))
    base_text = REAL_CFG.read_text(encoding="utf-8")
    cfg_kl = tmp / "config_kl.toml"
    cfg_kl.write_text(base_text + KL_SECTION, encoding="utf-8")

    # douyin：只把 [accounts.tiktok_xys] 下第一条 platform 改成 douyin
    lines = base_text.splitlines()
    out_lines: list[str] = []
    hit_xys = False
    for line in lines:
        if line.strip() == "[accounts.tiktok_xys]":
            hit_xys = True
        elif line.startswith("[") and line.strip() != "[accounts.tiktok_xys]":
            hit_xys = False
        if hit_xys and line.strip() == 'platform = "tiktok"':
            out_lines.append('platform = "douyin"')
        else:
            out_lines.append(line)
    cfg_douyin = tmp / "config_douyin.toml"
    cfg_douyin.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    cfg_nodefault = tmp / "config_nodefault.toml"
    cfg_nodefault.write_text(
        "\n".join(l for l in lines if not l.strip().startswith("default_account")) + "\n",
        encoding="utf-8",
    )

    # 去掉 accounts 整段 + default_account（测 [accounts] 完全不存在）
    cfg_noaccounts_lines: list[str] = []
    skipping = False
    for line in lines:
        s = line.strip()
        if s == "[accounts.tiktok_xys]":
            skipping = True
            continue
        if skipping and s.startswith("[") and not s.startswith("[accounts"):
            skipping = False
        if not skipping and not s.startswith("default_account"):
            cfg_noaccounts_lines.append(line)
    cfg_noaccounts = tmp / "config_noaccounts.toml"
    cfg_noaccounts.write_text("\n".join(cfg_noaccounts_lines) + "\n", encoding="utf-8")

    root = _prepare_root(tmp)
    result: dict[str, Any] = {"tmp_dir": str(tmp), "runs": {}}
    runs = result["runs"]

    # ── 验收 3 / 1：default_account 与 tiktok_xys vs tiktok_kl ───────────
    runs["prepare_default"] = _upload_prepare(root, REAL_CFG, tmp, account=None, tag="default")
    runs["prepare_xys"] = _upload_prepare(
        root, REAL_CFG, tmp, account="tiktok_xys", tag="xys"
    )
    runs["prepare_kl"] = _upload_prepare(root, cfg_kl, tmp, account="tiktok_kl", tag="kl")
    runs["prepare_kl_back_xys"] = _upload_prepare(
        root, cfg_kl, tmp, account="tiktok_xys", tag="kl_xys"
    )

    # ── 验收 2：缺段报错 ─────────────────────────────────────────────────
    runs["prepare_nosuch"] = _upload_prepare(root, REAL_CFG, tmp, account="nosuch", tag="nosuch")
    runs["publish_nosuch"] = _run(
        [
            sys.executable,
            "scripts/run_publish.py",
            "--root",
            str(root),
            "--config",
            str(REAL_CFG),
            "--session",
            SESSION,
            "--account",
            "nosuch",
            "--dry-run",
            "--ledger",
            str(tmp / "pub_nosuch.json"),
        ]
    )

    # ── 验收 4：platform 未实现 ─────────────────────────────────────────
    runs["prepare_douyin"] = _upload_prepare(
        root, cfg_douyin, tmp, account="tiktok_xys", tag="douyin"
    )

    # ── 验收 5 降级契约：缺 default_account / 无 accounts 段 ─────────────
    runs["prepare_nodefault"] = _upload_prepare(
        root, cfg_nodefault, tmp, account=None, tag="nodefault"
    )
    runs["prepare_noaccounts"] = _upload_prepare(
        root, cfg_noaccounts, tmp, account=None, tag="noaccounts"
    )

    # ── 验收 7：run_publish dry-run 位置填充 ────────────────────────────
    def _publish(cfg: Path, *, account: str | None, tag: str, location: str | None = None) -> dict:
        argv = [
            sys.executable,
            "scripts/run_publish.py",
            "--root",
            str(root),
            "--config",
            str(cfg),
            "--session",
            SESSION,
            "--dry-run",
            "--ledger",
            str(tmp / f"pub_{tag}.json"),
        ]
        if account is not None:
            argv += ["--account", account]
        if location is not None:
            argv += ["--location", location]
        res = _run(argv)
        full_stdout = proc_stdout(argv)
        res["header"] = next(
            (l for l in full_stdout.splitlines() if l.startswith("mode = ")), None
        )
        return res

    runs["publish_default"] = _publish(REAL_CFG, account=None, tag="default")
    runs["publish_kl"] = _publish(cfg_kl, account="tiktok_kl", tag="kl")
    runs["publish_kl_empty_location"] = _publish(
        cfg_kl, account="tiktok_kl", tag="kl_empty", location=""
    )

    # ── 验收 5：文字侧配置注入（Python 层实读）─────────────────────────
    from dataclasses import asdict

    from liveclip.core import config as cfgmod
    from liveclip.core.config import (
        AsrConfig,
        CopyConfig,
        SubCopyConfig,
        load_account_config,
        load_default_account,
        load_step_config,
    )

    inject: dict[str, Any] = {
        "copy_default": asdict(load_step_config(REAL_CFG, "copy", CopyConfig)),
        "subcopy_default": {
            k: v
            for k, v in asdict(load_step_config(REAL_CFG, "subcopy", SubCopyConfig)).items()
            if k in ("hashtag_base", "glossary_path")
        },
        "asr_default_glossary_path": load_step_config(REAL_CFG, "asr", AsrConfig).glossary_path,
        "subcopy_kl": {
            k: v
            for k, v in asdict(
                load_step_config(cfg_kl, "subcopy", SubCopyConfig, account="tiktok_kl")
            ).items()
            if k in ("hashtag_base", "glossary_path")
        },
        "copy_kl_hashtag_base": load_step_config(
            cfg_kl, "copy", CopyConfig, account="tiktok_kl"
        ).hashtag_base,
        "asr_kl_glossary_path": load_step_config(
            cfg_kl, "asr", AsrConfig, account="tiktok_kl"
        ).glossary_path,
        "default_account_str": load_default_account(REAL_CFG),
        "account_xys": asdict(load_account_config(REAL_CFG, "tiktok_xys")),
        "account_kl": asdict(load_account_config(cfg_kl, "tiktok_kl")),
        "removed_symbols": {
            "HashtagConfig": hasattr(cfgmod, "HashtagConfig"),
            "load_hashtag_config": hasattr(cfgmod, "load_hashtag_config"),
            "in_all_hashtag": [
                n for n in cfgmod.__all__ if "hashtag" in n.lower() or "Hashtag" in n
            ],
        },
        "toml_clean": {},
    }
    import tomllib

    payload = tomllib.loads(base_text)
    inject["toml_clean"] = {
        "top_level_hashtag_present": "hashtag" in payload,
        "upload_keys": sorted(payload["steps"]["upload"].keys()),
        "asr_glossary_path_present": "glossary_path" in payload["steps"]["asr"],
        "subcopy_glossary_path_present": "glossary_path" in payload["steps"]["subcopy"],
        "default_account": payload.get("default_account"),
        "account_keys": sorted(payload.get("accounts", {}).get("tiktok_xys", {}).keys()),
        "copy_hashtag_base_present": "hashtag_base" in payload["steps"]["copy"],
        "subcopy_hashtag_base_present": "hashtag_base" in payload["steps"]["subcopy"],
    }
    result["injection"] = inject

    # ── 验收 5：run_copy dry-run（文字侧 CLI，无 --account）─────────────
    result["run_copy_dry_run"] = _run(
        [
            sys.executable,
            "scripts/run_copy.py",
            "--root",
            "data",
            "--session",
            COPY_SESSION,
            "--dry-run",
        ]
    )

    # ── 验收 1 补充：纯配置加载层的报错文本 ──────────────────────────────
    errs = {}
    for label, fn in {
        "load_account_nosuch": lambda: load_account_config(REAL_CFG, "nosuch"),
        "load_default_missing": lambda: load_default_account(cfg_nodefault),
        "load_account_noaccounts": lambda: load_account_config(cfg_noaccounts, "tiktok_xys"),
        "load_account_douyin": lambda: load_account_config(cfg_douyin, "tiktok_xys"),
    }.items():
        try:
            fn()
            errs[label] = None
        except Exception as exc:  # noqa: BLE001
            errs[label] = f"{type(exc).__name__}: {exc}"
    result["config_errors"] = errs

    (OUT / "verify.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str)[:6000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
