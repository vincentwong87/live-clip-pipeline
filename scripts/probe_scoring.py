#!/usr/bin/env python3
"""选片八维打分 **dry-run 探针**（prompt §27.2 第 2 条，ADR-036 决策 3/4/5）。

⚠️ **本文件是探针，不是生产实现** —— 打分函数**刻意不落在
``src/liveclip/``**（红线：等 review 分数合理再正式化成 ``scoring.py``）。
本文件里的评分规则全是**初值**，阈值/权重/词库都不自己改（prompt §27.3 第 5 条）。

⚠️ **2026-12-15（ADR-044 任务二）已 session 化**，但**仍未正式化**：
- **session 化**（本轮做）—— 新增 ``--session``，输入读
  ``data/sessions/<session>/segments/``、质检清单读
  ``data/recut/<session>/quality_checklist.json``、产出落
  ``data/recut/<session>/scoring/``；不给 ``--session`` 时保留探针期硬编码
  默认路径（复现用）。
- **正式化（未做，红线）** —— RES-030/031/032/033 **每一篇**的「留给后续」
  都写着「打分函数正式化（``scoring.py``）→ **待分数 review 通过后另行指令**」，
  RES-033 §5 红线自查第 3 条也确认「打分仍探针、不进生产代码」，
  **至今无「分数 review 通过」的记录** ⇒ 不擅自搬进 ``src/liveclip/``。
  ⚠️ **编排层仍调用本探针**（ADR-044 决策 1 的 scoring 环节）⇒ 主链路能跑通，
  但 ``quality_score.json`` 是**探针产出**，不是正式 step 的产出。

**三层结构**（ADR-036 决策 2）：

1. **前置硬过滤** —— 黑帧/静音/孤组（这里只做**标注**，不改判），
   不进分；
2. **八维质量分**（0–100）—— 本文件的主体；
3. **选片调权** —— 同款发布间隔系数，**独立层**，不混进质量分。

**最终选片分 = 质量分 × 调权系数**。

**0 豆 0 LLM**：纯计算 + 已落盘数据。

用法::

    .venv/bin/python scripts/probe_scoring.py
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from liveclip.copy import (  # noqa: E402
    group_dense_units_into_adjacent_groups,
    parse_dense_units,
    parse_transcript_sentences,
    split_orphan_groups,
)
from liveclip.core.config import ScoreConfig, load_step_config  # noqa: E402
from liveclip.glossary import (  # noqa: E402
    correct_text,
    load_carrier_words,
    load_strong_selling_points,
    load_weak_selling_points,
    match_selling_points,
)

# ═══════════════════════════════════════════════════════════════════
# 常量（ADR-036 决策 3/4/5 的初值 —— ⚠️ 全是初值，不自己调）
# ═══════════════════════════════════════════════════════════════════

#: 八维**权重** —— **从 `config.toml [steps.score]` 读**（ADR-037 决策 4）。
#:
#: ⚠️ **代码里不存权重** —— 探针启动时从 config 读（见 :func:`_load_weights`）。
#: 兜底默认值仅在 **config 段缺失**时用，且会显式打印告警。
#:
#: **校准后结构**（ADR-036 决策 3 第 1 轮）：节奏 50% > 内容 40% > 时长 10%。
DEFAULT_WEIGHTS: dict[str, float] = {
    "duration_fit": 0.10,
    "selling_density": 0.15,
    "topic_entry": 0.17,
    "unit_switch": 0.10,
    "silence_ratio": 0.08,
    "selling_richness": 0.15,
    "strong_selling": 0.15,
    "topic_completeness": 0.10,
}

#: 维度中文名（报告用）。
DIM_LABELS: dict[str, str] = {
    "duration_fit": "时长适配",
    "selling_density": "卖点密度",
    "topic_entry": "进题速度",
    "unit_switch": "单元切换",
    "silence_ratio": "气口占比",
    "selling_richness": "卖点丰富度",
    "strong_selling": "强卖点占比",
    "topic_completeness": "话题完整度",
}

#: 时长闸门 N（与 §25 的 ``max_group_duration`` 同源）。
MAX_GROUP_DURATION = 60.0


# ═══════════════════════════════════════════════════════════════════
# 八维评分函数（初值，全部来自 ADR-036 决策 3）
# ═══════════════════════════════════════════════════════════════════


def _lerp(x: float, x0: float, x1: float, y0: float, y1: float) -> float:
    """线性插值 —— ADR 只写「线性」，端点取值在本文件显式定死并记进报告。"""
    if x1 == x0:
        return y0
    return y0 + (x - x0) / (x1 - x0) * (y1 - y0)


def score_duration_fit(duration: float, cfg: ScoreConfig) -> float:
    """维度 1「时长适配」。

    ADR-036 决策 3：``30–60s=10；60–75s 每超 1s −0.2；75–90s 递减至 3；
    >90s=2；20–30s=7；<20s=4``。

    ⚠️ **插值口径（本文件自定，待 review）**：``60–75s`` 从 10 起每超 1s
    −0.2 ⇒ 75s 时 = 7；``75–90s`` 从 7 **线性**递减到 3；``>90s`` 恒 2。
    """
    if duration < cfg.duration_ideal_min - 10.0:
        return cfg.duration_short
    if duration <= cfg.duration_ideal_min:
        return cfg.duration_mid_min
    if duration <= cfg.duration_ideal_max:
        return 10.0
    if duration <= cfg.duration_long_min:
        return 10.0 - (duration - cfg.duration_ideal_max) * cfg.duration_long_decay
    if duration <= cfg.duration_long_max:
        return _lerp(
            duration,
            cfg.duration_long_min,
            cfg.duration_long_max,
            cfg.duration_long_score_max,
            cfg.duration_long_score_min,
        )
    return cfg.duration_overlong_score


def score_selling_density(union_count: int, duration: float, cfg: ScoreConfig) -> float:
    """维度 2「卖点密度」= 并集数 ÷ 时长 × 60（个/分）。

    ADR-036 决策 3 **第 1 轮校准**：满分线 ``≥3`` → **``≥12 个/分``**。

    ⚠️ **插值口径沿用 RES-030 §7.2**（只换满分线）：``1 个/分`` 处取 **2**
    （与 ``<1=2`` 连续），到 **12 个/分** 线性升到 10。
    """
    if duration <= 0:
        return 0.0
    rate = union_count / duration * 60.0
    if rate >= cfg.selling_density_full:
        return 10.0
    if rate < cfg.selling_density_low:
        return 2.0
    return _lerp(rate, cfg.selling_density_low, cfg.selling_density_full, 2.0, 10.0)


def score_topic_entry(first_selling_offset: float | None, cfg: ScoreConfig) -> float:
    """维度 3「进题速度」= 第一个卖点出现点（相对组起点秒）。

    ADR-036 决策 3：``<5s=10；5–15s 线性；>20s=3``。

    ⚠️ **插值口径**：``5s`` 处 10，**线性降到 ``20s`` 处的 3**
    （直接接住 ``>20s=3`` 的常值段，中间无断裂）⇒ 15s 处 = 5.33。
    """
    if first_selling_offset is None:
        return 0.0
    if first_selling_offset < cfg.entry_fast:
        return 10.0
    if first_selling_offset > cfg.entry_slow:
        return cfg.entry_slow_score
    return _lerp(first_selling_offset, cfg.entry_fast, cfg.entry_slow, 10.0, cfg.entry_slow_score)


def score_unit_switch(unit_count: int, duration: float, cfg: ScoreConfig) -> float:
    """维度 4「单元切换」= 单元数 ÷ 时长 × 60（个/分）。

    ADR-036 决策 3 **第 1 轮校准**：满分区间 ``2–4`` → **``3–5 个/分``**。

    ⚠️ **插值口径沿用 RES-030 §7.2**（只换满分区间）：``<1`` 恒 3；
    ``1–3`` 线性 3→10；**``3–5`` 恒 10**；``5–6`` 线性 10→4；``>6`` 恒 4。
    """
    if duration <= 0:
        return 0.0
    rate = unit_count / duration * 60.0
    if rate > cfg.unit_switch_high:
        return 4.0
    if rate >= cfg.unit_switch_full_max:
        return _lerp(
            rate,
            cfg.unit_switch_full_max,
            cfg.unit_switch_high,
            10.0,
            4.0,
        )
    if rate >= cfg.unit_switch_full_min:
        return 10.0
    if rate < 1.0:
        return 3.0
    return _lerp(rate, 1.0, cfg.unit_switch_full_min, 3.0, 10.0)


def score_silence_ratio(ratio: float, cfg: ScoreConfig) -> float:
    """维度 5「气口占比」= 剪掉静音 ÷ 原时长。

    ADR-036 决策 3 **第 1 轮校准**：满分线 ``<8%`` → **``<3%``**。

    ⚠️ **插值口径沿用 RES-030 §7.2**（只换满分线）：``3%`` 处 10，
    **线性降到 ``30%`` 处的 3**（直接接住 ``>30%=3``）⇒ 20% 处 = 6.18。
    """
    if ratio < cfg.silence_full:
        return 10.0
    if ratio > cfg.silence_low:
        return 3.0
    return _lerp(ratio, cfg.silence_full, cfg.silence_low, 10.0, 3.0)


def score_selling_richness(union_count: int, cfg: ScoreConfig) -> float:
    """维度 6「卖点丰富度」= 并集数。

    ADR-036 决策 3 **第 1 轮校准**：``≥6=10`` → **``≥10=10``**，
    **``3–10`` 线性，``3`` 处 = 5**。

    ⚠️ **插值口径**（本轮新定）：``3`` 处 5 分，线性升到 ``10`` 处 10 分
    ⇒ 每多 1 个卖点 = +0.714 分；``<3`` 时按 3 处 5 分向下兜到 0。
    """
    if union_count >= cfg.richness_full:
        return 10.0
    if union_count <= 0:
        return 0.0
    if union_count < cfg.richness_base:
        return _lerp(
            float(union_count),
            0.0,
            cfg.richness_base,
            0.0,
            cfg.richness_base_score,
        )
    return _lerp(
        float(union_count),
        cfg.richness_base,
        cfg.richness_full,
        cfg.richness_base_score,
        10.0,
    )


def score_strong_selling(ratio: float, cfg: ScoreConfig) -> float:
    """维度 7「强卖点占比」= 强词数 ÷ 卖点并集数。

    ADR-036 决策 3：``≥60%=10；40–60% 线性；<40%=3``。

    ⚠️ **插值口径**：``40%`` 处 **3**（与 ``<40%=3`` 连续）→ ``60%`` 处 10。
    """
    if ratio >= cfg.strong_full:
        return 10.0
    if ratio < cfg.strong_low:
        return 3.0
    return _lerp(ratio, cfg.strong_low, cfg.strong_full, 3.0, 10.0)


def score_topic_completeness(unit_count: int) -> float:
    """维度 8「话题完整度」= 单元数。

    ADR-036 决策 3：``2–4=10；1=5；5=8；6–7=6；>7=4``。
    """
    if 2 <= unit_count <= 4:
        return 10.0
    if unit_count == 1:
        return 5.0
    if unit_count == 5:
        return 8.0
    if 6 <= unit_count <= 7:
        return 6.0
    if unit_count > 7:
        return 4.0
    return 0.0


# ═══════════════════════════════════════════════════════════════════
# 调权层（ADR-036 决策 4）—— 独立于质量分
# ═══════════════════════════════════════════════════════════════════


def freshness_factor(days_since_publish: float | None, cfg: ScoreConfig) -> float:
    """同款发布间隔 → 调权系数。

    ADR-036 决策 4：``>30 天 ×1.0；15–30 天 ×0.95；7–15 天 ×0.9；<7 天 ×0.8``。

    :param days_since_publish: 距上次发布的间隔天数；``None`` = **无历史**
        ⇒ 返回 1.0（**不硬造发布时间**）。
    """
    if days_since_publish is None:
        return cfg.freshness_over_30_days
    if days_since_publish > 30.0:
        return cfg.freshness_over_30_days
    if days_since_publish >= 15.0:
        return cfg.freshness_15_to_30_days
    if days_since_publish >= 7.0:
        return cfg.freshness_7_to_15_days
    return cfg.freshness_under_7_days


# ═══════════════════════════════════════════════════════════════════
# 数据装配
# ═══════════════════════════════════════════════════════════════════


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_units(evidence_dir: Path) -> tuple[list[Any], dict[int, float]]:
    """从 evidence 目录读 **dense 话题单元**（权威源）+ 段起点偏移。"""
    plan = _read_json(evidence_dir / "plan.json")
    analysis = _read_json(evidence_dir / "analysis_llm.json")
    starts = {
        index + 1: float(seg["start"]) for index, seg in enumerate(plan["ledger"]["segments"])
    }
    units = parse_dense_units(analysis, segment_starts=starts)
    return units, starts


def _build_groups(
    units: Sequence[Any],
    starts: dict[int, float],
    *,
    gap_seconds: float,
    max_group_duration: float,
) -> tuple[list[Any], list[Any]]:
    """切组 + 孤组切分（**复用生产函数**，不另造轮子）。"""
    groups = group_dense_units_into_adjacent_groups(
        units,
        gap_seconds=gap_seconds,
        max_group_duration=max_group_duration,
        segment_starts=starts,
    )
    kept, orphans = split_orphan_groups(groups, min_selling_points=3)
    return list(kept), list(orphans)


def _first_selling_offset(
    group: Any,
    units: Sequence[Any],
    sentences: Sequence[Any],
    group_start: float,
) -> float | None:
    """组内**第一个卖点出现点**相对组起点的偏移（维度 3）。

    ⚠️ **口径（ADR-036「最可能错的地方」第 2 条预警过）**：
    「第一个卖点出现点」**不能**取「第一个带卖点词的 dense 单元起点」——
    第一个单元几乎必然带卖点词 ⇒ 偏移恒为 0 ⇒ **本维全 10 分、零区分度**。

    ⇒ 正确口径 = **句级文本命中**：在组区间内找**第一句转写文本里
    出现卖点词**（子串命中）的句子，取其起点相对组起点的偏移。

    :return: 偏移秒；组内找不到 ⇒ ``None``（该维记 0 分）
    """
    members = [u for u in units if u.index in set(group.dense_indices)]
    members.sort(key=lambda u: u.start)
    if not members:
        return None

    group_end = members[-1].end
    words = [w for u in members for w in u.selling_points if w.strip()]
    if not words:
        return None

    for sentence in sentences:
        if sentence.start < group_start - 1e-6:
            continue
        if sentence.start > group_end:
            break
        text = getattr(sentence, "text", "") or ""
        if any(word in text for word in words):
            return max(0.0, sentence.start - group_start)
    return None


def _load_upload_history(ledger_dir: Path) -> tuple[dict[str, list[str]], str]:
    """读账本 ``upload.jsonl``（sku + updated_at）→ ``{sku: [时间戳…]}``。

    :return: ``(按 sku 聚合的上传时间, 说明)``。账本不存在/为空时说明里
        写明「首场无发布历史，调权未生效」。
    """
    path = ledger_dir / "upload.jsonl"
    if not path.exists():
        return {}, "账本 ledger/upload.jsonl 不存在 ⇒ 首场无发布历史，调权未生效"
    history: dict[str, list[str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        sku = str(row.get("sku") or "").strip()
        updated = str(row.get("updated_at") or "").strip()
        if sku and updated:
            history.setdefault(sku, []).append(updated)
    if not history:
        return {}, "账本 ledger/upload.jsonl 为空 ⇒ 首场无发布历史，调权未生效"
    return history, f"账本读到 {len(history)} 个 sku 的上传历史"


def _days_since(earlier: str, later: str) -> float | None:
    """两个 ISO 8601 时间戳之间的天数；解析失败返回 ``None``。"""
    from datetime import datetime

    try:
        a = datetime.fromisoformat(earlier)
        b = datetime.fromisoformat(later)
    except ValueError:
        return None
    if a.tzinfo is None and b.tzinfo is not None:
        a = a.replace(tzinfo=b.tzinfo)
    if b.tzinfo is None and a.tzinfo is not None:
        b = b.replace(tzinfo=a.tzinfo)
    return max((b - a).total_seconds() / 86400.0, 0.0)


# ═══════════════════════════════════════════════════════════════════
# 相关性矩阵
# ═══════════════════════════════════════════════════════════════════


def correlation_matrix(
    rows: Sequence[dict[str, Any]],
    keys: Sequence[str],
    *,
    source: str = "raw",
) -> dict[str, dict[str, float]]:
    """两两 Pearson 相关（手写，避免依赖 numpy 版本差异）。

    :param rows: 每行含各维度的取值
    :param keys: 维度键顺序
    :param source: 取值来源 —— ``"raw"``（维度**原始值**）或
        ``"dim_scores"``（**维度分** 0–10）。Pearson 对线性变换不敏感，
        但**饱和型维度**（如时长适配撞顶）两者会差很多 ⇒ 两个口径都报。
    """

    def values(key: str) -> list[float]:
        out: list[float] = []
        for row in rows:
            block = row.get(source) or {}
            out.append(float(block.get(key, 0.0)))
        return out

    def pearson(a: Sequence[float], b: Sequence[float]) -> float:
        n = len(a)
        if n < 2:
            return 0.0
        mean_a = statistics.fmean(a)
        mean_b = statistics.fmean(b)
        cov = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b, strict=False))
        var_a = sum((x - mean_a) ** 2 for x in a)
        var_b = sum((y - mean_b) ** 2 for y in b)
        if var_a <= 0 or var_b <= 0:
            return 0.0
        return cov / (var_a**0.5 * var_b**0.5)

    matrix: dict[str, dict[str, float]] = {}
    for key_a in keys:
        matrix[key_a] = {}
        for key_b in keys:
            matrix[key_a][key_b] = round(pearson(values(key_a), values(key_b)), 3)
    return matrix


# ═══════════════════════════════════════════════════════════════════
# 主流程
# ═══════════════════════════════════════════════════════════════════


def _load_score_config(path: Path) -> tuple[ScoreConfig, dict[str, float]]:
    """从 ``config.toml [steps.score]`` 读打分参数。

    :return: ``(配置对象, 权重映射)``
    :raises SystemExit: 权重合计 ≠ 1.0（**报错停** —— 权重漂了分数没意义）
    """
    cfg = load_step_config(path, "score", ScoreConfig)
    weights = {
        "duration_fit": cfg.weight_duration_fit,
        "selling_density": cfg.weight_selling_density,
        "topic_entry": cfg.weight_topic_entry,
        "unit_switch": cfg.weight_unit_switch,
        "silence_ratio": cfg.weight_silence_ratio,
        "selling_richness": cfg.weight_selling_richness,
        "strong_selling": cfg.weight_strong_selling,
        "topic_completeness": cfg.weight_topic_completeness,
    }
    total = sum(weights.values())
    if abs(total - 1.0) > 1e-6:
        raise SystemExit(
            f"config.toml [steps.score] 的八维权重合计 = {total:.6f}（应为 1.0）"
            " —— 报错停，不打分（权重漂了分数没意义）"
        )
    return cfg, weights


def _pick_baseline(out_dir: Path, explicit: str | None) -> Path | None:
    """选一个**基线快照**做对比（**不自带词、只读 json**）。

    ⚠️ **为什么可配置**（prompt §30）：基线是「上一轮跑出来的产物」，
    轮次会漂（res030 → res031 → res032 → …）⇒ 写死文件名会让报告
    永远对比一个陈旧快照。⇒ **默认取 `out_dir` 下最新的 `quality_score.res*-baseline.json`**，
    `--baseline` 可显式指定。

    :param out_dir: 产出目录
    :param explicit: 显式指定的基线路径；``None`` = 自动挑最新
    :return: 基线文件路径；找不到返回 ``None``
    """
    if explicit:
        return Path(explicit)
    candidates = sorted(out_dir.glob("quality_score.res*-baseline.json"))
    if not candidates:
        return None

    # 文件名形如 quality_score.res032-baseline.json ⇒ 按 resNNN 排序取最大
    def res_key(path: Path) -> int:
        match = re.search(r"res(\d+)", path.name)
        return int(match.group(1)) if match else -1

    return max(candidates, key=res_key)


def _baseline_label(path: Path | None) -> str:
    """基线文件名 → 人类可读的标签（报告里用）。"""
    if path is None:
        return "（无基线）"
    match = re.search(r"res(\d+)", path.name)
    return f"RES-{match.group(1)}" if match else path.name


def run(args: argparse.Namespace) -> int:
    checklist_path = Path(args.checklist)
    evidence_dir = Path(args.evidence)
    out_dir = Path(args.out)

    # ⚠️ **参数从 config 读**（ADR-037 决策 4）—— 代码里不存权重/满分线
    cfg, weights = _load_score_config(Path(args.config))

    checklist = _read_json(checklist_path)
    params = checklist.get("params", {})
    gap_seconds = float(params.get("gap_seconds", 50.0))
    max_group_duration = float(params.get("max_group_duration", MAX_GROUP_DURATION))

    units, starts = _load_units(evidence_dir)
    sentences = parse_transcript_sentences(_read_json(evidence_dir / "transcript.json"))
    kept_groups, _orphan_groups = _build_groups(
        units,
        starts,
        gap_seconds=gap_seconds,
        max_group_duration=max_group_duration,
    )
    group_by_style = {g.style_index: g for g in kept_groups}

    upload_history, ledger_note = _load_upload_history(Path(args.ledger_dir))
    strong_words = load_strong_selling_points()
    carrier_words = load_carrier_words()
    weak_words = load_weak_selling_points()

    rows: list[dict[str, Any]] = []
    for entry in checklist.get("checklist", []):
        style_index = int(entry["group"])
        group = group_by_style.get(style_index)
        if group is None:
            continue

        duration = float(entry.get("final_duration") or 0.0)
        if duration <= 0:
            continue

        raw_points = list(entry.get("selling_points") or [])
        # ⚠️ **打分前先纠偏**（ADR-037 决策 3）：处理顺序 = **先纠偏、后匹配**。
        # 强词表只收正词（「三蒸九煮十八晒」），错词变体归纠偏列
        # （「三针九煮十八晒」）⇒ 不纠偏就命中不到 = 合并白做。
        selling_points = [correct_text(word) for word in raw_points]
        corrected = [
            (raw, fixed)
            for raw, fixed in zip(raw_points, selling_points, strict=True)
            if raw != fixed
        ]
        union_count = len(selling_points)
        unit_count = int(entry.get("unit_count") or 0)
        group_range = entry.get("group_range") or [0.0, 0.0]
        group_start = float(group_range[0])

        # ── 气口占比：优先读随候选落盘的 meta.json，其次用 checklist 字段 ──
        saved_seconds = float(entry.get("saved_seconds") or 0.0)
        input_duration = float(entry.get("input_duration") or 0.0)
        # ⚠️ **meta.json 在选片根目录**（``data/recut/<session>/group<NN>_meta.json``
        # —— recut_candidates 的产出），**不在 scoring/ 子目录** ⇒ 两处都找。
        # ⚠️ 找不到**不阻断** —— checklist 里已带 ``input_duration`` /
        # ``saved_seconds``（recut_candidates §25.4 落的），够算气口占比。
        meta: dict[str, Any] = {}
        for meta_dir in (out_dir, out_dir.parent):
            meta_path = meta_dir / f"group{style_index:02d}_meta.json"
            if meta_path.exists():
                meta = _read_json(meta_path)
                break
        if meta:
            saved_seconds = float(meta.get("saved_s", saved_seconds))
            input_duration = float(meta.get("input_s", input_duration))
        silence_ratio = (saved_seconds / input_duration) if input_duration > 0 else 0.0

        # ── 强 / 载体 / 弱词命中（子串命中，ADR-036 决策 5）────────────
        # ⚠️ **对纠偏后的词匹配**
        match = match_selling_points(
            selling_points,
            strong=strong_words,
            carrier=carrier_words,
            weak=weak_words,
        )
        strong_ratio = float(match["strong_ratio"])

        # ── 进题速度 ─────────────────────────────────────────────────
        entry_offset = _first_selling_offset(group, units, sentences, group_start)

        # ── 八维原始值 ───────────────────────────────────────────────
        density_rate = union_count / duration * 60.0
        switch_rate = unit_count / duration * 60.0
        raw: dict[str, float] = {
            "duration_fit": duration,
            "selling_density": density_rate,
            "topic_entry": entry_offset if entry_offset is not None else -1.0,
            "unit_switch": switch_rate,
            "silence_ratio": silence_ratio,
            "selling_richness": float(union_count),
            "strong_selling": strong_ratio,
            "topic_completeness": float(unit_count),
        }

        # ── 八维分（0–10）────────────────────────────────────────────
        dim_scores = {
            "duration_fit": score_duration_fit(duration, cfg),
            "selling_density": score_selling_density(union_count, duration, cfg),
            "topic_entry": score_topic_entry(entry_offset, cfg),
            "unit_switch": score_unit_switch(unit_count, duration, cfg),
            "silence_ratio": score_silence_ratio(silence_ratio, cfg),
            "selling_richness": score_selling_richness(union_count, cfg),
            "strong_selling": score_strong_selling(strong_ratio, cfg),
            "topic_completeness": score_topic_completeness(unit_count),
        }

        quality = sum(dim_scores[k] * weights[k] for k in weights) * 10.0

        # ── 调权层（独立）────────────────────────────────────────────
        # ⚠️ 候选组的 sku 从 plan.json 的 ``style_code`` 取；本场为空
        #    ⇒ 无从匹配发布历史 ⇒ 系数 1.0。
        sku = _sku_for_group(evidence_dir, group_start)
        days = None
        if sku and sku in upload_history:
            latest = max(upload_history[sku])
            days = _days_since(latest, args.now)
        factor = freshness_factor(days, cfg)

        over_n = duration > max_group_duration
        notes: list[str] = []
        if over_n:
            notes.append("该条超时、修完吸附 bug 后会重切，分数不参与最终选片")
        if entry.get("verdict") == "⚠️ 需人看":
            notes.append("质检标 ⚠️ 需人看（不自动淘汰）")

        rows.append(
            {
                "group_id": style_index,
                "group_range": group_range,
                "sku": sku,
                "verdict": entry.get("verdict"),
                "duration": duration,
                "unit_count": unit_count,
                "union_count": union_count,
                "raw": {k: round(v, 4) for k, v in raw.items()},
                "dim_scores": {k: round(v, 3) for k, v in dim_scores.items()},
                "quality_score": round(quality, 2),
                "freshness_factor": factor,
                "days_since_publish": days,
                "final_score": round(quality * factor, 2),
                "corrected_points": [{"raw": raw, "fixed": fixed} for raw, fixed in corrected],
                "strong_hits": match["strong_hits"],
                "carrier_hits": match["carrier_hits"],
                "weak_hits": match["weak_hits"],
                "unmatched_words": match["unmatched"],
                "over_n": over_n,
                "notes": notes,
            }
        )

    rows.sort(key=lambda r: r["final_score"], reverse=True)

    out_dir.mkdir(parents=True, exist_ok=True)
    score_path = out_dir / "quality_score.json"
    score_path.write_text(
        json.dumps(
            {
                "generated_at": args.now,
                "probe": True,
                "note": "探针版八维打分；阈值/权重/词库全是初值（ADR-036 / prompt §27.3 第 5 条）",
                "params": {
                    "gap_seconds": gap_seconds,
                    "max_group_duration": max_group_duration,
                    "weights": weights,
                    "strong_word_count": len(strong_words),
                    "carrier_word_count": len(carrier_words),
                    "weak_word_count": len(weak_words),
                },
                "ledger_note": ledger_note,
                "scores": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    baseline_path = _pick_baseline(out_dir, args.baseline)
    baseline = None
    if baseline_path is not None and baseline_path.exists():
        baseline = _read_json(baseline_path)

    _write_report(
        out_dir / "scoring_report.md",
        rows,
        ledger_note,
        max_group_duration,
        strong_words,
        carrier_words,
        weak_words,
        weights,
        baseline,
        _baseline_label(baseline_path),
    )
    _print_summary(rows, ledger_note, max_group_duration, weights)
    print(f"\n质量分落盘 → {score_path}")
    print(f"分布报告 → {out_dir / 'scoring_report.md'}")
    return 0


def _sku_for_group(evidence_dir: Path, group_start: float) -> str:
    """组起点 → 所属粗切段的 ``style_code``（即 sku）。

    plan.json 的 ``ledger.segments[]`` 带 ``style_code`` —— 本场为空字符串
    ⇒ 取不到 sku ⇒ 调权无从匹配（**不硬造**）。
    """
    plan = _read_json(evidence_dir / "plan.json")
    for seg in plan.get("ledger", {}).get("segments", []):
        start = float(seg.get("start", 0.0))
        end = float(seg.get("end", 0.0))
        if start <= group_start < end:
            return str(seg.get("style_code") or "").strip()
    return ""


def _write_report(
    path: Path,
    rows: Sequence[dict[str, Any]],
    ledger_note: str,
    max_group_duration: float,
    strong_words: Sequence[str],
    carrier_words: Sequence[str],
    weak_words: Sequence[str],
    weights: dict[str, float],
    baseline: dict[str, Any] | None = None,
    baseline_label: str = "（无基线）",
) -> None:
    """分数分布报告（markdown）。"""
    dim_keys = list(weights)
    matrix = correlation_matrix(rows, dim_keys)

    quality = [r["quality_score"] for r in rows]
    final = [r["final_score"] for r in rows]

    lines: list[str] = []
    lines.append("# 选片八维打分 dry-run 分布报告")
    lines.append("")
    lines.append("> **探针版**（prompt §27.2）。阈值/权重/词库**全是初值**，不自己改。")
    lines.append(f"> 候选 {len(rows)} 条。调权：{ledger_note}。")
    lines.append("")

    lines.append("## 1. 总分分布")
    lines.append("")
    lines.append("| 指标 | 质量分 | 最终选片分 |")
    lines.append("|---|---|---|")
    lines.append(f"| min | {min(quality):.2f} | {min(final):.2f} |")
    lines.append(f"| 中位 | {statistics.median(quality):.2f} | {statistics.median(final):.2f} |")
    lines.append(f"| max | {max(quality):.2f} | {max(final):.2f} |")
    lines.append(f"| 均值 | {statistics.fmean(quality):.2f} | {statistics.fmean(final):.2f} |")
    lines.append(
        f"| **标准差** | **{statistics.stdev(quality):.2f}** | {statistics.stdev(final):.2f} |"
    )
    lines.append(
        f"| **极差（max−min）** | **{max(quality) - min(quality):.2f}** | {max(final) - min(final):.2f} |"
    )
    lines.append("")

    # ── vs 基线对比 ──
    if baseline:
        base_rows = baseline.get("scores") or []
        if base_rows:
            base_quality = [r["quality_score"] for r in base_rows]
            lines.append(f"### 1b. vs {baseline_label} 基线")
            lines.append("")
            lines.append(f"| 指标 | {baseline_label} | 本轮 | 变化 |")
            lines.append("|---|---|---|---|")
            lines.append(
                f"| min | {min(base_quality):.2f} | {min(quality):.2f} | "
                f"{min(quality) - min(base_quality):+.2f} |"
            )
            lines.append(
                f"| 中位 | {statistics.median(base_quality):.2f} | "
                f"{statistics.median(quality):.2f} | "
                f"{statistics.median(quality) - statistics.median(base_quality):+.2f} |"
            )
            lines.append(
                f"| max | {max(base_quality):.2f} | {max(quality):.2f} | "
                f"{max(quality) - max(base_quality):+.2f} |"
            )
            lines.append(
                f"| **标准差** | **{statistics.stdev(base_quality):.2f}** | "
                f"**{statistics.stdev(quality):.2f}** | "
                f"**{statistics.stdev(quality) - statistics.stdev(base_quality):+.2f}** |"
            )
            lines.append(
                f"| **极差（max−min）** | **{max(base_quality) - min(base_quality):.2f}** | "
                f"**{max(quality) - min(quality):.2f}** | "
                f"**{(max(quality) - min(quality)) - (max(base_quality) - min(base_quality)):+.2f}** |"
            )
            lines.append("")

    lines.append("## 2. Top 10")
    lines.append("")
    lines.append("| # | 组 | 质量分 | 最终分 | 时长 | 单元 | 并集 | 强词占比 | 档 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for index, row in enumerate(rows[:10], 1):
        lines.append(
            f"| {index} | {row['group_id']} | {row['quality_score']:.2f} | "
            f"{row['final_score']:.2f} | {row['duration']:.1f}s | {row['unit_count']} | "
            f"{row['union_count']} | {row['raw']['strong_selling'] * 100:.0f}% | "
            f"{'⚠️超时' if row['over_n'] else '✅'} |"
        )
    lines.append("")

    lines.append("## 3. Bottom 10")
    lines.append("")
    lines.append("| # | 组 | 质量分 | 最终分 | 时长 | 单元 | 并集 | 强词占比 | 档 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for index, row in enumerate(rows[-10:], 1):
        lines.append(
            f"| {index} | {row['group_id']} | {row['quality_score']:.2f} | "
            f"{row['final_score']:.2f} | {row['duration']:.1f}s | {row['unit_count']} | "
            f"{row['union_count']} | {row['raw']['strong_selling'] * 100:.0f}% | "
            f"{'⚠️超时' if row['over_n'] else '✅'} |"
        )
    lines.append("")

    lines.append("## 4. 八维两两相关性矩阵（Pearson，基于**维度原始值**）")
    lines.append("")
    header = "| 维度 | " + " | ".join(DIM_LABELS[k] for k in dim_keys) + " |"
    lines.append(header)
    lines.append("|" + "---|" * (len(dim_keys) + 1))
    for key_a in dim_keys:
        cells = " | ".join(f"{matrix[key_a][key_b]:.3f}" for key_b in dim_keys)
        lines.append(f"| {DIM_LABELS[key_a]} | {cells} |")
    lines.append("")
    density_corr = matrix["selling_density"]["selling_richness"]
    lines.append(
        f"**「卖点密度」vs「卖点丰富度」相关系数 = {density_corr:.3f}**"
        f"（ADR-036「最可能错的地方」第 1 条：>0.9 ⇒ 维度冗余，需交 02 判断是否合并）"
    )
    lines.append("")

    lines.append("### 4b. 同矩阵（基于**维度分** 0–10）—— 饱和维度会与原始值口径不同")
    lines.append("")
    matrix_scores = correlation_matrix(rows, dim_keys, source="dim_scores")
    lines.append(header)
    lines.append("|" + "---|" * (len(dim_keys) + 1))
    for key_a in dim_keys:
        cells = " | ".join(f"{matrix_scores[key_a][key_b]:.3f}" for key_b in dim_keys)
        lines.append(f"| {DIM_LABELS[key_a]} | {cells} |")
    lines.append("")
    lines.append(
        f"维度分口径下「卖点密度」vs「卖点丰富度」= "
        f"{matrix_scores['selling_density']['selling_richness']:.3f}"
    )
    lines.append("")

    lines.append("## 5. 各维分数分布（维度分 0–10）+ **撞顶 / 撞底计数**")
    lines.append("")
    lines.append(
        "「撞顶」= 维度分 ≥ 9.99；「撞底」= 维度分 ≤ 3.01。"
        "**撞顶多 ⇒ 该维在本场无区分度**（RES-030 §2.3 的核心发现）。"
    )
    lines.append("")
    base_by_group = {}
    if baseline:
        base_by_group = {r["group_id"]: r for r in (baseline.get("scores") or [])}
    lines.append("| 维度 | min | 中位 | max | 极差 | 撞顶 | 撞底 | 基线撞顶 | 变化 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for key in dim_keys:
        values = [r["dim_scores"][key] for r in rows]
        top = sum(1 for v in values if v >= 9.99)
        bottom = sum(1 for v in values if v <= 3.01)
        base_top = None
        if base_by_group:
            base_values = [
                r["dim_scores"].get(key, 0.0)
                for r in base_by_group.values()
                if key in r.get("dim_scores", {})
            ]
            if base_values:
                base_top = sum(1 for v in base_values if v >= 9.99)
        delta = f"{top - base_top:+d}" if base_top is not None else "—"
        lines.append(
            f"| {DIM_LABELS[key]} | {min(values):.2f} | {statistics.median(values):.2f} | "
            f"{max(values):.2f} | {max(values) - min(values):.2f} | {top}/{len(rows)} | "
            f"{bottom}/{len(rows)} | "
            f"{f'{base_top}/{len(base_by_group)}' if base_top is not None else '—'} | {delta} |"
        )
    lines.append("")

    lines.append("## 6. 词库四类命中分布（强 / 载体 / 弱 / 未命中）")
    lines.append("")
    total_words = sum(r["union_count"] for r in rows)
    total_strong = sum(len(r["strong_hits"]) for r in rows)
    total_carrier = sum(len(r["carrier_hits"]) for r in rows)
    total_weak = sum(len(r["weak_hits"]) for r in rows)
    total_unmatched = sum(len(r["unmatched_words"]) for r in rows)
    lines.append(
        f"- 词表：强词 {len(strong_words)} 词（7 子类）/ "
        f"载体词 {len(carrier_words)} 词 / 弱词 {len(weak_words)} 词"
    )
    lines.append(f"- 全部候选卖点词 **{total_words}** 个次（并集去重后按组累加）")
    lines.append("")
    lines.append("| 类别 | 命中数 | 占比 |")
    lines.append("|---|---|---|")
    for label, count in (
        ("强词（进分）", total_strong),
        ("载体词（中性，不进分）", total_carrier),
        ("弱词（弱信号）", total_weak),
        ("未命中（含空修饰）", total_unmatched),
    ):
        pct = f"{count / total_words * 100:.1f}%" if total_words else "n/a"
        lines.append(f"| {label} | {count} | {pct} |")
    lines.append("")
    lines.append(
        f"- **强词整体命中率 {total_strong / total_words * 100:.1f}%**"
        if total_words
        else "- 强词整体命中率 n/a"
    )
    if baseline:
        base_rows = baseline.get("scores") or []
        if base_rows:
            bw = sum(r["union_count"] for r in base_rows)
            bs = sum(len(r.get("strong_hits", [])) for r in base_rows)
            bwk = sum(len(r.get("weak_hits", [])) for r in base_rows)
            bu = sum(len(r.get("unmatched_words", [])) for r in base_rows)
            bc = sum(len(r.get("carrier_hits", [])) for r in base_rows)
            lines.append("")
            lines.append(f"**vs {baseline_label}**（词库四类命中对比）：")
            lines.append("")
            lines.append(f"| 类别 | {baseline_label} | 本轮 | 变化 |")
            lines.append("|---|---|---|---|")
            lines.append(
                f"| 强词 | {bs}（{bs / bw * 100:.1f}%） | "
                f"{total_strong}（{total_strong / total_words * 100:.1f}%） | "
                f"{total_strong - bs:+d} |"
            )
            # ⚠️ **基线可能没有载体词类**（RES-030 之前载体词混在强词里）
            lines.append(
                f"| 载体词 | "
                f"{f'{bc}（{bc / bw * 100:.1f}%）' if bc else '—（混在强词里）'} | "
                f"{total_carrier}"
                f"（{total_carrier / total_words * 100:.1f}%） | "
                f"{f'{total_carrier - bc:+d}' if bc else '拆出'} |"
            )
            lines.append(f"| 弱词 | {bwk} | {total_weak} | {total_weak - bwk:+d} |")
            lines.append(f"| 未命中 | {bu} | {total_unmatched} | {total_unmatched - bu:+d} |")
    lines.append("")
    lines.append("### 未命中的词（四类都没命中）—— 词库覆盖缺口观察")
    lines.append("")
    unmatched_all: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for word in row["unmatched_words"]:
            if word not in seen:
                seen.add(word)
                unmatched_all.append(word)
    lines.append(f"共 {len(unmatched_all)} 个唯一词，例：")
    lines.append("")
    lines.append("、".join(unmatched_all[:120]))
    lines.append("")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _print_summary(
    rows: Sequence[dict[str, Any]],
    ledger_note: str,
    max_group_duration: float,
    weights: dict[str, float],
) -> None:
    quality = [r["quality_score"] for r in rows]
    final = [r["final_score"] for r in rows]
    over = [r["group_id"] for r in rows if r["over_n"]]

    print("═══ 选片八维打分 dry-run（探针）═══")
    print(f"候选 {len(rows)} 条（超时 {len(over)} 条：{over}）")
    print(f"调权：{ledger_note}")
    print("")
    print(
        f"   质量分  min={min(quality):.2f}  中位={statistics.median(quality):.2f}"
        f"  max={max(quality):.2f}  均值={statistics.fmean(quality):.2f}"
    )
    print(
        f"   最终分  min={min(final):.2f}  中位={statistics.median(final):.2f}"
        f"  max={max(final):.2f}  均值={statistics.fmean(final):.2f}"
    )
    print("")
    print("   Top10 组号：", [r["group_id"] for r in rows[:10]])
    print("   Bottom10 组号：", [r["group_id"] for r in rows[-10:]])
    print("")
    matrix = correlation_matrix(rows, list(weights))
    print(
        "   「卖点密度」vs「卖点丰富度」相关系数 = "
        f"{matrix['selling_density']['selling_richness']:.3f}（原始值口径）"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="选片八维打分 dry-run 探针")
    parser.add_argument(
        "--root",
        default="data",
        type=Path,
        help="落盘根目录（默认 data）—— 编排层传进来，与其它步骤同口径",
    )
    parser.add_argument(
        "--session",
        default=None,
        help=(
            "场次 ID（如 ``7716544547778398996``）—— **session 化的主入口**："
            "质检清单读 ``data/recut/<session>/quality_checklist.json``、"
            "dense 权威源读 ``data/sessions/<session>/segments/``、"
            "产出落 ``data/recut/<session>/scoring/``。"
            "⚠️ **不给则走探针期的硬编码默认路径**"
        ),
    )
    parser.add_argument(
        "--checklist",
        default=None,
        help="质检清单路径",
    )
    parser.add_argument(
        "--evidence",
        default=None,
        help="dense 权威源目录",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="产出目录",
    )
    parser.add_argument(
        "--ledger-dir",
        default="data/ledger",
        help="账本目录（upload.jsonl 在这里）",
    )
    parser.add_argument(
        "--config",
        default="config.toml",
        help="config.toml 路径（打分参数在 [steps.score] 段）",
    )
    parser.add_argument(
        "--now",
        default="2026-12-13T12:21:00+08:00",
        help="计算发布间隔用的「现在」时间（ISO 8601）",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        help=(
            "基线快照路径（json）。默认取 --out 下最新的 "
            "quality_score.res*-baseline.json（轮次会漂，写死会对比陈旧快照）"
        ),
    )
    args = parser.parse_args()

    # ── session 化（ADR-044 决策 1）─────────────────────────────────
    # ⚠️ **evidence 目录 = 该场次的 segments 目录**（同结构：
    # analysis_llm.json + plan.json + transcript.json）
    if args.session:
        recut_dir = args.root / "recut" / args.session
        args.checklist = args.checklist or recut_dir / "quality_checklist.json"
        args.evidence = args.evidence or (args.root / "sessions" / args.session / "segments")
        args.out = args.out or (recut_dir / "scoring")
    else:
        # ⚠️ **探针期兜底** —— 无 --session 时保留硬编码默认（探针复现用）
        args.checklist = args.checklist or "data/recut/s25/quality_checklist.json"
        args.evidence = args.evidence or "docs/research/evidence/028-s25-full-recut"
        args.out = args.out or "data/recut/s25/scoring"
        print(
            "⚠️ 未给 --session —— 走探针期硬编码默认路径（探针复现用）",
            file=sys.stderr,
        )

    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
