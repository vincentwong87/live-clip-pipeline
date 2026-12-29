#!/usr/bin/env python
"""逐段跑 ``kaipai chat`` 内容分析（0 豆），产出段级分析文件。

**这是 ADR-013 决策 7.1 的执行器**：analysis 按段跑，不按场跑
（整场 3636s = 60.6min，超开拍「单视频 ≤ 20min」硬限）。

**落盘保留相对秒**（``analysis_segNN.json``）—— 时间轴平移在合并那一步做
（决策 7.2：``absolute = relative + 段.start``），原始证据不丢。

**prompt 逐字照抄 STD-006 §1.1**，只展开 ``{{duration}}`` 与 ``{{glossary_block}}``。
四句「不要出片」必须全在 —— 少了 agent 会自行编排，扣 40 豆。

用法::

    uv run python scripts/run_chat_analysis.py --session 20261207
    uv run python scripts/run_chat_analysis.py --session 20261207 --segments 2,3
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, TypedDict, cast

from liveclip.core.retry import RetryPolicy, run_with_retry
from liveclip.core.workspace import Workspace, resolve_unit_id


class _CallFailed(Exception):
    """一次调用失败（超时等）—— 交给重试层处理。"""


class SegmentResult(TypedDict):
    """单段跑批结果（``_process_segment`` 的返回值）。"""

    index: int
    ok: bool
    reason: str
    elapsed: float


class AnalysisPayload(TypedDict, total=False):
    """agent 返回的段级分析 JSON（结构由 STD-006 定，字段缺失是常态）。"""

    segments: list[dict[str, Any]]
    styles: list[dict[str, Any]]
    empty_frames: list[dict[str, Any]]
    _source: dict[str, Any]


# 术语表 —— STD-006 §1.2 展开规则，逐字照抄（13 行）
GLOSSARY_BLOCK = """四经绞罗（英文 Si Jing Jiao Luo gauze weave）—— ASR 常误识为：似锦角罗、四阴角罗、丝巾角落、市井角楼、市井角罗
绞罗（Jiao Luo gauze weave）—— 未标"四经"时禁写 Si Jing
花罗（Hua Luo / floral leno）—— 底布织法，非染整工艺
重缎（heavyweight satin）—— "重锻"是笔误，禁写
老缎（Lao Duan）—— 禁写 vintage/1970s/reclaimed/antique
顺纡绉（crinkled silk）
香云纱（Xiangyunsha / Gambiered Silk）
红云纱（Hongyunsha / red gambiered silk）
油丝（Yousi）—— 禁自造 oil silk
薯莨（shuliang）
浮光锦（Shu brocade）—— 禁写 Xiangyunsha
绵羊毛（Wool）—— ≠ Merino，写 Merino = 材质虚标
水溶羊毛 —— 禁写 Water-Soluble Wool，改 100% Wool + Water-soluble spun"""


def build_prompt(duration: float) -> str:
    """按 STD-006 §1.1 模板 + §1.2 展开规则生成 prompt。

    :param duration: 该段实际时长（秒），填进 ``{{duration}}``
    """
    prompt = _load_template().replace("{{duration}}", f"{duration:.0f}")
    return prompt.replace("{{glossary_block}}", GLOSSARY_BLOCK)


def _load_template() -> str:
    """从 STD-006 §1.1 抽模板原文（不手抄，避免抄错）。"""
    std = Path("docs/standards/006-kaipai-prompt-templates.md")
    if not std.exists():
        raise FileNotFoundError(f"找不到 {std}")
    text = std.read_text(encoding="utf-8")
    block = text.split("### 1.1 模板", 1)[1].split("```", 2)[1]
    return block.strip()


def verify_prompt(prompt: str) -> None:
    """**铁律校验**：四句「不要出片」必须全在，否则可能扣 40 豆。"""
    required = [
        "不要生成任何成片",
        "不要调用混剪或模板",
        "不要出片",
        "只输出分析结果，等我确认后再决定是否出片",
    ]
    missing = [r for r in required if r not in prompt]
    if missing:
        raise ValueError(f"prompt 缺少禁出片的句子：{missing} —— 可能扣 40 豆，拒绝发送")


def extract_json(text: str) -> AnalysisPayload:
    """从 agent 文本里抽出 ```json 块。

    ⚠️ **agent 输出的 JSON 常带裸控制字符**（实测段09：summary 里的换行
    没转义成 ``\\n``，严格 JSON 解析报 ``Invalid control character``）。
    ⇒ 用 ``strict=False`` 容忍 —— Python 的 ``json`` 文档明确支持这个模式
    （控制字符宽松解析），且**只放宽字符层，不改结构**。
    """
    match = re.search(r"```json\s*(\{.*?\})\s*```", text, re.S)
    if not match:
        raise ValueError("agent 文本里没有 ```json 块")
    raw = match.group(1)
    try:
        return cast("AnalysisPayload", json.loads(raw))
    except json.JSONDecodeError:
        # 退一步：容忍裸控制字符
        return cast("AnalysisPayload", json.loads(raw, strict=False))


def extract_text(stdout: str) -> str:
    """从 CLI 的 SSE 输出里取 agent 最终文本。

    ⚠️ **输出结构不固定**（实测）：
    - 段01（1 个 task）→ ``execution.result.data.result.task.status.message.parts[].text``
    - 段02（2 个 task：transcript 分析 + scene 分析）→ ``execution.result.data.result.message.parts[]``
      ＋ 后续每个 task 各一行（无 ``event`` 字段），**最后一行不是总结果**

    ⇒ 做法：先在 ``execution.result`` 里找，找不到再扫所有 task 的 parts，
    **把所有候选文本拼起来**（多 task 时 JSON 可能分散在各 task 的输出里）。
    """
    lines = [line for line in stdout.strip().splitlines() if line.strip()]
    if not lines:
        raise ValueError("CLI 输出为空")

    texts: list[str] = []

    def collect(node: object) -> None:
        """递归收集所有 parts[].text。"""
        if isinstance(node, dict):
            parts = node.get("parts")
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, dict):
                        value = part.get("text")
                        if isinstance(value, str) and value.strip():
                            texts.append(value)
            for value in node.values():
                if isinstance(value, (dict, list)):
                    collect(value)
        elif isinstance(node, list):
            for item in node:
                collect(item)

    for line in lines:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        # 只收 message 里的文本（parts），不收 metadata 等噪声
        collect(payload.get("data", {}).get("result", {}))

    if not texts:
        raise ValueError("CLI 输出里没有 agent 文本")

    # 去重（多 task 可能回同一段文本），保序
    seen: set[str] = set()
    unique: list[str] = []
    for t in texts:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return "\n".join(unique)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="逐段跑 kaipai chat 内容分析（0 豆）")
    parser.add_argument("--root", default="data", type=Path)
    parser.add_argument("--session", required=True)
    parser.add_argument("--segments", default=None, help="只跑这几段（逗号分隔，如 2,3）")
    parser.add_argument("--timeout", default=1800.0, type=float)
    parser.add_argument(
        "--concurrency",
        default=1,
        type=int,
        help="并发路数。1 = 串行（默认，向后兼容）；>1 = 并发跑多段",
    )
    parser.add_argument(
        "--retry-attempts",
        default=1,
        type=int,
        help=(
            "单段失败的最大尝试次数（含首次）。**1 = 不重试**（1.0 语义：丢弃继续）；"
            ">1 = 指数退避重试（ADR-019 决策 1 的 2.0 档）"
        ),
    )
    parser.add_argument(
        "--retry-base-delay",
        default=2.0,
        type=float,
        help="退避基数（秒）—— 第 n 次重试前等 base * 2^(n-1)",
    )
    parser.add_argument(
        "--retry-check-history",
        default=True,
        action=argparse.BooleanOptionalAction,
        help="重试前查 kaipai history 防重复建会话（默认开；--no-retry-check-history 关）",
    )
    args = parser.parse_args(argv)

    if args.concurrency < 1:
        print("参数错误：--concurrency 必须 ≥ 1", file=sys.stderr)
        return 2

    ws = Workspace(
        root=args.root,
        session_id=resolve_unit_id(args.session, config_path=getattr(args, "config", None)),
    )
    seg_dir = ws.segments
    plan_path = seg_dir / "plan.json"
    if not plan_path.exists():
        print(f"硬失败：缺少 {plan_path}", file=sys.stderr)
        return 1

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    segments = plan["ledger"]["segments"]

    wanted: set[int] | None = None
    if args.segments:
        wanted = {int(x) for x in args.segments.split(",") if x.strip()}

    # ── 挑出需要跑的段（幂等跳过的段不进任务队列）────────────────────────
    todo: list[tuple[int, dict[str, Any]]] = []
    for index, seg in enumerate(segments, start=1):
        if wanted is not None and index not in wanted:
            continue
        out_path = seg_dir / f"analysis_seg{index:02d}.json"
        if out_path.exists():
            print(f"⏭  段{index:02d} 已存在 {out_path.name}，跳过")
            continue
        todo.append((index, seg))

    if not todo:
        print("\n完成 0 段（全部已存在，幂等命中）")
        return 0

    print(f"\n待跑 {len(todo)} 段 ｜ 并发 {args.concurrency} 路")

    results = _run_all(todo, seg_dir=seg_dir, clips_dir=ws.clips, args=args)

    total = len(results)
    failures = [r for r in results if not r["ok"]]
    failed = len(failures)

    print(f"\n完成 {total} 段" + (f"，失败 {failed} 段" if failed else ""))
    if failures:
        print("失败段：")
        for item in failures:
            print(f"  - {item['reason']}")
        print(
            "可用 `--segments <编号>` 单段补跑"
            "（如 --segments 5,6）。**不自动重试**（ADR-019 决策 1）。"
        )
    # **只要还有段成功就返回 0** —— run_batch 看到非 0 会停掉后续步骤，
    # 「丢弃继续」就白改了。全段失败才返回 1。
    # ⚠️ ``total == 0`` = 没有需要跑的段（全部已存在，幂等命中）⇒ 也算成功。
    if total == 0:
        return 0
    return 0 if (total - failed) > 0 else 1


def _run_all(
    todo: list[tuple[int, dict[str, Any]]],
    *,
    seg_dir: Path,
    clips_dir: Path,
    args: argparse.Namespace,
) -> list[SegmentResult]:
    """跑所有待跑段。并发 >1 时用线程池；汇总从 future 结果收集。

    ⚠️ **汇总不共享可变变量** —— 线程竞争会丢计数。
    """
    if args.concurrency <= 1:
        return [
            _process_segment(index, seg, seg_dir=seg_dir, clips_dir=clips_dir, args=args)
            for index, seg in todo
        ]

    from concurrent.futures import ThreadPoolExecutor, as_completed

    results: list[SegmentResult] = []
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {
            pool.submit(
                _process_segment, index, seg, seg_dir=seg_dir, clips_dir=clips_dir, args=args
            ): index
            for index, seg in todo
        }
        for future in as_completed(futures):
            index = futures[future]
            # 单段异常不能让整批崩 —— 记失败继续
            try:
                results.append(future.result())
            except Exception as exc:
                results.append(
                    SegmentResult(
                        index=index,
                        ok=False,
                        reason=f"段{index:02d} 异常（{exc}）",
                        elapsed=0.0,
                    )
                )
    results.sort(key=lambda r: r["index"])
    return results


def _process_segment(
    index: int,
    seg: dict[str, Any],
    *,
    seg_dir: Path,
    clips_dir: Path,
    args: argparse.Namespace,
) -> SegmentResult:
    """跑一个段，落盘 ``analysis_segNN.json``。

    **失败语义**（ADR-019 决策 1）：超时 / 退出码非 0 / 解析失败
    **都只丢这一段**，不中断整批。

    :return: ``{"index", "ok", "reason", "elapsed"}``
    """
    out_path = seg_dir / f"analysis_seg{index:02d}.json"
    start = float(seg["start"])
    end = float(seg["end"])
    duration = float(seg["duration"])
    clip = _find_clip(clips_dir, index, start, end)
    if clip is None:
        print(f"❌ 段{index:02d} 找不到 clip（{start:.0f}-{end:.0f}）", file=sys.stderr)
        return {
            "index": index,
            "ok": False,
            "reason": f"段{index:02d} 找不到 clip",
            "elapsed": 0.0,
        }

    prompt = build_prompt(duration)
    verify_prompt(prompt)

    print(f"▶  段{index:02d} [{start:.0f}-{end:.0f}] {duration:.0f}s  clip={clip.name}")
    began = time.monotonic()

    # ── 调用 + 重试（ADR-019 决策 1）──────────────────────────────────
    # **重试机制是通道无关的**（core.retry）—— 通道换本地 ASR + 本地 LLM
    # 时这层不用重写（ADR-019 决策 2）。
    # ⚠️ **默认 max_attempts=1 = 1.0 语义（丢弃继续）** —— 2.0 才开重试。
    policy = RetryPolicy(
        max_attempts=max(1, args.retry_attempts),
        base_delay=args.retry_base_delay,
        check_history=args.retry_check_history,
    )
    # 会话指纹 = prompt 前 60 字 —— history 的 title 里带 prompt 开头
    fingerprint = prompt[:60]

    def _attempt(_n: int) -> subprocess.CompletedProcess[str]:
        try:
            proc = subprocess.run(
                [
                    "kaipai",
                    "chat",
                    "--video-file",
                    str(clip),
                    "-p",
                    prompt,
                ],
                capture_output=True,
                text=True,
                timeout=args.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise _CallFailed(f"超时（>{args.timeout:.0f}s）") from exc
        if proc.returncode != 0:
            # **退出码非 0 也算失败** ⇒ 抛出去让重试层处理
            raise _CallFailed(f"退出码 {proc.returncode}：{proc.stderr[-300:]}")
        return proc

    def _on_retry(attempt: int, wait: float, error: str) -> None:
        print(
            f"   ↻ 段{index:02d} 第 {attempt} 次尝试失败（{error}），{wait:.0f}s 后重试",
            file=sys.stderr,
        )

    result = run_with_retry(_attempt, policy, fingerprint=fingerprint, on_retry=_on_retry)
    elapsed = time.monotonic() - began

    if not result.outcome.ok:
        error = result.outcome.error
        if "超时" in error:
            print(
                f"   ⏱ 段{index:02d} 超时（尝试 {result.outcome.attempts} 次），废弃继续",
                file=sys.stderr,
            )
            reason = (
                f"段{index:02d} 超时（>{args.timeout:.0f}s，尝试 {result.outcome.attempts} 次）"
            )
        elif "退出码" in error:
            print(
                f"   ❌ 退出码错误（尝试 {result.outcome.attempts} 次）：{error}",
                file=sys.stderr,
            )
            reason = f"段{index:02d} {error}"
        else:
            print(
                f"   ❌ 失败（尝试 {result.outcome.attempts} 次）：{error}",
                file=sys.stderr,
            )
            reason = f"段{index:02d} {error}"
        if result.outcome.reused_session:
            print(
                f"   ⚠️ history 里已有匹配会话（{len(result.history)} 个）—— "
                "远端可能已建会话，不要直接重发",
                file=sys.stderr,
            )
        else:
            print("   ⚠️ 可能已创建会话 —— 先 `kaipai history` 查，不要直接重发", file=sys.stderr)
        # **不中断整批** —— 单段失败不该让后面的段也跑不成
        return {
            "index": index,
            "ok": False,
            "reason": reason,
            "elapsed": elapsed,
        }

    proc = result.outcome.value
    if proc is None:
        return {
            "index": index,
            "ok": False,
            "reason": f"段{index:02d} 重试后仍无结果",
            "elapsed": elapsed,
        }

    try:
        text = extract_text(proc.stdout)
        payload = extract_json(text)
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"   ❌ 解析失败：{exc}", file=sys.stderr)
        print(f"   原始文本已存 /tmp/chat_seg{index:02d}_raw.txt（供人工补救）", file=sys.stderr)
        Path(f"/tmp/chat_seg{index:02d}_raw.txt").write_text(proc.stdout, encoding="utf-8")
        # **不中断整批** —— 单段解析失败不该让后面的段也跑不成
        return {
            "index": index,
            "ok": False,
            "reason": f"段{index:02d} 解析失败（{exc}）",
            "elapsed": elapsed,
        }

    payload["_source"] = {
        "segment_index": index,
        "segment_start": start,
        "segment_end": end,
        "clip_path": str(clip),
        "duration": duration,
        "wall_clock_seconds": round(elapsed, 1),
        "note": "时间为**相对本段**的秒；合并时 absolute = relative + segment_start（ADR-013 决策 7.2）",
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"   ✅ 段{index:02d} {elapsed:.1f}s  segments={len(payload.get('segments', []))} "
        f"styles={len(payload.get('styles', []))} "
        f"empty={len(payload.get('empty_frames', []))} → {out_path.name}"
    )
    return {"index": index, "ok": True, "reason": "", "elapsed": elapsed}


def _find_clip(clips_dir: Path, index: int, start: float, end: float) -> Path | None:
    """找段的 clip 文件。

    ⚠️ 目录名用的是**四舍五入**的秒（段10 目录 ``3376-3636`` vs plan 的
    ``3376-3635.987``），所以不能只按 plan 的值拼路径 —— 直接扫目录。
    """
    pending = clips_dir / "_pending"
    if not pending.exists():
        return None
    for directory in pending.iterdir():
        candidate = directory / f"clip_{index:02d}.mp4"
        if candidate.exists():
            return candidate
    return None


if __name__ == "__main__":
    raise SystemExit(main())
