#!/usr/bin/env python
"""环节 5 发布 CLI（ADR-042：CDP 自动化 + mode 区分）。

**两个 mode**（ADR-042 决策 2）：

| mode | 点发布谁做 | 语义 |
|---|---|---|
| ``recheck``（默认） | **人** | 选文件→填表→定时后**停在点发布前**，回显表单；人确认后再点 |
| ``auto`` | **AI** | 选文件→填表→定时→**AI 点发布**→回读回填（**必须加 `--confirm`**） |

⚠️ **auto 的三道兜底**（ADR-042 决策 4，缺一不可）：
1. 填表后回读验证（title 非空 + hashtag 是 tag 结构）；
2. **title 非空硬校验**；
3. **发布前截图留档**。

⚠️ **回读失败 ⇒ `SUBMITTED_UNVERIFIED`，零自动重试**（ADR-015 决策 6）——
   已点发布但没读到视频 ID，可能已发也可能没发，**必须人去后台确认**。

用法::

    # recheck：跑完停在点发布前，回显表单
    uv run python scripts/run_publish.py --root data --session 20261207 \\
      --account my_account --only 20261207@3721.500

    # auto：AI 点发布（要人显式授权）
    uv run python scripts/run_publish.py --root data --session 20261207 \\
      --account my_account --only 20261207@3721.500 --mode auto --confirm

退出码（STD-002 §2，**全局统一**）：
- 0 = 成功（recheck 停在点发布前也算成功 —— 那是有效结论）
- 1 = 硬失败（连不上浏览器 / 页面结构变了 / 回读失败）
- 2 = 参数错误
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from liveclip.core.config import (
    AccountConfig,
    ConfigError,
    UploadConfig,
    load_account_config,
    load_default_account,
    load_step_config,
)
from liveclip.core.errors import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from liveclip.core.hashing import file_sha256
from liveclip.core.workspace import Workspace, resolve_unit_id
from liveclip.publish import PUBLISH_MODES, PublishError, PublishResult, TikTokPublisher
from liveclip.upload import UploadLedger, UploadRecord, UploadStatus

#: 上传账本默认路径（相对 root）
LEDGER_NAME = "upload.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="环节 5 发布（TikTok Studio，CDP 自动化）")
    parser.add_argument("--root", default="data", type=Path, help="落盘根目录（默认 data）")
    parser.add_argument("--session", required=True, help="场次 ID（如 20261207）")
    parser.add_argument(
        "--account",
        default=None,
        help=(
            "账号配置 key（``[accounts.<name>]``）—— 省略用顶层 default_account；"
            "缺段硬报错（ADR-048）"
        ),
    )
    parser.add_argument(
        "--location",
        default=None,
        help=("发布位置（覆盖账号配置的 ``[accounts.<name>].location``）—— 给空串 = 不填位置"),
    )
    parser.add_argument("--config", default=Path("config.toml"), type=Path, help="配置文件路径")
    parser.add_argument(
        "--only",
        default=None,
        help="只处理某一条（台账 key，如 20261207@3721.500）；省略 = 处理全部就绪条目",
    )
    parser.add_argument(
        "--mode",
        default=None,
        choices=PUBLISH_MODES,
        help="发布 mode（默认取 config 的 [steps.upload].mode = recheck）",
    )
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="**auto 模式点发布的显式授权** —— 不给则 auto 模式只跑到点发布前",
    )
    parser.add_argument(
        "--at",
        default=None,
        help="定时发布时间（ISO 8601，如 2026-12-15T12:00:00+08:00）—— 不给 = 不定时",
    )
    parser.add_argument(
        "--ledger",
        default=None,
        type=Path,
        help="上传账本 JSON 路径（默认 <root>/ledger/upload.json）",
    )
    parser.add_argument(
        "--video",
        default=None,
        type=Path,
        help="待发布视频路径（覆盖按 key 约定的自动查找）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将要做什么，**不开浏览器、不点发布**",
    )
    parser.add_argument(
        "--close-tab",
        action="store_true",
        help=(
            "recheck 成功后**关掉上传页 tab**（默认**保留** —— "
            "recheck 的意义就是「停在点发布前等人点」，关了人就点不了）。"
            "调试时反复跑、嫌 tab 堆积才加这个"
        ),
    )
    parser.add_argument(
        "--close-old-tabs",
        action="store_true",
        help=(
            "**开新 tab 之前**关掉浏览器里所有遗留的上传页 tab"
            "（⚠️ 会连人正在编辑的那个一起关掉 —— 确认没人手在点发布再用）"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )

    try:
        cfg: UploadConfig = load_step_config(args.config, "upload", UploadConfig)
        # ⚠️ **--account 语义升级为账号配置 key**（ADR-048 决策 3）：
        # 不传用 default_account 兜底；缺段硬报错，绝不静默回退到别的账号。
        account = args.account if args.account is not None else load_default_account(args.config)
        account_cfg: AccountConfig = load_account_config(args.config, account)
    except ConfigError as exc:
        print(f"参数错误：配置读取失败 —— {exc}", file=sys.stderr)
        return EXIT_USAGE

    mode = args.mode or cfg.mode
    if mode not in PUBLISH_MODES:
        print(f"参数错误：mode={mode!r} 非法（只支持 {'/'.join(PUBLISH_MODES)}）", file=sys.stderr)
        return EXIT_USAGE

    # ⚠️ **位置是账号级配置**（STD-009 §3.3 / ADR-048）—— 读 [accounts.<account>]。
    # 空 = 不填位置（字段本身可选）；--location 仍可显式覆盖。
    location = args.location if args.location is not None else account_cfg.location
    location_expect = account_cfg.location_expect

    packaged_dir = ws.output
    items = _collect_items(packaged_dir, args.only, ws.ledger / "edited.json")
    if not items:
        print(f"硬失败：{packaged_dir} 里没有可发布的成片元数据", file=sys.stderr)
        return EXIT_FAILED

    ledger_path = args.ledger or (ws.ledger / LEDGER_NAME)
    try:
        ledger = _load_ledger(ledger_path)
    except PublishError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return EXIT_FAILED

    try:
        when = _parse_when(args.at)
    except ValueError as exc:
        print(f"参数错误：{exc}", file=sys.stderr)
        return EXIT_USAGE

    print(
        f"mode = {mode}   账号 = {account}   位置 = {location or '(不填)'}   条目数 = {len(items)}"
    )
    if mode == "auto" and not args.confirm:
        print(
            "⚠️ auto 模式但**没给 --confirm** —— 本次只跑到点发布前"
            "（点发布是写操作，**放行权在人**，ADR-015 决策 3）"
        )

    publisher = TikTokPublisher()
    failed = 0
    deleted = _load_deleted_hashes(ledger_path.parent / "deleted.jsonl")

    # ⚠️ **先清遗留 tab**（2026-12-15）—— 上次跑 recheck 会留下 tab（默认保留，
    # 人在上面点发布）；反复跑会堆积。`--close-old-tabs` 显式清理。
    # ⚠️ **会连人正在编辑/正要点的那个一起关掉** ⇒ 默认不做。
    # ⚠️ **dry-run 不清**（2026-12-15）—— dry-run 的语义是「不开浏览器、不点发布」，
    # 关别人正在用的 tab 属于副作用 ⇒ dry-run 必须是零副作用。
    if args.close_old_tabs and not args.dry_run:
        olds = publisher.list_upload_tabs()
        for tab_id, _url in olds:
            with contextlib.suppress(Exception):
                publisher.close_tab_by_id(tab_id)
        print(f"已清理遗留上传页 tab：{len(olds)} 个")

    for key, meta, video in items:
        print(f"\n═══ {key} ═══")
        print(f"款号：{meta.get('style_code', '')}")
        print(f"视频：{video}")
        if args.dry_run:
            print("  （dry-run：不开浏览器）")
            continue
        # ⚠️ **幂等拦截**（ADR-015 决策 5/6）—— 重复发布**不可逆**：
        # 幂等键 = (开拍原片 sha256, account)。已 ``succeeded`` /
        # ``submitted_unverified`` 的**一律跳过**（回读未确认 ≠ 没发过）。
        source_sha = str(meta.get("_source_sha256", "") or "")
        if source_sha:
            warning = ledger.upload_warning(source_sha, account, deleted_hashes=deleted)
            if warning is not None:
                print(f"  ⛔ 跳过：{warning.message}")
                continue
        else:
            print(
                "  ⚠️ 缺开拍原片 hash（``_packaged/_raw/`` 里找不到）—— "
                "**本次无法判重**，重跑有重复发布风险"
            )
        # ⚠️ **tab 归属要分清**（2026-12-15）—— 上一条 recheck 成功后
        # **tab 是保留的**（人在上面点发布）⇒ 失败分支若无脑 `close_tab()`，
        # 会把**别人正要点的那个 tab** 误关掉。
        # ⇒ 只关「本条自己新开的那个」（tab id 变了才关）。
        tab_before = publisher.tab_id
        try:
            result = _publish_one(
                publisher=publisher,
                key=key,
                meta=meta,
                video=video,
                mode=mode,
                confirm=args.confirm,
                when=when,
                work_dir=ws.clips / "_publish" / key,
                close_tab=args.close_tab,
                location=location,
                location_expect=location_expect,
            )
        except PublishError as exc:
            failed += 1
            print(f"  ❌ {exc}", file=sys.stderr)
            # ⚠️ **recheck 失败 = 人工兜底，脚本不做任何自动动作**
            # （2026-12-15 用户口径：「recheck 情况下，失败就由人工兜底，
            #   不用做什么的其实」）。
            # ⇒ **不关 tab**：那个 tab 就是人要接手的那一个（可能已经填了
            #   正文/部分 hashtag，人可以直接在页面上补完再点发布）。
            # ⇒ **不重试**：重试是「按方法执行」，机器猜不出人想要什么。
            # ⇒ **不自动清场**：tab 堆积由显式 `--close-old-tabs` 解决。
            # auto 模式不同：它有 `--confirm` 授权（无人值守），失败必须收干净，
            # 否则下次重试会在脏状态上叠加。
            if mode == "auto":
                with contextlib.suppress(Exception):
                    if publisher.tab_id and publisher.tab_id != tab_before:
                        publisher.close_tab()
            else:
                print(
                    "  ⚠️ recheck 失败 ⇒ **交人工兜底**："
                    "脚本不做任何自动动作（不关 tab、不重试）。"
                    "tab 留在浏览器里，可直接在页面上补完再点发布；"
                    "不需要了用 `--close-old-tabs` 清。",
                    file=sys.stderr,
                )
            continue
        ledger = _record(ledger, ledger_path, result, account)
        print(f"  → status = {result.status}  video_id = {result.platform_video_id or '(未读到)'}")
        if result.message:
            print(f"  → {result.message}")
        _echo_form(result)

    if args.dry_run:
        print("\n✅ dry-run 完成（未开浏览器、未点发布）")
        return EXIT_OK
    if failed:
        print(f"\n❌ {failed} 条失败")
        return EXIT_FAILED
    print("\n✅ 完成")
    return EXIT_OK


def _echo_form(result: PublishResult) -> None:
    """**回显页面上的实际内容**（recheck 模式的核心目的 —— 给人看）。

    ⚠️ 打印的是**回读值**（页面上的真实 DOM），不是我们打算填的值 ——
    差在哪一眼就能看出来。
    """
    readback = result.readback
    if not readback:
        return
    print("  ── 页面回读 ──")
    caption = str(readback.get("caption", "") or "")
    print(f"  正文（{len(caption)} 字）：")
    for line in caption.split("\n"):
        print(f"    | {line}")
    mentions = int(readback.get("mentions", 0) or 0)
    tags = readback.get("hashtags", []) or []
    print(f"  话题：{mentions} 个 mention —— {', '.join(str(t) for t in tags) or '(无)'}")
    schedule = readback.get("schedule", []) or []
    if schedule:
        print(f"  定时：{', '.join(str(s) for s in schedule)}")
    location = str(readback.get("location", "") or "")
    print(f"  位置：{location or '(未填)'}")
    switches = readback.get("switches", {}) or {}
    if switches:
        print("  开关：")
        for name, state in switches.items():
            print(f"    {name} = {'开' if state else '关'}")
    if result.screenshot:
        print(f"  截图：{result.screenshot}")


def _publish_one(
    *,
    publisher: TikTokPublisher,
    key: str,
    meta: dict[str, Any],
    video: Path,
    mode: str,
    confirm: bool,
    when: datetime | None,
    work_dir: Path,
    close_tab: bool = False,
    location: str = "",
    location_expect: str = "",
) -> PublishResult:
    """跑一条的完整发布流程。"""
    title = str(meta.get("title", "") or "")
    description = str(meta.get("description", "") or "")
    hashtags = [str(h) for h in meta.get("hashtags", []) if str(h).strip()]

    # ⚠️ **title 非空硬校验**（ADR-042 决策 4 第 2 条）—— 不编造文案
    if not title.strip():
        raise PublishError("title 为空 —— **不编造文案**（ADR-015 决策 4）")

    source_sha = str(meta.get("_source_sha256", "") or "")
    published_sha = str(meta.get("_published_sha256", "") or "")

    publisher.open_tab()
    result = publisher.run(
        video=video,
        title=title,
        description=description,
        hashtags=hashtags,
        scheduled_at=when,
        location=location,
        location_expect=location_expect,
        work_dir=work_dir,
    )
    result.style_code = str(meta.get("style_code", "") or "")
    # ⚠️ **title 是对账回填的匹配键**（ADR-042 决策 6）
    result.title = title
    result.source_sha256 = source_sha
    result.published_sha256 = published_sha
    result.mode = mode

    # ── 回读验证（ADR-042 决策 4 第 1 条）─────────────────────────────
    readback = result.readback
    caption_now = str(readback.get("caption", ""))
    mentions = int(readback.get("mentions", 0) or 0)
    if not caption_now.strip():
        raise PublishError("回读 caption 为空 —— **不点发布**")
    if hashtags and mentions != len(hashtags):
        result.message = (
            f"⚠️ mention 数 {mentions} ≠ hashtag 数 {len(hashtags)} —— "
            "回读不一致（纯文本 `#词` 不算话题，ADR-042「最可能错的地方」）"
        )

    # ── 点发布 ───────────────────────────────────────────────────────
    should_publish = mode == "auto" and confirm
    if not should_publish:
        result.status = "pending"
        result.message = (
            result.message + " ｜ " if result.message else ""
        ) + "已停在点发布前（recheck 模式 / auto 未授权）—— 等人确认"
        # ⚠️ **recheck 成功后默认【保留 tab】**（2026-12-15 用户实测纠正）——
        # 之前这里无条件 `close_tab()`，理由是「调试时反复跑会堆到 10 个 tab」。
        # **但这跟 recheck 的语义直接矛盾**：recheck 存在的意义就是
        # 「表单填好、停在点发布前、**等人点发布**」⇒ tab 关了人根本点不了。
        # ⇒ 默认只**断 WS 连接**（`publisher.close()`），tab 留在浏览器里等人点。
        #   嫌 tab 堆积 ⇒ 显式加 `--close-tab`（调试场景），
        #   或下次跑之前加 `--close-old-tabs` 一次性清干净。
        if close_tab:
            publisher.close_tab()
            result.message += "（--close-tab：tab 已关）"
        else:
            publisher.close()
            result.message += "（tab 已保留，可直接在浏览器点发布）"
        return result

    # ⚠️ 洞 3（人工兜底，方案 b）：点发布是不可逆外发，记账(_record)在其后。
    # 此窗口崩溃 = 已发布但账本无记录 ⇒ 重跑重复发布。不加 PENDING 预写
    # （单人使用概率极低），人工兜底见 SOP §2.6。
    print(
        "  ⏳ 即将点发布 —— 此动作不可逆；若在「点发布后、记账前」崩溃，"
        "按 SOP §2.6 人工查后台确认是否已发布。",
        file=sys.stderr,
    )
    publisher.click_publish()
    video_id = publisher.read_video_id()
    if not video_id:
        # ⚠️ **已点发布但回读不到** ⇒ SUBMITTED_UNVERIFIED，**零自动重试**
        result.status = UploadStatus.SUBMITTED_UNVERIFIED.value
        result.message = (
            "已点发布但**回读不到视频 ID** —— 可能已发布也可能没发，"
            "**先去后台确认，不要直接重发**（ADR-015 决策 6）"
        )
        # auto 分支也要关 tab —— 发布动作已执行完，页面留着没意义
        with contextlib.suppress(Exception):
            publisher.close_tab()
        return result

    result.status = UploadStatus.SUCCEEDED.value
    result.platform_video_id = video_id
    result.message = "已发布并回读到视频 ID"
    # auto 分支：发布已完成 ⇒ 关 tab（点发布 + 读 video_id 都在同一个 tab 上，
    # 读完了就没必要留着）
    with contextlib.suppress(Exception):
        publisher.close_tab()
    return result


def _record(
    ledger: UploadLedger,
    ledger_path: Path,
    result: PublishResult,
    account: str,
) -> UploadLedger:
    """把结果写进上传账本（**逐条立即落盘**，spec §3.6）。"""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    record = UploadRecord(
        style_code=result.style_code,
        source_sha256=result.source_sha256,
        account=account,
        status=UploadStatus(result.status)
        if result.status in {s.value for s in UploadStatus}
        else UploadStatus.PENDING,
        platform_video_id=result.platform_video_id,
        published_sha256=result.published_sha256,
        # ⚠️ **定时发布要落账本**（ADR-042 决策 9）—— ``--at`` 定时时
        # result.scheduled_at 有值，漏传会导致对账把「预约中」误标 succeeded。
        scheduled_at=result.scheduled_at,
        # ⚠️ **title 是对账回填的匹配键**（ADR-042 决策 6）—— 作品列表里
        # 只有「标题+描述+hashtags」，**不含款号** ⇒ 账本不存 title
        # 就没法把作品列表的某条对回这条记录。
        title=result.title,
        message=result.message,
        updated_at=now,
    )
    ledger = ledger.with_record(record)
    ledger.save(ledger_path)
    return ledger


def _load_deleted_hashes(path: Path) -> frozenset[str]:
    """读平台侧删除账本（``deleted.jsonl``，每行一个原片 hash）。

    ⚠️ **「发过但已删」≠「发过」**（D-3）—— 用户在后台删了就是想重发，
    硬拦会卡死（spec §2.7 D-3）。文件不存在 = 还没有删除记录。
    """
    if not path.exists():
        return frozenset()
    out: set[str] = set()
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            value = line.strip()
            if value:
                out.add(value)
    except OSError:
        return frozenset()
    return frozenset(out)


def _collect_items(
    packaged_dir: Path,
    only: str | None,
    edited_ledger: Path | None = None,
) -> list[tuple[str, dict[str, Any], Path]]:
    """读 ``_packaged/*.json`` + 找对应成片文件。

    :param edited_ledger: 剪辑台账（``edited.json``）—— 用来找**开拍原片**
        （幂等身份）。给了就用它（**唯一可靠**），没给才退回目录扫描
    :return: ``(key, 元数据, 视频路径)`` 列表
    """
    if not packaged_dir.exists():
        return []
    ledger: dict[str, Any] = {}
    if edited_ledger is not None and edited_ledger.exists():
        try:
            loaded = json.loads(edited_ledger.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                ledger = loaded
        except (OSError, json.JSONDecodeError):
            ledger = {}
    out: list[tuple[str, dict[str, Any], Path]] = []
    for meta_path in sorted(packaged_dir.glob("*.json")):
        key = meta_path.stem
        if only and key != only:
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(meta, dict):
            continue
        video = packaged_dir / f"{key}.published.mp4"
        if not video.exists():
            video = packaged_dir / f"{key}.mp4"
        if not video.exists():
            continue
        meta["_source_sha256"] = _hash_of(packaged_dir / "_raw", key, ledger)
        meta["_published_sha256"] = file_sha256(video)
        out.append((key, meta, video))
    return out


def _hash_of(raw_dir: Path, key: str, ledger: dict[str, Any] | None = None) -> str:
    """取开拍原片 hash（**幂等身份**，ADR-015 决策 5）。

    ⚠️ **优先用台账记的 ``raw_clip_path``** —— 包装时记下的映射，
    是唯一可靠的对应关系（``_raw/`` 里的文件名是开拍 artifact ID，
    与台账 key 无关）。

    ⚠️ **回退必须无歧义**：``_raw/`` 里只有一个文件时可以安全回退；
    有多个文件时**按 mtime 取最新是错的** —— 那会把**别人的原片**配给这条，
    导致算错的幂等身份（**重复发布**不可逆）。
    ⇒ 多文件且无映射 ⇒ 返回空串（**不猜**）。
    """
    recorded = str((ledger or {}).get(key, {}).get("raw_clip_path", "") or "")
    if recorded:
        from liveclip.core.workspace import remap_legacy_path

        path = Path(recorded)
        if path.exists():
            return file_sha256(path)
        # 旧台账路径（data/sessions/<sid>/clips/_packaged/...）按 ADR-060 映射到 output/
        remapped = remap_legacy_path(recorded)
        if remapped is not None and remapped.exists():
            return file_sha256(remapped)
        legacy = raw_dir.parent.parent.parent / recorded
        if legacy.exists():
            return file_sha256(legacy)

    if not raw_dir.exists():
        return ""
    files = sorted(raw_dir.glob("*.mp4"))
    if len(files) == 1:
        return file_sha256(files[0])
    return ""


def _parse_when(raw: str | None) -> datetime | None:
    """解析 ``--at``（ISO 8601）。"""
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(
            f"--at 格式非法（要 ISO 8601，如 2026-12-15T12:00:00+08:00）：{exc}"
        ) from exc


def _load_ledger(path: Path) -> UploadLedger:
    """读上传账本。

    文件**不存在** = 空账本（首次运行）。
    文件**存在但读不出来**（损坏）= **抛 PublishError 报错拒发**，
    绝不静默返回空账本 —— 否则「已发过」的记录全丢，幂等失效，重复发布。
    """
    if not path.exists():
        return UploadLedger()
    try:
        return UploadLedger.load(path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PublishError(
            f"上传账本损坏，拒绝发布（避免重复上传）：{path}\n"
            f"  原因：{exc}\n"
            "  请手动修复账本后再跑；不确定就直接停下等人确认。"
        ) from exc


if __name__ == "__main__":
    raise SystemExit(main())
