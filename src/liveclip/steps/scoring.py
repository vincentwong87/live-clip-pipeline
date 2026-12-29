"""步骤：选片八维质量分 + 新鲜度调权（ADR-036 决策 3/4，**正式 step**）。

> prompt-03-v2-wrapup 任务二：把 ``scripts/probe_scoring.py`` 的探针逻辑
> **原样搬迁**进 ``src/liveclip/steps/scoring.py``（session 化已在 ADR-044 完成）。
> **红线：打分函数初值（阈值/权重/词库）一个字未改** —— 只做「探针 → 正式 step」
> 的搬迁；权重/满分线仍从 ``config.toml [steps.scoring]`` 读，词库仍在 STD-005。

**输入**（场次内聚路径，由 :class:`Workspace` 推导）::

    data/work/<unit_id>/recut/quality_checklist.json   ← recut_candidates 产出
    data/work/<unit_id>/segments/              ← plan.json / analysis_llm.json / transcript.json
    data/ledger/upload.jsonl                       ← 同款发布历史（调权层，可缺）

**输出**::

    data/work/<unit_id>/recut/scoring/quality_score.json   ← match 的选组输入
    data/work/<unit_id>/recut/scoring/scoring_report.md    ← 分布报告
    data/work/<unit_id>/recut/scoring/unmatched_words.json ← 未命中词清单（迭代闭环输入）

**三层结构**（ADR-036 决策 2）：

1. **前置硬过滤** —— 黑帧/静音（❌ 故障）/ 孤组（❌ 孤组）由质检清单标注，
   不进分；match 取 Top N 前会剔除这两类；
2. **八维质量分**（0–100）—— 本文件的主体；
3. **选片调权** —— 同款发布间隔系数，**独立层**，不混进质量分。

⚠️ **超时组（``over_n=true``）正常参与打分**（prompt-03-v2-wrapup 任务一）——
超时只是展示字段，不再带任何降分意图。

**0 豆 0 LLM**：纯计算 + 已落盘数据。
"""

from __future__ import annotations

import json
import re
import statistics
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from liveclip.copy import (
    group_dense_units_into_adjacent_groups,
    parse_dense_units,
    parse_transcript_sentences,
    split_orphan_groups,
)
from liveclip.core.config import ScoreConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace
from liveclip.dense_anchor import (
    DenseSentence,
    dense_estimated_seconds,
    load_dense_sentences,
)
from liveclip.dense_merge import dense_source_path
from liveclip.glossary import (
    correct_text,
    load_carrier_words,
    load_strong_selling_points,
    load_weak_selling_points,
    match_selling_points,
)

__all__ = ["run"]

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


def score_duration_fit_dense(duration: float, cfg: ScoreConfig) -> float:
    """维度 1「时长适配」—— **dense 风格**（plan §6.6 A 方案，2026-12-19 定案）。

    输入 = **dense 精剪预估时长**（卖点锚定子句总时长，容器轴秒；见
    :func:`liveclip.dense_anchor.dense_estimated_seconds`），不再是组时长。
    分段（值全部来自 config.toml ``[steps.scoring].dense_duration_*``）：

    - ``< floor``（默认 15s）→ ``under_floor_score``（0，挑句层会跳过）
    - ``floor ≤ t < ideal_min``（15–18s）→ ``short_score``（4，能出片但缩水后贴线）
    - ``ideal_min ≤ t ≤ ideal_max``（18–30s）→ 10
    - ``> ideal_max`` → 从 10 起每超 1s 减 ``long_decay``（0.2），下限 ``long_floor``（3）
    """
    if duration < cfg.dense_duration_floor:
        return cfg.dense_duration_under_floor_score
    if duration < cfg.dense_duration_ideal_min:
        return cfg.dense_duration_short_score
    if duration <= cfg.dense_duration_ideal_max:
        return 10.0
    return max(
        cfg.dense_duration_long_floor,
        10.0 - (duration - cfg.dense_duration_ideal_max) * cfg.dense_duration_long_decay,
    )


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


def _load_units(evidence_dir: Path) -> tuple[Sequence[Any], dict[int, float]]:
    """从 evidence 目录读 **dense 话题单元**（权威源）+ 段起点偏移。"""
    plan = _read_json(evidence_dir / "plan.json")
    # dense 权威源：有 dense_final.json（快手）读它，否则 analysis_llm.json（TikTok）
    analysis = _read_json(dense_source_path(evidence_dir))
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
    min_selling_points: int,
) -> tuple[list[Any], list[Any]]:
    """切组 + 孤组切分（**复用生产函数**，不另造轮子）。"""
    groups = group_dense_units_into_adjacent_groups(
        units,
        gap_seconds=gap_seconds,
        max_group_duration=max_group_duration,
        segment_starts=starts,
    )
    kept, orphans = split_orphan_groups(groups, min_selling_points=min_selling_points)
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
            return max(0.0, float(sentence.start) - group_start)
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
        return float(cov / (var_a**0.5 * var_b**0.5))

    matrix: dict[str, dict[str, float]] = {}
    for key_a in keys:
        matrix[key_a] = {}
        for key_b in keys:
            matrix[key_a][key_b] = round(pearson(values(key_a), values(key_b)), 3)
    return matrix


# ═══════════════════════════════════════════════════════════════════
# 主流程
# ═══════════════════════════════════════════════════════════════════


def _weights_from_cfg(cfg: ScoreConfig) -> dict[str, float]:
    """从 :class:`ScoreConfig` 取八维权重（config 由 run_step 已读好）。

    :raises HardFailure: 权重合计 ≠ 1.0（**报错停** —— 权重漂了分数没意义）
    """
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
        raise HardFailure(
            f"config.toml [steps.scoring] 的八维权重合计 = {total:.6f}（应为 1.0）"
            " —— 报错停，不打分（权重漂了分数没意义）"
        )
    return weights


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


def run(ws: Workspace, cfg: ScoreConfig, report: ReportWriter) -> StepOutcome:
    """跑一遍选片打分（正式 step 契约：Workspace / ScoreConfig / ReportWriter）。"""
    del report  # 本步骤不产 warning（纯计算，结果全在报告 md 里）
    style = cfg.style
    if style not in ("original", "dense"):
        raise HardFailure(f"未知打分风格 {style!r}（仅支持 original/dense）")
    checklist_path = ws.recut / "quality_checklist.json"
    evidence_dir = ws.segments
    out_dir = ws.recut / "scoring"
    if not checklist_path.exists():
        raise HardFailure(f"缺少质检清单 {checklist_path} —— 请先跑 recut_candidates 步骤")
    if not evidence_dir.exists():
        raise HardFailure(f"缺少场次分段目录 {evidence_dir}")

    # ⚠️ **参数从 config 读**（ADR-037 决策 4）—— 代码里不存权重/满分线
    weights = _weights_from_cfg(cfg)
    gap_seconds = cfg.group_gap_seconds
    max_group_duration = cfg.max_group_duration
    min_selling_points = cfg.min_selling_points
    now = datetime.now().astimezone().isoformat(timespec="seconds")

    checklist = _read_json(checklist_path)

    units, starts = _load_units(evidence_dir)
    transcript_payload = _read_json(evidence_dir / "transcript.json")
    sentences = parse_transcript_sentences(transcript_payload)
    kept_groups, _orphan_groups = _build_groups(
        units,
        starts,
        gap_seconds=gap_seconds,
        max_group_duration=max_group_duration,
        min_selling_points=min_selling_points,
    )
    group_by_style = {g.style_index: g for g in kept_groups}

    # ── dense 风格：精剪预估时长需要的锚定句（含字级时间戳、容器轴）──────
    # 时间轴口径同 trim15concat（B-3）：load_timeline 缺失 ⇒ 恒等降级（混轴，
    # 与 trim15concat 的降级行为一致），只打印提示、不阻断。
    dense_sentences: tuple[DenseSentence, ...] = ()
    timeline: Any = None
    if style == "dense":
        from liveclip.timeline import load_timeline

        timeline = load_timeline(ws.raw / f"{ws.session_id}.mp4")
        if timeline is None:
            print(
                "[scoring] ⚠️ 缺少时间轴映射表（<raw>.timeline.json）—— "
                "dense 精剪预估按混轴口径计算（与 trim15concat 降级一致）"
            )
        dense_sentences = load_dense_sentences(transcript_payload, timeline)

    upload_history, ledger_note = _load_upload_history(ws.ledger)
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
        # ⚠️ **meta.json 在选片根目录**（``data/work/<unit_id>/recut/group<NN>_meta.json``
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
        strong_ratio = float(str(match["strong_ratio"]))

        # ── 进题速度 ─────────────────────────────────────────────────
        entry_offset = _first_selling_offset(group, units, sentences, group_start)

        # ── dense 精剪预估时长（plan §6.6 A 方案）—— 只喂 duration_fit 一维 ──
        # 其余 7 维仍用组时长 duration（口径不动）；预估 = 卖点锚定子句总时长，
        # 与 trim15concat 实剪共用 dense_anchor（未过 15s 地板）。
        dense_estimate_s: float | None = None
        if style == "dense":
            dense_estimate_s = dense_estimated_seconds(
                group=group,
                sentences=dense_sentences,
                group_start=group.start,
                group_end=group.end,
                timeline=timeline,
            )
        duration_fit_input = dense_estimate_s if dense_estimate_s is not None else duration

        # ── 八维原始值 ───────────────────────────────────────────────
        density_rate = union_count / duration * 60.0
        switch_rate = unit_count / duration * 60.0
        raw: dict[str, float] = {
            "duration_fit": duration_fit_input,
            "selling_density": density_rate,
            "topic_entry": entry_offset if entry_offset is not None else -1.0,
            "unit_switch": switch_rate,
            "silence_ratio": silence_ratio,
            "selling_richness": float(union_count),
            "strong_selling": strong_ratio,
            "topic_completeness": float(unit_count),
        }

        # ── 八维分（0–10）────────────────────────────────────────────
        # duration_fit：original 走原函数（一字未改）；dense 走精剪预估分段
        duration_fit_score = (
            score_duration_fit_dense(duration_fit_input, cfg)
            if style == "dense"
            else score_duration_fit(duration, cfg)
        )
        dim_scores = {
            "duration_fit": duration_fit_score,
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
            days = _days_since(latest, now)
        factor = freshness_factor(days, cfg)

        over_n = duration > max_group_duration
        notes: list[str] = []
        if over_n:
            # ⚠️ **超时仅展示、正常参与打分**（prompt-03-v2-wrapup 任务一）
            notes.append(
                f"该条超时（> N={max_group_duration:g}s）—— 仅展示字段，"
                "不淘汰、正常参与打分（2.0 组≠成片）"
            )
        if entry.get("verdict") == "⚠️ 需人看":
            notes.append("质检标 ⚠️ 需人看（不自动淘汰）")
        if entry.get("verdict") in ("❌ 故障", "❌ 孤组"):
            notes.append(f"质检硬淘汰（{entry.get('verdict')}）—— match 选组时剔除")

        row: dict[str, Any] = {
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
        if dense_estimate_s is not None:
            # dense 风格留痕：duration_fit 的输入值（精剪预估时长，秒）
            row["dense_estimate_seconds"] = round(dense_estimate_s, 3)
        rows.append(row)

    rows.sort(key=lambda r: r["final_score"], reverse=True)

    params_payload: dict[str, Any] = {
        "gap_seconds": gap_seconds,
        "max_group_duration": max_group_duration,
        "weights": weights,
        "strong_word_count": len(strong_words),
        "carrier_word_count": len(carrier_words),
        "weak_word_count": len(weak_words),
    }
    if style == "dense":
        # 仅 dense 落盘风格与分段（original 输出保持原样，零变更）
        params_payload["style"] = style
        params_payload["dense_duration"] = {
            "floor": cfg.dense_duration_floor,
            "under_floor_score": cfg.dense_duration_under_floor_score,
            "short_score": cfg.dense_duration_short_score,
            "ideal_min": cfg.dense_duration_ideal_min,
            "ideal_max": cfg.dense_duration_ideal_max,
            "long_decay": cfg.dense_duration_long_decay,
            "long_floor": cfg.dense_duration_long_floor,
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    score_path = out_dir / "quality_score.json"
    score_path.write_text(
        json.dumps(
            {
                "generated_at": now,
                "step": "scoring",
                "probe": False,
                "note": "正式 step（原 probe_scoring 搬迁，初值未改）；阈值/权重/词库全是初值"
                "（ADR-036 / prompt §27.3 第 5 条）",
                "params": params_payload,
                "ledger_note": ledger_note,
                "scores": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    baseline_path = _pick_baseline(out_dir, None)
    baseline = None
    if baseline_path is not None and baseline_path.exists():
        baseline = _read_json(baseline_path)

    report_path = out_dir / "scoring_report.md"
    _write_report(
        report_path,
        rows,
        ledger_note,
        strong_words,
        carrier_words,
        weak_words,
        weights,
        baseline,
        _baseline_label(baseline_path),
    )

    # ── 未命中词清单独立落盘（prompt-03-v2-wrapup 任务六）────────────
    # 迭代闭环输入：review → 补 STD-005 词表。**本轮不补词**。
    unmatched_counts: dict[str, int] = {}
    for row in rows:
        for word in row.get("unmatched_words", []) or []:
            key = str(word)
            unmatched_counts[key] = unmatched_counts.get(key, 0) + 1
    unmatched_words = [
        {"word": word, "count": count}
        for word, count in sorted(unmatched_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    unmatched_path = out_dir / "unmatched_words.json"
    unmatched_path.write_text(
        json.dumps(unmatched_words, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    _print_summary(rows, ledger_note, weights)
    print(f"\n质量分落盘 → {score_path}")
    print(f"分布报告 → {report_path}")
    print(f"未命中词落盘 → {unmatched_path}（{len(unmatched_words)} 个唯一词）")
    return StepOutcome(
        status="ok",
        exit_code=0,
        artifacts=(score_path, report_path, unmatched_path),
        message=(
            f"打分完成：{len(rows)} 组｜质量分 → {score_path.name}｜"
            f"未命中词 {len(unmatched_words)} 个"
        ),
    )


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


def _stdev_cell(values: Sequence[float]) -> str:
    """报告里的样本标准差格 —— 单行 scores 时 ``statistics.stdev`` 会抛
    ``StatisticsError``（要求 ≥2 点），此处返回 ``N/A``。≥2 点时数值不变。"""
    return "N/A" if len(values) < 2 else f"{statistics.stdev(values):.2f}"


def _write_report(
    path: Path,
    rows: Sequence[dict[str, Any]],
    ledger_note: str,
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
    lines.append(f"| **标准差** | **{_stdev_cell(quality)}** | {_stdev_cell(final)} |")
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
            stdev_delta_cell = (
                f"{(statistics.stdev(quality) - statistics.stdev(base_quality)):+.2f}"
                if len(quality) >= 2 and len(base_quality) >= 2
                else "N/A"
            )
            lines.append(
                f"| **标准差** | **{_stdev_cell(base_quality)}** | "
                f"**{_stdev_cell(quality)}** | "
                f"**{stdev_delta_cell}** |"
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
    weights: dict[str, float],
) -> None:
    quality = [r["quality_score"] for r in rows]
    final = [r["final_score"] for r in rows]
    over = [r["group_id"] for r in rows if r["over_n"]]

    print("═══ 选片八维打分（scoring step）═══")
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
