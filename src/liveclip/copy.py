"""环节 2.6 文案生成（ADR-016）。

**两个世代并存**（2.0 绞杀者约束，plan §3.5：新实现先并行跑通，旧实现逐步下线）：

| | 1.0（本模块上半段） | 2.0（本模块下半段「2.0 相邻组级」） |
|---|---|---|
| 粒度 | **款级**（``style_index``） | **相邻卖点组级**（``style_index`` = 组序号）—— **已改** |
| 数据源 | ``preselect.json``（款级现成）+ ``analysis.json`` | ``analysis_llm.json``（dense 话题单元）+ ``plan.json``（段起点）+ ``transcript.json``（逐句）—— **不读 ``subclips.json``**（ADR-035 决策 8.1：子片段层闸门会被单片段击穿，改 dense 层后零超限） |
| 分组依据 | 款边界（``style_boundaries``） | **gap ≤ 50s 聚类**（``style_boundaries`` 已证是幻影）+ 成片时长 ≤ 60s（双约束 AND，**宁拆不并**） |
| 素材 | 开拍 chat 的段级 summary | A-2a 逐句转写（``text_corrected``），**只喂 Top3 卖点 + dense 区间内的句** |
| 编排 | ``run_copy``（本模块内） | ``liveclip.steps.subcopy``（步骤层） |
| 术语纠错 | ❌ 无（**gap**） | ✅ 词表层（ADR-027 决策 1/2） |
| token 用量 | ❌ 未落盘 | ✅ 逐次落盘 ``copy_usage.json``（降耗对比的前提） |

**位置**：预选择之后、包装之前（ADR-016 决策 1）。先选后写 —— 只为入选款
生成，调用数减半；且晚于包装就要回改已落盘的 meta（spec §3.5）。

**四条不可让步的性质**：

1. **每条主张必须挂 basis**（ADR-016 决策 4）。``basis`` 非空、且每条
   ``start/end`` 落在该款区间内 —— 否则该款文案判失败、留空 + 警告，**不编造**。
2. **送 LLM 的 payload 不含款号 / 价格**（ADR-016 决策 5，spec §4.1）。
   只用 ``style_index`` 做本地索引，生成后本地回绑款号。**拦截点在代码里**，
   不靠人记得。
3. **合规命中只标注不删**（ADR-016 决策 6）。本地词表扫 → 写 ``risk_flags``，
   **不自动改写、不静默删除** —— 交人决定。
4. **语言跟随口播**（ADR-016 决策 3b）。判定链四级：``smartedit lang`` →
   ``analysis._source`` 的转写语言标记 → **转写文本本身**（``summary`` 含中文
   ⇒ zh，否则 en）→ config 显式值。
   ⚠️ **四级全落空 ⇒ 停该款并报「VO 语言无法确定」，不猜** —— 没有兜底语言。

**寓意可写**（ADR-016 决策 6）：纹样寓意（鲤鱼跃龙门 → 上进 / 考试 / 毕业）
是新中式的核心卖点，**允许写**，但须引主播原话（带 basis）；
**不得**延伸为改运 / 招财 / 辟邪类效果承诺。本地词表只管功效与宗教王室词。

⚠️ **prompt 常量先落代码** —— 跑通后由 02 抽到 ``docs/standards/009-copywriting-prompt.md``。
本模块**不写** standards 文档。

纯计算 + 网络模块：不含落盘策略决策，落盘由调用方（``run_copy``）决定。
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from liveclip.core.config import CopyConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.visual_description import (
    MATCH_RESULT_REL,
    load_group_ranges,
    load_visual_descriptions,
    resolve_by_time,
)
from liveclip.core.workspace import Workspace
from liveclip.glossary import Glossary, default_glossary, load_cover_forbidden
from liveclip.match import LLMUsage

__all__ = [
    "AdjacentGroup",
    "BasisRef",
    "CopyAnalysis",
    "CopyClient",
    "CopyError",
    "CopyFact",
    "CopyItem",
    "CopyStyle",
    "DenseSpan",
    "DenseUnit",
    "MaterialSentence",
    "OrphanGroup",
    "RateLimitError",
    "SellingPointRef",
    "StyleCopy",
    "StyleMaterial",
    "SubClipSpan",
    "TermFix",
    "UsageClient",
    "apply_cover_forbidden",
    "apply_term_fixes",
    "build_payloads",
    "build_prompt",
    "build_style_inputs",
    "build_style_prompt",
    "check_style_copy",
    "correct_terms",
    "default_cover_forbidden",
    "detect_material_language",
    "detect_transcript_language",
    "fallback_copy_for_group",
    "fallback_title_from_selling_points",
    "generate",
    "group_dense_units_into_adjacent_groups",
    "group_subclips_into_adjacent_groups",
    "load_copy_analysis",
    "load_copy_index",
    "load_fallback_copy_context",
    "load_trim_report_rows",
    "make_minimax_client",
    "make_usage_client",
    "merge_cover_flags",
    "merge_dense_units",
    "parse_dense_units",
    "parse_style_response",
    "parse_subclip_spans",
    "parse_transcript_sentences",
    "resolve_language",
    "run_copy",
    "scan_cover_forbidden",
    "scan_risk",
    "select_top_selling_points",
    "split_orphan_groups",
    "validate",
]


class CopyError(RuntimeError):
    """文案生成失败（调用失败 / 输出无法解析 / 校验不通过）。"""


class RateLimitError(CopyError):
    """LLM 调用被限流 / 用量上限（HTTP 429）。

    ⚠️ **与普通调用失败区分开** —— 429 不是「这次内容不对」，
    而是「现在不能再调了」。⇒ 调用方应**退避后重试**，
    而不是立刻重试（重试也只会再吃一个 429）。
    """


# ══════════════════════════════════════════════════════════════════════════
# 输入数据结构
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class CopyFact:
    """一条**带时间戳的事实**（ADR-016 背景：``segments[].summary``）。

    :param start: 起始秒（**全场绝对秒**）
    :param end: 结束秒
    :param category: 分段类别（闲聊 / 衣服讲解 / 知识讲解）
    :param summary: 该段的事实句 —— **basis 的来源**
    """

    start: float
    end: float
    category: str
    summary: str

    @property
    def is_chat(self) -> bool:
        """是否闲聊段。

        ⚠️ 闲聊段常是中英混杂的模板话（「欢迎新观众」）⇒ 语言判定时
        优先排除（见 :func:`detect_transcript_language`）。
        """
        return self.category == "闲聊"


@dataclass(frozen=True, slots=True)
class CopyStyle:
    """一款的款级属性。

    :param style_index: 款序号（**本地索引**，不含款号）
    :param start: 款式区间起始秒（全场绝对秒）
    :param end: 款式区间结束秒
    :param fabric_term: 面料术语正词
    :param color_and_style: 画面可见的颜色与轮廓
    :param dense_range: 卖点密集区间 ``(起, 止)``，可能为空
    """

    style_index: int
    start: float
    end: float
    fabric_term: str = ""
    color_and_style: str = ""
    dense_range: tuple[float, float] | None = None


@dataclass(frozen=True, slots=True)
class CopyAnalysis:
    """内容分析结果（``analysis.json`` 的文案视角）。

    :param segments: 事实分段
    :param styles: 逐款标注
    :param language: ``_source`` / ``_meta`` 里的语言标记（**可能为空**）
    """

    segments: tuple[CopyFact, ...] = field(default_factory=tuple)
    styles: tuple[CopyStyle, ...] = field(default_factory=tuple)
    language: str = ""


@dataclass(frozen=True, slots=True)
class StyleCopyInput:
    """一款的**生成素材**（送 LLM 的内容，已脱敏）。

    ⚠️ **不含款号**（ADR-016 决策 5）—— 只有 ``style_index``。

    ⚠️ **画面描述字段是 ``visual_description``**（ADR-043 决策 1）——
    权威来源 = match 的 ``video_description``。⚠️ **它可以是空串**
    （match 没跑 / manual 档 / 无匹配）⇒ 决策 3 兜底：只写 ``fabric_term``
    + 卖点，**颜色款式不强写**，**不退回** chat 的 ``color_and_style``。
    """

    style_index: int
    fabric_term: str
    visual_description: str
    style_start: float
    style_end: float
    dense_range: tuple[float, float] | None
    facts: tuple[CopyFact, ...]


@dataclass(frozen=True, slots=True)
class BasisRef:
    """一条主张的依据（ADR-016 决策 2）。

    :param start: 依据片段起始秒（**必须落在该款区间内**）
    :param end: 依据片段结束秒
    :param claim: 主张要点（对应素材里的原话）
    """

    start: float
    end: float
    claim: str

    def to_dict(self) -> dict[str, object]:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "claim": self.claim,
        }


@dataclass(frozen=True, slots=True)
class CopyItem:
    """一条文案（款级）。

    :param style_index: 款序号（本地索引）
    :param title: 标题。**非空是硬要求**（spec §3.3 环节 5）
    :param description: 描述
    :param hashtags: **最终**话题标签（固定格 + 特有词，不带 ``#``）——
        对外接口**不变**（下游 package/cover/subcopy 零改动）
    :param specific_tag: LLM 产出的「视频特有词」（**只 1 个或空**）。
        ⚠️ **固定格不在这里** —— 固定格本地拼（ADR-017 回填）
    :param basis: 依据列表。**非空是硬要求**
    :param risk_flags: 合规命中标注（**只标注，不改写**）
    :param style_code: 款号 —— **本地回绑**，模型不接触
    """

    style_index: int
    title: str = ""
    description: str = ""
    hashtags: tuple[str, ...] = ()
    specific_tag: str = ""
    basis: tuple[BasisRef, ...] = ()
    risk_flags: tuple[str, ...] = ()
    style_code: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "style_code": self.style_code,
            "style_index": self.style_index,
            "title": self.title,
            "description": self.description,
            "hashtags": list(self.hashtags),
            "specific_tag": self.specific_tag,
            "basis": [b.to_dict() for b in self.basis],
            "risk_flags": list(self.risk_flags),
        }


#: LLM 客户端签名（1.0）—— ``(prompt 文本) -> 原始输出文本``。
CopyClient = Callable[[str], str]

#: LLM 客户端签名（2.0）—— **返回 ``(文本, usage)``**。
#:
#: ⚠️ 2.0 单独一个类型，**不改 1.0 的** —— 1.0 的调用方（``generate`` /
#: ``run_copy``）不读 usage，改了会牵连一片。
#: usage 逐次落盘是降耗对比的前提（ADR-016 2.0 修订决策 3）。
UsageClient = Callable[[str], tuple[str, LLMUsage]]


# ══════════════════════════════════════════════════════════════════════════
# 合规词表（ADR-016 决策 6 / RES-006 §7.1）
# ══════════════════════════════════════════════════════════════════════════

#: 功效宣称（**禁**）—— RES-006 §7.1「功效黑名单（全品类）」
_EFFICACY_TERMS: tuple[str, ...] = (
    "cooling",
    "quick-dry",
    "quick dry",
    "antibacterial",
    "upf",
    "skincare",
    "ice-feel",
    "ice feel",
    "hypoallergenic",
    "凉感",
    "速干",
    "抗菌",
    "防晒",
    "护肤",
    "冰感",
    "发热保暖",
)

#: 宗教 / 王室词（**禁**）—— 泰站对王室宗教表述敏感
_RELIGION_ROYAL_TERMS: tuple[str, ...] = (
    "sacred",
    "royal",
    "temple",
    "blessed",
    "holy",
    "divine",
    "auspicious",
    "王室",
    "皇室",
    "王族",
    "神圣",
    "寺庙",
    "佛堂",
    "神明",
)

#: 绝对化用语（**禁**）
_ABSOLUTE_TERMS: tuple[str, ...] = (
    "only",
    "no.1",
    "no 1",
    "leading",
    "the finest",
    "best",
    "唯一",
    "第一",
    "顶级",
    "最好",
    "最佳",
)

#: 寓意变功效（**禁**）—— 寓意本身可写，延伸成效果承诺即违规
_FORTUNE_PROMISE_TERMS: tuple[str, ...] = (
    "改运",
    "转运",
    "招财",
    "聚财",
    "辟邪",
    "挡灾",
    "消灾",
    "挡煞",
    "治病",
    "保平安",
    "提升运势",
    "化解厄运",
    "招财进宝",
    "bring prosperity",
    "attract wealth",
    "ward off evil",
    "good luck",
)

#: 无源数字（**禁**）—— 只禁「性能指标类」数字，材质成分（100% silk）不禁
_UNSOURCED_NUMBER_TERMS: tuple[str, ...] = (
    "透气率",
    "抗菌率",
    "抗紫外线率",
    "防晒指数",
    "姆米",
    "克重",
    "gsm",
    "moisture-wicking rate",
)

#: 风险标注的类别前缀
_RISK_EFFICACY = "功效宣称"
_RISK_RELIGION_ROYAL = "宗教王室"
_RISK_ABSOLUTE = "绝对化"
_RISK_FORTUNE = "寓意变功效"
_RISK_UNSOURCED = "无源数字"
#: **封面禁词**（标题层）—— ADR-016 决策 8 / STD-005 §4.5
_RISK_COVER = "封面禁词"


def _latin_pattern(term: str) -> re.Pattern[str]:
    """拉丁词按**词边界**匹配。

    ⚠️ 不按子串 —— 否则 ``uv`` 会命中 ``louvre``、``only`` 会命中 ``stone``。
    """
    return re.compile(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])")


def scan_risk(text: str) -> tuple[str, ...]:
    """扫合规词表，**只标注不改写**（ADR-016 决策 6）。

    **命中不删、不改** —— 用户级纪律「不静默丢主张」：只能换表达，不能悄悄消失。
    命中项交人决定。

    **三类分开**（ADR-016 决策 6）：

    | 类别 | 处置 |
    |---|---|
    | 纹样寓意（鲤鱼跃龙门 → 上进 / 考试 / 毕业） | ✅ **不命中** —— 不是违规 |
    | 寓意变功效（改运 / 招财 / 辟邪） | ❌ 命中 |
    | 宗教 / 王室词 | ❌ 命中 |
    | 功效宣称 / 绝对化 / 无源数字 | ❌ 命中 |

    ⚠️ **中文「吉祥」不列黑名单** —— 它是纹样的常规描述（「吉祥纹」），
    而英文 ``auspicious`` 命中宗教宣称读法。两者读法不同，故不同表。
    若人审认为中文也要拦，改这张表即可（**只加词表，不改逻辑**）。

    :return: 命中项，形如 ``"功效宣称:cooling"``；无命中返回空元组
    """
    lowered = text.lower()
    hits: list[str] = []

    for term in _EFFICACY_TERMS:
        if _match_term(lowered, term):
            hits.append(f"{_RISK_EFFICACY}:{term}")
    for term in _RELIGION_ROYAL_TERMS:
        if _match_term(lowered, term):
            hits.append(f"{_RISK_RELIGION_ROYAL}:{term}")
    for term in _ABSOLUTE_TERMS:
        if _match_term(lowered, term):
            hits.append(f"{_RISK_ABSOLUTE}:{term}")
    for term in _FORTUNE_PROMISE_TERMS:
        if _match_term(lowered, term):
            hits.append(f"{_RISK_FORTUNE}:{term}")
    for term in _UNSOURCED_NUMBER_TERMS:
        if _match_term(lowered, term):
            hits.append(f"{_RISK_UNSOURCED}:{term}")

    # 去重且保持稳定顺序
    seen: set[str] = set()
    unique: list[str] = []
    for hit in hits:
        if hit not in seen:
            seen.add(hit)
            unique.append(hit)
    return tuple(unique)


def _match_term(lowered: str, term: str) -> bool:
    """术语命中判定。拉丁词走词边界，中文词走子串。"""
    if term.isascii():
        return bool(_latin_pattern(term).search(lowered))
    return term in lowered


# ══════════════════════════════════════════════════════════════════════════
# 封面禁词（标题层）—— ADR-016 决策 8 / STD-005 §4.5
# ══════════════════════════════════════════════════════════════════════════
#
# ⚠️ **与「素材禁传词」是两回事**（这正是 03 首版搞错的地方）：
#
# | 词类 | 作用层 | 处理 |
# |---|---|---|
# | 素材禁传（价格 / 供应商 / 工厂…） | 素材层 | 整句剔除，**视频也不能讲**（spec §4.1 隐私红线） |
# | 封面禁词（供应链 / 爆款 / 姆米…） | **标题层** | 素材**保留**，只机械校验 ``title`` → ``risk_flags`` |
#
# ⇒ 视频里能讲（真实工艺描述 / 营销话术），写进封面标题才显 low / 触发审核。
# ⇒ **只标注、不改写、不硬拦**（ADR-016 决策 6 / 决策 8）。
# ⇒ **范围 = 只拦 title**（``description`` 不拦）。


def scan_cover_forbidden(
    title: str,
    forbidden: Sequence[str] = (),
) -> tuple[str, ...]:
    """扫**封面禁词**（标题层）—— **只标注不改写、不硬拦**。

    :param title: 标题文本。**只查 title**，``description`` 不查
    :param forbidden: 禁词表（STD-005 §4.5，由
        :func:`liveclip.glossary.load_cover_forbidden` 加载）
    :return: 命中项，形如 ``"封面禁词:爆款"``；无命中返回空元组

    ⚠️ **中文走子串匹配**（无词边界概念）——「爆款」命中「爆款连衣裙」。
    ⚠️ **与 :func:`scan_risk` 的结果独立** —— STD-005 §4.5 明确
    「两者独立判断、叠加标注」（例：``30 姆米`` 同时触 §4.2 无源数字 +
    §4.5 封面禁词）。
    """
    if not title or not forbidden:
        return ()
    hits: list[str] = []
    seen: set[str] = set()
    for word in forbidden:
        token = word.strip()
        if not token or token in seen:
            continue
        if token in title:
            seen.add(token)
            hits.append(f"{_RISK_COVER}:{token}")
    return tuple(hits)


@lru_cache(maxsize=1)
def default_cover_forbidden() -> tuple[str, ...]:
    """默认封面禁词表（STD-005 §4.5）—— **带缓存**，IO 只发生一次。

    ⚠️ **给「拿不到配置」的调用点用**（1.0 链路没有 glossary 配置项）。
    2.0 步骤层**显式加载**（走 ``SubCopyConfig.glossary_path``，同一份文档
    的 §4.5 小节），不靠这个默认值。
    """
    return load_cover_forbidden()


def merge_cover_flags(
    title: str,
    forbidden: Sequence[str] = (),
    existing: Sequence[str] = (),
) -> tuple[str, ...]:
    """把**封面禁词**命中并入已有的 ``risk_flags``。

    :param title: 标题文本（**只查 title**，``description`` 不查）
    :param forbidden: 禁词表（STD-005 §4.5）
    :param existing: 已有标注（``scan_risk`` 的结果等）
    :return: 合并后的标注元组（**去重、保序**）

    ⚠️ **只标注不改写、不硬拦**（ADR-016 决策 6 / 决策 8）—— 命中不删词、
    不改标题，交人复核。
    """
    merged = list(existing)
    for hit in scan_cover_forbidden(title, forbidden):
        if hit not in merged:
            merged.append(hit)
    return tuple(merged)


def apply_cover_forbidden(
    item: StyleCopy,
    forbidden: Sequence[str] = (),
) -> StyleCopy:
    """给一条文案补上**封面禁词**标注（**只标注不改写、不硬拦**）。

    ⚠️ **只查 ``title``** —— ``description`` 不查（ADR-016 决策 8：
    作用层 = 标题层）。

    ⚠️ **与既有的合规词表标注（``scan_risk``）叠加**，两者独立
    （STD-005 §4.5：「两者独立判断、叠加标注」）。

    :param item: 原文案
    :param forbidden: 禁词表
    :return: **新**文案（``risk_flags`` 追加封面禁词命中）；无命中时原样返回
    """
    hits = scan_cover_forbidden(item.title, forbidden)
    if not hits:
        return item
    return replace(item, risk_flags=merge_cover_flags(item.title, forbidden, item.risk_flags))


# ══════════════════════════════════════════════════════════════════════════
# Prompt（ADR-016 决策 3：人设 prompt，不引新依赖）
# ══════════════════════════════════════════════════════════════════════════

#: 人设 + 硬约束（**常量先落代码**，跑通后由 02 抽到 standards）
COPY_PROMPT_TEMPLATE = """你是跨境女装短视频的文案写手（东南亚市场，丝绸 / 宋锦 / 香云纱类目）。

【任务】
为下面这一款服装，写一条 TikTok 短视频的**发布文案**：标题、描述、话题标签。

【写作原则】
1. 优先写「**可验证的产品差异**」—— 买家能摸到、能对比、能看出来的差别
   （例：花型是织出来的，不是印染的）。不要写「国家级非遗」这类背书。
2. **每一条主张都必须能在【素材】里找到依据**，并写进 basis。
   basis 的 start / end 必须**直接抄素材里给出的起止秒**，不许自己编。
3. **一条视频 = 一个款 = 多个卖点** —— 描述要**覆盖这一款的多个卖点**
   （不要只写一个卖点就收尾），卖点之间用自然语串起来。
4. 纹样寓意**可以写**（例：「鲤鱼跃龙门」象征上进、适合考试或毕业场合），
   前提是主播本场确实讲过，且必须带 basis 引用主播原话。
   ⚠️ 寓意**不得**延伸成效果承诺：不许写改运 / 招财 / 辟邪 / 治病 / 保平安 / 转运。
5. **禁止**宗教与王室相关表述：sacred / royal / temple / blessed / holy / divine /
   王室 / 皇室 / 神圣 / 寺庙 / 佛堂。
6. **禁止**功效宣称：cooling / quick-dry / antibacterial / UPF / skincare / ice-feel /
   hypoallergenic，以及「凉感 / 速干 / 抗菌 / 防晒 / 护肤」等同义宣称。
   「透气」「凉爽」只能作为**手感描述**，不得延伸为功能承诺。
7. **禁止**绝对化用语：only / No.1 / leading / the finest / best，以及「唯一 / 第一 / 顶级 / 最好」。
8. **禁止**无源数字：不许写透气率、抗菌率、姆米、克重等没有检测支撑的指标数字。
9. **禁止**出现款号、价格、销量、账号、供应商等业务信息。
10. 标题要短、要具体，不堆砌形容词。

【语言】
文案与话题标签都用**{language_label}**写。话题标签与文案同语言。

【标题长度】
不超过 {title_max_chars} 个字符。

【视频特有词】
输出 1 个话题特有词：这条视频的差异化卖点（面料差异 / 工艺 / 版型特点），
**不带 # 前缀**、**不含空格**、**不超过 5 个汉字**。提不出就输出空字符串 ""。
前几格（{hashtag_base_hint}）由本地拼（**账号级配置，不硬编码**），你**不要输出**它们。
{extra_languages_hint}

【输出】
**严格输出 JSON 数组**，不要任何解释文字、不要 Markdown 代码块：
[{{"style_index": {style_index}, "title": "...", "description": "...",
  "specific_tag": "...",
  "basis": [{{"start": 0, "end": 0, "claim": "这条主张对应的素材原话要点"}}],
  "risk_flags": []}}]
"""


#: 语言代码 → 写法指示
_LANGUAGE_LABELS: dict[str, str] = {
    "zh": "简体中文",
    "zh-hans": "简体中文",
    "zh-cn": "简体中文",
    "zh-tw": "繁体中文",
    "en": "英语",
    "en-us": "英语",
    "en-gb": "英语",
    "th": "泰语",
    "vi": "越南语",
    "id": "印尼语",
    "ms": "马来语",
    "ja": "日语",
    "ko": "韩语",
}


def language_label(language: str) -> str:
    """语言代码 → 写法指示。未知代码原样返回。"""
    return _LANGUAGE_LABELS.get(language.strip().lower(), language.strip() or "英语")


#: 「视频特有词」的最大字数（ADR-017 回填：特有词 = 差异化卖点，短）
SPECIFIC_TAG_MAX_CHARS = 5


def hashtag_base_hint(hashtag_base: Sequence[str]) -> str:
    """固定格给 prompt 看的说明（**只作提示，不让模型输出**）。

    ⚠️ **固定格必须本地拼**（ADR-017「LLM 只填最后一格」）—— 让模型抄
    必漏地域词（实测产出「四经绞罗/版型/省/女装」，缺地域词与宽泛词）。

    :param hashtag_base: 账号级固定格
    :return: 提示文本
    """
    if not hashtag_base:
        return "（本账号没有固定格，请输出 1 个视频特有词）"
    return "、".join(hashtag_base)


def check_specific_tag(
    specific_tag: str,
    hashtag_base: Sequence[str] = (),
) -> tuple[bool, str]:
    """校验 LLM 产出的「视频特有词」（ADR-017 回填）。

    | 校验 | 不通过 |
    |---|---|
    | 要么空字符串、要么 1 个词 | 判失败 |
    | 不含 ``#`` 前缀 | 判失败 |
    | 不含空格 | 判失败 |
    | 不与固定格重复 | 判失败 |
    | 不超过 :data:`SPECIFIC_TAG_MAX_CHARS` 字 | 判失败 |

    :param specific_tag: 模型产出的特有词
    :param hashtag_base: 账号级固定格
    :return: ``(是否通过, 失败原因)``；通过时原因为空串
    """
    tag = specific_tag.strip()
    if not tag:
        return True, ""  # 提不出就空着 —— **不编造**
    if tag.startswith("#"):
        return False, f"特有词不能带 # 前缀：{tag}"
    if any(ch.isspace() for ch in tag):
        return False, f"特有词不能含空格：{tag}"
    if len(tag) > SPECIFIC_TAG_MAX_CHARS:
        return False, f"特有词超过 {SPECIFIC_TAG_MAX_CHARS} 字：{tag}"
    if tag in set(hashtag_base):
        return False, f"特有词与固定格重复：{tag}"
    return True, ""


def merge_hashtags(
    specific_tag: str,
    hashtag_base: Sequence[str] = (),
) -> tuple[str, ...]:
    """**本地拼**最终 hashtags = 固定格 + 特有词（ADR-017 回填）。

    ⚠️ **对外接口不变** —— 落盘的 ``hashtags`` 仍是**最终列表**
    （``base + [特有词]``），下游 package / cover / subcopy **零改动**。

    :param specific_tag: 模型产出的特有词（空 ⇒ 只有固定格）
    :param hashtag_base: 账号级固定格
    :return: 最终 hashtags 元组
    """
    base = tuple(str(t).strip() for t in hashtag_base if str(t).strip())
    tag = specific_tag.strip()
    if not tag:
        return base
    if tag in base:
        return base  # 重复则**只保固定格**，不重复落
    return (*base, tag)


def build_prompt(
    item: StyleCopyInput,
    *,
    language: str = "en",
    title_max_chars: int = 40,
    hashtag_base: Sequence[str] = (),
    hashtag_extra_languages: Sequence[str] = (),
) -> str:
    """组装 prompt（人设 + 硬约束 + 本款素材）。

    ⚠️ **素材里没有款号** —— 这是 ADR-016 决策 5 的落点：外传 payload 只说
    「商品是什么」，不说「生意怎么样」（spec §4.1）。

    ⚠️ **hashtag 固定格不由模型产出**（ADR-017 回填）—— prompt 只让模型
    填「视频特有词」1 个，固定格**本地拼**。
    """
    extra_hint = ""
    if hashtag_extra_languages:
        names = "、".join(language_label(x) for x in hashtag_extra_languages)
        extra_hint = f"另外补 1 个{names}话题标签（可被平台识别为多语言标签）。"

    dense = item.dense_range
    dense_text = f"{dense[0]:.0f}-{dense[1]:.0f} 秒" if dense else "（本场分析未标注）"

    lines = [
        COPY_PROMPT_TEMPLATE.format(
            language_label=language_label(language),
            title_max_chars=title_max_chars,
            hashtag_base_hint=hashtag_base_hint(hashtag_base),
            extra_languages_hint=extra_hint,
            style_index=item.style_index,
        ),
        "【款式】",
        f"款式序号：{item.style_index}",
        f"面料：{item.fabric_term or '（分析未给出正词）'}",
        # ⚠️ **画面描述 = match 的 video_description**（ADR-043 决策 1）。
        # ⚠️ **空 ⇒ 不写这一行**（决策 3）—— 不写「（分析未给出描述）」这种
        # 误导性占位（会让模型以为「有描述但没写出来」），更**不退回**
        # chat 的 color_and_style（那是另一个时刻的衣服）。
        *([f"画面描述：{item.visual_description}"] if item.visual_description.strip() else []),
        f"款式区间：{item.style_start:.0f}-{item.style_end:.0f} 秒",
        f"卖点密集区间：{dense_text}",
        "",
        "【素材】（主播口播的事实记录；start/end 是**全场绝对秒**）",
    ]
    if not item.facts:
        lines.append("（本款区间内没有可用素材 —— 无法生成合规文案）")
        return "\n".join(lines)

    for index, fact in enumerate(item.facts, start=1):
        marker = ""
        if dense and fact.start < dense[1] and fact.end > dense[0]:
            marker = "  ★卖点密集区"
        lines.append(
            f"{index}. [{fact.start:.0f}-{fact.end:.0f}] {fact.category}{marker}：{fact.summary}"
        )
    lines.append("")
    lines.append("（★ 标记的是本款卖点最集中的片段，主张优先从这里取依据）")
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════════════════
# 素材组装
# ══════════════════════════════════════════════════════════════════════════


#: 送 LLM 前**必须剔除**的素材（spec §4.1 数据边界）。
#:
#: ⚠️ **这些是主播口播里的商业内容** —— 例：「源头厂家价格便宜」「新币七八十」
#: 「手工盘扣耗时及成本」「开价引导」。规格 §4.1 禁外传**价格 / 成本 / 销量 /
#: 供应商**，所以这类素材**整段不送** —— 不是靠 prompt 说「别写价格」，
#: 而是**根本不把它送出去**（ADR-016 决策 5 的原话：「在每个外传入口做拦截，
#: 不能靠人记得」）。
#:
#: 被剔除的素材**不会**成为 basis 的可选来源 ⇒ 模型无从引用它。
_FACT_FORBIDDEN_PATTERNS: tuple[str, ...] = (
    "价格",
    "售价",
    "开价",
    "报价",
    "成本",
    "工本",
    "利润",
    "销量",
    "优惠",
    "折扣",
    "批发",
    "零售价",
    "新币",
    "美元",
    "美金",
    "欧元",
    "美金",
    "元一个",
    "源头厂家",
    "源头工厂",
    "工厂",
    "厂家",
    "供应商",
    "货号",
    "代发",
)

#: ⚠️ **本表只放「隐私 / 合规红线」词**（spec §4.1）—— 视频也不能讲、素材层
#: 整句剔除。
#:
#: **营销调性词不在此表**（ADR-016 决策 8）：``供应链`` / ``供货`` /
#: ``薄利多销`` / ``爆款`` / ``卖爆`` / ``全部包掉`` / ``姆米`` / ``克重`` /
#: ``透气率`` / ``抗菌率`` —— 这些**视频里能讲**（真实工艺描述 / 营销话术），
#: 只在**封面标题**层禁写 ⇒ 归 STD-005 §4.5「封面禁词」，由
#: :func:`liveclip.glossary.load_cover_forbidden` 加载，命中只标注
#: ``risk_flags``（**只标注不改写、不硬拦**）。
#:
#: ⚠️ **教训（ADR-016 决策 8）**：03 首版把封面禁词错当素材禁传词写进了
#: 本表 ⇒ 主播讲「供应链 / 爆款」的素材被整句剔除、组 3 变空组。
#: 根因 = 没区分「隐私红线」（视频也不能讲）与「营销调性词」（仅封面不能写）。


def _fact_is_exposable(summary: str) -> bool:
    """该素材能否外传给 LLM。

    :return: False = 命中禁传内容，**整段剔除**
    """
    return not any(pattern in summary for pattern in _FACT_FORBIDDEN_PATTERNS)


def build_payloads(
    analysis: CopyAnalysis,
    styles: Sequence[CopyStyle],
    selected: Sequence[int],
    *,
    visual_descriptions: Mapping[int, str] | None = None,
) -> list[StyleCopyInput]:
    """组装待生成款的素材（**已脱敏**）。

    :param analysis: 内容分析（提供事实分段）
    :param styles: 款级属性列表
    :param selected: 入选的 ``style_index`` 列表
    :param visual_descriptions: ``{style_index: 画面描述}`` —— **来自 match 的
        ``video_description``**（ADR-043 决策 1 的权威来源）。
        ``None`` ⇒ 没有 match 结果 ⇒ 全部落到决策 3 兜底。
    :return: 每个入选款一个 :class:`StyleCopyInput`

    ⚠️ **只取该款区间内的事实**（含边界重叠）—— 素材越界，模型越容易串款。
    ⚠️ **含价格 / 成本 / 供应商的素材整段剔除**（spec §4.1）—— 见
    :data:`_FACT_FORBIDDEN_PATTERNS`。

    ⚠️ **画面描述取 ``video_description``，不是 ``color_and_style``**
    （ADR-043 决策 1）：``color_and_style`` 是 chat 在**段级（300–400s）**尺度
    估的（RES-046 §4.8 实测 3/5 张冠李戴），而 ``video_description`` 是 match
    **看帧**产出的、与画面严格对齐。⚠️ **取不到就是取不到**（决策 3）——
    **绝不退回 ``color_and_style``**，颜色款式不强写。
    """
    wanted = set(selected)
    by_index = {style.style_index: style for style in styles}
    descriptions = visual_descriptions or {}
    out: list[StyleCopyInput] = []

    for index in sorted(wanted):
        style = by_index.get(index)
        if style is None:
            continue
        facts = tuple(
            fact
            for fact in analysis.segments
            if min(fact.end, style.end) - max(fact.start, style.start) > 0.0
            and _fact_is_exposable(fact.summary)
        )
        out.append(
            StyleCopyInput(
                style_index=style.style_index,
                fabric_term=style.fabric_term,
                # ⚠️ **权威来源 = match 的 video_description**（ADR-043 决策 1）。
                # ⚠️ **空就是空**（决策 3）—— 不退回 chat 的 color_and_style。
                visual_description=str(descriptions.get(index, "") or ""),
                style_start=style.start,
                style_end=style.end,
                dense_range=style.dense_range,
                facts=facts,
            )
        )
    return out


def load_copy_analysis(path: Path) -> CopyAnalysis:
    """读 ``analysis.json``（文案视角）。

    :raises CopyError: 文件不存在 / 解析失败
    """
    if not path.exists():
        raise CopyError(f"分析文件不存在：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CopyError(f"分析 JSON 读取失败：{path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise CopyError(f"分析 JSON 根节点必须是对象：{path}")

    segments = tuple(
        CopyFact(
            start=float(item.get("start", 0.0)),
            end=float(item.get("end", 0.0)),
            category=str(item.get("category", "")),
            summary=str(item.get("summary", "")),
        )
        for item in payload.get("segments", []) or []
        if isinstance(item, dict)
    )
    styles: list[CopyStyle] = []
    for item in payload.get("styles", []) or []:
        if not isinstance(item, dict):
            continue
        dense = item.get("selling_point_dense_range")
        dense_range: tuple[float, float] | None = None
        if isinstance(dense, (list, tuple)) and len(dense) >= 2:
            dense_range = (float(dense[0]), float(dense[1]))
        styles.append(
            CopyStyle(
                style_index=int(item.get("style_index", 0)),
                start=float(item.get("start", 0.0)),
                end=float(item.get("end", 0.0)),
                fabric_term=str(item.get("fabric_term", "")),
                color_and_style=str(item.get("color_and_style", "")),
                dense_range=dense_range,
            )
        )
    return CopyAnalysis(
        segments=segments,
        styles=tuple(styles),
        language=_analysis_language(payload),
    )


def _analysis_language(payload: Mapping[str, Any]) -> str:
    """从 ``_source`` / ``_meta`` 里找语言标记（ADR-016 决策 3b 第 2 级）。

    ⚠️ **实测 20261207 没有这个字段** —— 该级判据在当前数据上是空的，
    兜底走 config。**不猜**（ADR-016 决策 3b）。
    """
    for key in ("_source", "_meta", "meta"):
        block = payload.get(key)
        if not isinstance(block, dict):
            continue
        for field_name in ("language", "lang", "vo_language", "voice_language"):
            value = block.get(field_name)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def resolve_language(
    *,
    smartedit_lang: str = "",
    analysis_language: str = "",
    config_language: str = "auto",
    transcript_language: str = "",
) -> tuple[str, str]:
    """判定文案语言（ADR-016 决策 3b）。

    判定链自上而下，取第一个可得：

    | 顺序 | 来源 | 为什么可信 |
    |---|---|---|
    | 1 | ``smartedit_lang`` | 台账/配置里的 ``smartedit lang`` 参数 |
    | 2 | ``analysis_language`` | ``analysis._source`` 的原始转写语言标记 |
    | 3 | ``transcript_language`` | **转写文本本身**：``segments[].summary`` 含中文字符 ⇒ zh，否则 en |
    | 4 | ``config_language`` | config 显式值（``auto`` 视为没给） |

    **第 3 级为什么可信**：``subtitle`` 契约明写**不翻译**（ADR-012 决策 3 /
    RES-003 §1）⇒ **字幕语言 = 口播语言**；而 ``summary`` 就是口播的转写。
    ⇒ 转写是中文 ⇒ 口播是中文。

    ⚠️ **四级都落空 ⇒ 抛异常停该款**（ADR-016 决策 3b：「判不出来就停该款并报
    「VO 语言无法确定」，**不猜**」）。**没有兜底语言** —— 猜错语言等于整条文案重做。

    :return: ``(语言代码, 来源标识)``
    :raises CopyError: 四级全落空
    """
    if smartedit_lang.strip():
        return smartedit_lang.strip(), "smartedit_lang"
    if analysis_language.strip():
        return analysis_language.strip(), "analysis_source"
    if transcript_language.strip():
        return transcript_language.strip(), "transcript"
    if config_language.strip() and config_language.strip().lower() != "auto":
        return config_language.strip(), "config"
    raise CopyError(
        "VO 语言无法确定（判定链四级全落空：smartedit lang → analysis._source → "
        "转写文本 → config 显式值）。**不猜** —— 请在 config.toml 的 "
        "[steps.copy].language 显式指定，或补上转写语言标记。"
    )


def detect_transcript_language(analysis: CopyAnalysis) -> str:
    """从**转写文本本身**判定口播语言（第 3 级）。

    ``segments[].summary`` 是口播的转写 —— 含中文字符 ⇒ ``zh``，
    否则 ``en``。

    ⚠️ **只看非闲聊段优先** —— 闲聊段（如「欢迎新观众」）常是中英混杂的
    模板话，用它判定会不稳。判定顺序：先看「衣服讲解 / 知识讲解」段
    （主播讲产品时的语言 = 真正的口播语言），全都没有再看全部段。

    :return: ``"zh"`` / ``"en"``；**判不出返回空串**（不是默认英文）
    """
    cjk = re.compile(r"[\u4e00-\u9fff]")

    content = tuple(fact for fact in analysis.segments if fact.category and not fact.is_chat)
    for pool in (content, analysis.segments):
        if not pool:
            continue
        zh = sum(1 for fact in pool if cjk.search(fact.summary))
        if zh * 2 >= len(pool):
            return "zh"
        if zh == 0:
            return "en"
    return ""


# ══════════════════════════════════════════════════════════════════════════
# 生成
# ══════════════════════════════════════════════════════════════════════════


def make_minimax_client(
    model_id: str = "MiniMax-M4",
    *,
    max_tokens: int = 8000,
    reasoning_effort: str | None = None,
) -> CopyClient:
    """造一个复用 ``match.call_llm`` 的客户端（**不新增依赖**，ADR-016 决策 3）。

    :param model_id: 模型 ID
    :param max_tokens: 输出 token 上限。⚠️ **必须实测不截断的最小值** ——
        ADR-007 教训：拍低了 reasoning 撞上限、content 返回空
    :param reasoning_effort: 思考档位（``low`` / ``medium`` / ``high`` /
        ``xhigh`` / ``max``）。``None`` = 不传 = 服务端默认（max）。
        ⚠️ **降耗主杠杆**（RES-019 实测：M4 low 的 completion_tokens 269 vs
        max 363，约省 26%）

    :return: 客户端，签名 ``(prompt) -> 文本``（1.0 用法）

    ⚠️ **429 单独识别** —— 限流要退避，不能当成内容错误立刻重试。
    实测（RES-018）：一次跑 41 个子片段，跑到第 16 个开始连吃 429
    （MiniMax Token Plan 用量上限），立即重试只是再吃更多 429。
    """
    from liveclip.match import MatchError, call_llm

    def _client(prompt: str) -> str:
        try:
            return call_llm(
                [{"type": "text", "text": prompt}],
                model_id=model_id,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            )
        except MatchError as exc:
            if "429" in str(exc):
                raise RateLimitError(str(exc)) from exc
            raise

    return _client


def make_usage_client(
    model_id: str = "MiniMax-M4",
    *,
    max_tokens: int = 8000,
    reasoning_effort: str | None = None,
) -> UsageClient:
    """造一个**带 usage** 的客户端（2.0 用，**不新增依赖**）。

    :param model_id: 模型 ID。可换轻模型（降耗杠杆之一）
    :param max_tokens: 输出 token 上限。⚠️ **必须实测不截断的最小值** ——
        ADR-007 教训：拍低了 reasoning 撞上限、content 返回空。
        文案是结构化输出（title + desc + hashtags），不需要 8000 的分析余量
    :param reasoning_effort: 思考档位。``None`` = 不传 = 服务端默认（max）。
        ⚠️ **降耗主杠杆**（RES-019）

    :return: 客户端，签名 ``(prompt) -> (文本, usage)``

    ⚠️ **429 单独识别** —— 限流要退避，不能当成内容错误立刻重试。
    """
    from liveclip.match import MatchError, call_llm_with_usage

    def _client(prompt: str) -> tuple[str, LLMUsage]:
        try:
            return call_llm_with_usage(
                [{"type": "text", "text": prompt}],
                model_id=model_id,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            )
        except MatchError as exc:
            if "429" in str(exc):
                raise RateLimitError(str(exc)) from exc
            raise

    return _client


def generate(
    item: StyleCopyInput,
    client: CopyClient,
    *,
    language: str = "en",
    retry: int = 1,
    title_max_chars: int = 40,
    hashtag_base: Sequence[str] = (),
    hashtag_extra_languages: Sequence[str] = (),
) -> CopyItem:
    """生成一条文案。

    **只读操作允许重试 1 次**（spec §3.4）—— 写操作零自动重试，文案生成是读操作。

    ⚠️ **hashtag 固定格本地拼**（ADR-017 回填）—— 模型只产出「视频特有词」
    1 个，固定格在这里拼上 ⇒ **对外的 ``hashtags`` 仍是最终列表**。

    :raises CopyError: 调用失败 / 输出始终无法解析 / 特有词不合规
    """
    prompt = build_prompt(
        item,
        language=language,
        title_max_chars=title_max_chars,
        hashtag_base=hashtag_base,
        hashtag_extra_languages=hashtag_extra_languages,
    )

    last_error = ""
    for _attempt in range(retry + 1):
        try:
            raw = client(prompt)
        except Exception as exc:
            last_error = f"调用失败：{exc}"
            continue
        try:
            parsed = _parse_copy_response(raw, item.style_index)
        except CopyError as exc:
            last_error = str(exc)
            continue
        ok, why = check_specific_tag(parsed.specific_tag, hashtag_base)
        if not ok:
            last_error = f"特有词不合规：{why}"
            continue
        return replace(
            parsed,
            hashtags=merge_hashtags(parsed.specific_tag, hashtag_base),
        )

    raise CopyError(f"文案生成失败（已重试 {retry} 次）：{last_error}")


def _parse_copy_response(raw: str, style_index: int) -> CopyItem:
    """解析模型输出 → :class:`CopyItem`。

    :raises CopyError: 输出不是 JSON 数组 / 找不到本款 / 字段结构不对
    """
    payload = _extract_json_array(raw)
    if payload is None:
        raise CopyError(f"模型输出无法解析为 JSON 数组：{raw[:200]}")

    entry: dict[str, Any] | None = None
    for row in payload:
        if not isinstance(row, dict):
            continue
        if int(row.get("style_index", -1)) == style_index:
            entry = row
            break
    if entry is None and len(payload) == 1 and isinstance(payload[0], dict):
        entry = payload[0]
    if entry is None:
        raise CopyError(f"模型输出里没有款式序号 {style_index}")

    basis: list[BasisRef] = []
    for row in entry.get("basis", []) or []:
        if not isinstance(row, dict):
            continue
        basis.append(
            BasisRef(
                start=float(row.get("start", 0.0) or 0.0),
                end=float(row.get("end", 0.0) or 0.0),
                claim=str(row.get("claim", "") or ""),
            )
        )

    # ⚠️ **只读「视频特有词」**（ADR-017 回填）—— 固定格本地拼，不读模型的
    # hashtags 数组（LLM 只填最后一格）。
    specific_tag = str(entry.get("specific_tag", "") or "").strip()
    if not specific_tag:
        # ⚠️ **兼容兜底**：模型仍按旧 schema 返回 ``hashtags`` 数组时，
        # 取**第一个**当特有词。
        legacy = entry.get("hashtags", []) or []
        if isinstance(legacy, str):
            legacy = [legacy]
        for candidate in legacy:
            token = str(candidate).strip().lstrip("#")
            if token:
                specific_tag = token
                break

    return CopyItem(
        style_index=int(entry.get("style_index", style_index)),
        title=str(entry.get("title", "") or "").strip(),
        description=str(entry.get("description", "") or "").strip(),
        hashtags=(),  # ⬇ 由调用方 merge_hashtags() 本地拼
        specific_tag=specific_tag,
        basis=tuple(basis),
        # ⚠️ **risk_flags 只用本地词表的结果** —— 模型的自我标注不可靠
        # （它可能把合法的「寓意」标成风险）。本地词表是确定性判据。
        risk_flags=(),
    )


def _extract_json_array(raw: str) -> list[Any] | None:
    """从模型输出里抠出 JSON 数组（容忍 ```json 包裹）。"""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, list) else None


# ══════════════════════════════════════════════════════════════════════════
# 校验（ADR-016 决策 4）
# ══════════════════════════════════════════════════════════════════════════


def validate(
    item: CopyItem,
    style_range: tuple[float, float],
    *,
    title_max_chars: int = 40,
    hashtag_base: Sequence[str] = (),
    tolerance: float = 0.5,
) -> tuple[bool, str]:
    """机械校验一条文案。

    判据（ADR-016 决策 4 的表 + ADR-017 回填）：

    | 校验 | 不通过 |
    |---|---|
    | ``basis`` 非空，且每条 ``start/end`` 落在该款区间内 | 判失败 |
    | ``title`` 非空、长度 ≤ 上限 | 判失败 |
    | ``specific_tag`` 不带 ``#``/空格、不与固定格重复、≤5 字 | 判失败 |
    | ``hashtags`` = 固定格 +（特有词）—— **数量必须对得上** | 判失败 |
    | ``hashtags`` 各项无 ``#`` 前缀、无空格 | 判失败 |

    :param style_range: 该款的时间区间 ``(起, 止)``（全场绝对秒）
    :param hashtag_base: 账号级固定格（数量对账用）
    :return: ``(是否通过, 失败原因)``；通过时原因为空串
    """
    low, high = style_range

    if not item.basis:
        return False, "basis 为空（每条主张必须有依据）"

    for basis in item.basis:
        if basis.end <= basis.start:
            return False, f"basis 时间非法（{basis.start}-{basis.end}）"
        if basis.start < low - tolerance or basis.end > high + tolerance:
            return False, (
                f"basis 时间 {basis.start:.0f}-{basis.end:.0f}s 不在款式区间 "
                f"{low:.0f}-{high:.0f}s 内"
            )
        if not basis.claim.strip():
            return False, f"basis 缺 claim（{basis.start:.0f}-{basis.end:.0f}s）"

    if not item.title.strip():
        return False, "title 为空"
    if len(item.title) > title_max_chars:
        return False, f"title 超过 {title_max_chars} 字符（实际 {len(item.title)}）"

    ok, why = check_specific_tag(item.specific_tag, hashtag_base)
    if not ok:
        return False, why
    expected = len(hashtag_base) + (1 if item.specific_tag.strip() else 0)
    if len(item.hashtags) != expected:
        return False, (
            f"hashtags 数量 {len(item.hashtags)} ≠ 固定格 {len(hashtag_base)}"
            f" + 特有词 {1 if item.specific_tag.strip() else 0}（ADR-017 回填）"
        )
    for tag in item.hashtags:
        if tag.startswith("#"):
            return False, f"hashtag 不能带 # 前缀：{tag}"
        if any(ch.isspace() for ch in tag):
            return False, f"hashtag 不能含空格：{tag}"

    return True, ""


# ══════════════════════════════════════════════════════════════════════════
# 编排
# ══════════════════════════════════════════════════════════════════════════


def run_copy(
    ws: Workspace,
    cfg: CopyConfig,
    report: ReportWriter,
    *,
    session_id: str = "",
    smartedit_lang: str = "",
    client: CopyClient | None = None,
    dry_run: bool = False,
    hashtag_base: Sequence[str] = (),
) -> StepOutcome:
    """跑一遍文案生成（环节 2.6）。

    :param ws: 落盘根
    :param cfg: 本步骤配置
    :param report: 报告写入器
    :param session_id: 场次 ID。空则用 ``ws.session_id``（**场次已显式**，不再目录推断）
    :param smartedit_lang: ``smartedit`` 的 ``lang`` 参数（判定链第 1 级）
    :param client: LLM 客户端。None ⇒ 用 MiniMax 既有客户端
    :param dry_run: True 时**不调 LLM、不落盘**，只打印将要生成什么
    :param hashtag_base: **账号级 hashtag 固定格**（ADR-017 回填）——
        本地拼进最终 ``hashtags``，**不经 LLM**
    """
    session = session_id or ws.session_id
    seg_dir = ws.segments
    analysis_path = seg_dir / "analysis.json"
    preselect_path = seg_dir / "preselect.json"

    if not analysis_path.exists():
        raise HardFailure(f"缺少内容分析 {analysis_path}。请先跑 chat 分析（环节 2.2，0 豆）")
    if not preselect_path.exists():
        raise HardFailure(
            f"缺少入选清单 {preselect_path}。"
            "请先跑 run_preselect（环节 2.5）—— 先选后写，只为入选款生成"
        )

    try:
        analysis = load_copy_analysis(analysis_path)
    except CopyError as exc:
        raise HardFailure(str(exc)) from exc

    selected = _selected_style_indexes(preselect_path)
    if not selected:
        raise HardFailure(f"{preselect_path} 里没有入选款 —— 无需生成文案")

    try:
        language, language_source = resolve_language(
            smartedit_lang=smartedit_lang,
            analysis_language=analysis.language,
            config_language=cfg.language,
            transcript_language=detect_transcript_language(analysis),
        )
    except CopyError as exc:
        # ⚠️ **判不出语言 ⇒ 停该款，不猜**（ADR-016 决策 3b）。
        # 这是**整场级**的停 —— 语言是场次属性，不是款属性。
        raise HardFailure(str(exc)) from exc
    report.warning(
        "copy",
        session,
        f"文案语言 = {language}（判定来源：{language_source}）",
        language=language,
        language_source=language_source,
    )

    # ── 画面描述的权威来源 = match 的 video_description（ADR-043 决策 1）──
    # ⚠️ **match 没跑 / manual 档 ⇒ 全部为空** ⇒ 决策 3 兜底（只写面料+卖点）。
    # ⚠️ **绝不退回 chat 的 color_and_style**（张冠李戴，比没有更糟）。
    visual_descriptions = _load_visual_descriptions_for_session(ws, analysis.styles)
    usable = sum(1 for text in visual_descriptions.values() if text.strip())
    report.warning(
        "copy",
        session,
        (
            f"画面描述来源 = match video_description"
            f"（{usable}/{len(visual_descriptions)} 组有描述）"
            if visual_descriptions
            else "画面描述来源 = match video_description（**无 match 结果 ⇒ 降级为只写面料+卖点**）"
        ),
        visual_description_groups=len(visual_descriptions),
        visual_description_usable=usable,
    )

    payloads = build_payloads(
        analysis,
        analysis.styles,
        selected,
        visual_descriptions=visual_descriptions,
    )
    if not payloads:
        raise HardFailure(f"入选款 {selected} 在 {analysis_path.name} 里找不到对应款式")

    if dry_run:
        # ⚠️ **dry-run 预览画面描述来源**（ADR-043 验证方式）——
        # 每款打印「来源 = video_description，值 = X」或「空 → 降级」。
        print("\n═══ 画面描述预览（ADR-043 · 权威来源 = match video_description）═══")
        for draft in payloads:
            description = draft.visual_description.strip()
            if description:
                print(
                    f"  款 {draft.style_index:>2} ｜ 画面描述来源 = video_description，值 = {description}"
                )
            else:
                print(
                    f"  款 {draft.style_index:>2} ｜ video_description 空 → 降级为只写 "
                    f"fabric_term + 卖点（面料：{draft.fabric_term or '（无）'}）"
                )
        print("═══ 预览结束 ═══\n")
        for draft in payloads:
            print(
                f"[dry-run] 款式 {draft.style_index} ｜ {draft.fabric_term} ｜ "
                f"{len(draft.facts)} 条素材"
            )
        return StepOutcome(
            status="ok",
            exit_code=0,
            message=f"（dry-run）{len(payloads)} 款待生成，语言 {language}",
        )

    llm = client or make_minimax_client(cfg.model)

    items: list[CopyItem] = []
    failed = 0
    for draft in payloads:
        try:
            generated = generate(
                draft,
                llm,
                language=language,
                retry=cfg.max_retry,
                title_max_chars=cfg.title_max_chars,
                hashtag_base=hashtag_base,
                hashtag_extra_languages=cfg.hashtag_extra_languages,
            )
        except CopyError as exc:
            failed += 1
            report.local_failure("copy", f"style_{draft.style_index}", f"文案生成失败：{exc}")
            continue

        ok, reason = validate(
            generated,
            (draft.style_start, draft.style_end),
            title_max_chars=cfg.title_max_chars,
            hashtag_base=hashtag_base,
        )
        if not ok:
            failed += 1
            report.local_failure(
                "copy",
                f"style_{draft.style_index}",
                f"文案校验不通过：{reason}",
            )
            continue

        flags = scan_risk(
            f"{generated.title}\n{generated.description}\n{' '.join(generated.hashtags)}"
        )
        # ⚠️ **封面禁词只查 title**（ADR-016 决策 8 / STD-005 §4.5）——
        # 与 scan_risk 的结果**叠加**（两者独立判断）。
        flags = merge_cover_flags(generated.title, default_cover_forbidden(), flags)
        if flags:
            report.warning(
                "copy",
                f"style_{draft.style_index}",
                f"合规词表命中 {len(flags)} 项（**只标注，不改写**）：{'、'.join(flags)}",
                risk_flags=list(flags),
            )

        items.append(
            CopyItem(
                style_index=generated.style_index,
                title=generated.title,
                description=generated.description,
                hashtags=generated.hashtags,
                basis=generated.basis,
                risk_flags=flags,
            )
        )

    # ── 本地回绑款号（ADR-016 决策 5：模型不接触款号）───────────────────
    # 款号从**台账**取（台账 key = 场次ID@款起始时间戳，款号在 ``sku`` 字段）。
    # 台账里没有 ⇒ 留空（匹配未落地是已知状态，**不编造**）。
    ledger_skus = _ledger_skus(ws.ledger / "edited.json")
    key_by_index = _ledger_key_by_index(preselect_path)
    bound: list[CopyItem] = []
    for item in items:
        sku = ledger_skus.get(key_by_index.get(item.style_index, ""), "")
        bound.append(
            CopyItem(
                style_index=item.style_index,
                title=item.title,
                description=item.description,
                hashtags=item.hashtags,
                basis=item.basis,
                risk_flags=item.risk_flags,
                style_code=sku,
            )
        )

    out_path = seg_dir / "copy.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps([item.to_dict() for item in bound], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    for item in bound:
        report.success(
            "copy",
            f"style_{item.style_index}",
            f"文案已生成（title {len(item.title)} 字符，hashtags {len(item.hashtags)} 个）",
            style_code=item.style_code,
            basis_count=len(item.basis),
            risk_flags=list(item.risk_flags),
        )

    return StepOutcome(
        status="warn" if failed else "ok",
        exit_code=0,
        artifacts=(out_path,),
        message=f"文案 {len(bound)} 款写入 {out_path}（失败 {failed} 款）",
    )


def load_copy_index(path: Path) -> dict[str, CopyItem]:
    """读 ``copy.json`` → ``{款号或款式序号: 文案}``。

    **供 ``package.py`` 取文案用**（ADR-016 决策 2：``package.py`` 按
    ``style_index`` / 款号取文案写进元数据）。

    :return: 双索引 —— 键是款号（无款号则空串）与款式序号（``str``）。
        取不到返回空字典（**不是错误** —— 文案缺失只是留空 + 警告）
    """
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, list):
        return {}

    out: dict[str, CopyItem] = {}
    for row in payload:
        if not isinstance(row, dict):
            continue
        basis = tuple(
            BasisRef(
                start=float(b.get("start", 0.0) or 0.0),
                end=float(b.get("end", 0.0) or 0.0),
                claim=str(b.get("claim", "") or ""),
            )
            for b in row.get("basis", []) or []
            if isinstance(b, dict)
        )
        raw_hashtags = row.get("hashtags", []) or []
        if isinstance(raw_hashtags, str):
            raw_hashtags = [raw_hashtags]
        item = CopyItem(
            style_index=int(row.get("style_index", 0) or 0),
            title=str(row.get("title", "") or ""),
            description=str(row.get("description", "") or ""),
            hashtags=tuple(str(t) for t in raw_hashtags),
            # ⚠️ **特有词要单独带出来**（ADR-017）—— 固定 5 格里那 1 个
            # LLM 产的词在 ``hashtags`` 末尾，但 package 落 meta 时要能
            # **单独标出它**（``specific_tag`` 字段）⇒ 这里必须读。
            specific_tag=str(row.get("specific_tag", "") or ""),
            basis=basis,
            risk_flags=tuple(str(f) for f in row.get("risk_flags", []) or []),
            style_code=str(row.get("style_code", "") or ""),
        )
        if item.style_code:
            out[item.style_code] = item
        out[str(item.style_index)] = item
    return out


def _selected_style_indexes(preselect_path: Path) -> list[int]:
    """从入选清单取款式序号。

    ⚠️ **按时间区间匹配，不按序号** —— ``preselect.json`` 里的 ``index`` 是
    **重切段序号**（``dense.json`` 的），与 ``analysis.json`` 的
    ``style_index`` 恰好相等只是当前数据的巧合。按区间匹配才是稳的。
    """
    try:
        payload = json.loads(preselect_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HardFailure(f"入选清单读取失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise HardFailure(f"入选清单根节点必须是对象：{preselect_path}")

    out: list[int] = []
    for row in payload.get("selected", []) or []:
        if not isinstance(row, dict):
            continue
        segment = row.get("segment")
        if not isinstance(segment, dict):
            continue
        index = segment.get("index")
        if isinstance(index, int):
            out.append(index)
    return out


def _ledger_key_by_index(preselect_path: Path) -> dict[int, str]:
    """款式序号 → 台账 key（``场次ID@款起始时间戳``）。

    ⚠️ **按时间区间匹配，不按序号** —— ``preselect.json`` 里的 ``index`` 是
    **重切段序号**（``dense.json`` 的），与 ``analysis.json`` 的
    ``style_index`` 恰好相等只是当前数据的巧合。按区间匹配才是稳的。
    """
    try:
        payload = json.loads(preselect_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}

    out: dict[int, str] = {}
    for row in payload.get("selected", []) or []:
        if not isinstance(row, dict):
            continue
        segment = row.get("segment")
        if not isinstance(segment, dict):
            continue
        index = segment.get("index")
        key = segment.get("ledger_key")
        if isinstance(index, int) and isinstance(key, str) and key:
            out[index] = key
    return out


def _load_visual_descriptions_for_session(
    ws: Workspace,
    styles: Sequence[CopyStyle],
) -> dict[int, str]:
    """读 match 的画面描述 → ``{款序号: 画面描述}``（1.0 链路按**时间区间**对齐）。

    ⚠️ **1.0 必须按时间对齐**（ADR-043 决策 2 的实现要点）：1.0 的
    ``style_index`` 来自 ``analysis.json`` 的款序号（chat 分析产出），
    而 match 的 ``group_id`` 来自选片打分产物的组号 —— **两套编号不同源**，
    按序号对齐就是张冠李戴（正是本 ADR 要根治的病）。

    ⚠️ **match 没跑 ⇒ 返回空 dict** ⇒ 决策 3 兜底（只写面料 + 卖点）。
    """
    recut_dir = ws.recut
    descriptions = load_visual_descriptions(recut_dir / MATCH_RESULT_REL)
    if not descriptions:
        return {}
    group_ranges = load_group_ranges(recut_dir)
    if not group_ranges:
        return {}

    out: dict[int, str] = {}
    for style in styles:
        text = resolve_by_time(descriptions, group_ranges, style.start, style.end)
        if text:
            out[style.style_index] = text
    return out


def _ledger_skus(ledger_path: Path) -> dict[str, str]:
    """台账 → ``{台账key: 款号}``。

    ⚠️ 台账 key 是 ``场次ID@款起始时间戳``，款号在 ``sku`` 字段。
    台账里没有款号 ⇒ 不出现在映射里（**不编造款号**）。
    """
    if not ledger_path.exists():
        return {}
    try:
        payload = json.loads(ledger_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}

    out: dict[str, str] = {}
    for key, entry in payload.items():
        if not isinstance(entry, dict):
            continue
        sku = str(entry.get("sku", "") or "")
        if sku:
            out[str(key)] = sku
    return out


#: 相邻卖点组级人设 + 硬约束（2.0）。与 1.0 的差异 = 数据源 + **多卖点** + 术语正词表注入。
#:
#: ⚠️ **模板必须完全静态**（§9 L1 修缓存）：**不能出现随组变化的数字**
#: （组序号、组区间…）。写死任何随组变化的值 ⇒ 每组模板前缀不同 ⇒
#: MiniMax prompt caching 全部落空（实测模板 ~500 token 里 409 靠缓存白拿）。
#: ⇒ 组序号统一在**模板之外**的组装段给出；输出里的 ``style_index`` 固定填 0，
#: **真实组序号由代码回填**（见 :func:`parse_style_response`）。
STYLE_PROMPT_TEMPLATE = """你是跨境女装短视频的文案写手（东南亚市场，丝绸 / 宋锦 / 香云纱类目）。

【任务】
为下面这一**组**卖点（同一条口播里连续讲到的一组卖点），写一条 TikTok 短视频的**发布文案**：标题、描述、话题标签。
验收标准：这条文案要能**直接发布、不用人工再改**。

【写作原则】
1. **只写具体的产品事实，不写空泛评价**（最重要）。
   - 每条 title / description / basis.claim 都必须落在**具体卖点**上：面料成分或工艺
     （如四经绞罗、重缎香云纱、本布翻绳、法绣、皲裂工艺）、版型结构
     （如鱼尾廓形、落肩一体式、双面穿、旗袍领）、设计细节
     （花型 / 纹样 / 扣子 / 刺绣 / 压皱），或主播明确讲过的使用感受与场合。
   - **禁止**没有具体指向的泛形容词堆砌：「较好的面料」「有质感」「更显高级」
     「低调奢华」「有内涵」「很舒服」「很好看」—— 说了「好 / 舒服 / 高级」却不
     说**为什么**（什么面料 / 什么做法 / 什么结构），一律算**卖点不成立**。
   - 主播原话本身很泛（只说「好」「舒服」）时，**不编造、不拔高**：从【本组卖点】
     里挑**最具体**的那一个写，宁少勿虚。
   - 优先选**正向、对买家有吸引力**的产品差异；**不要把缺点或注意事项**
     （如「容易出褶」「要小心打理」）当作标题或主卖点。
2. **忠实、具体地转述主播原话**：
   - 每条 basis.claim 要写出该句原话里的**具体信息**（材料 / 做法 / 结构 / 效果事实），
     不得只写「主播介绍了这件衣服」「主播表示这件衣服…」这类空壳概括；
     也不得写本组卖点里没有的主张。
   - description 不要只把标题换个说法重复；要**把卖点讲清楚**：
     是什么（面料 / 版型）→ 具体设计或工艺细节 → 带来的实际差别。
   - **禁止用评价性空话充当主张**：「细节处理到位」「精选面料」「质感有所不同」
     「版型更具体」「视觉小惊喜」这类话要换成具体是什么（哪里的什么细节 / 什么成分 /
     什么工艺动作）。
3. **每条主张都必须能在【素材】里找到依据**，并写进 basis。
   basis 的 start / end 必须**直接抄【素材】每句行首的 `[起止秒]`（整句的 start / end）**，
   不许自己编；**不要抄【本组卖点】括号里的秒数**（那是卖点在句内的位置，不是整句边界）。
   只能引用**同一句**素材 —— 跨句拼接时间戳视为编造。
4. **只覆盖【本组卖点】里列出的卖点** —— 卖点词后面的括号是该卖点在原话里的
   起止秒区间，是这条卖点的依据位置。本组卖点列出的每一条，尽量各给一条对应 claim。
5. **逻辑连贯，不堆砌、不拼接**：
   - 标题写本组**最具体的一个卖点事实**，不要只写空泛评价或使用场景；标题必须
     包含具体产品信息（面料 / 工艺 / 结构 / 设计 / 版型），**不能只写使用场合**
     （如「每天上班穿这样的衣服」「拍照家长会都合适」）—— 场合只能作为辅助信息
     写在 description 里。
   - description 只围绕同一件商品 / 同一个卖点展开，按「是什么 → 具体细节 →
     实际差别」的顺序写 2–3 句通顺的话；前后句要承接，不要把互不相关的卖点词、
     形容词和场景名词硬拼在一起（如只堆「上班 / 拍照 / 家长会都合适」却不说
     衣服本身的特点）。
6. 纹样寓意**可以写**（例：「鲤鱼跃龙门」象征上进、适合考试或毕业场合），
   前提是主播本场确实讲过，且必须带 basis 引用主播原话。
   ⚠️ 寓意**不得**延伸成效果承诺：不许写改运 / 招财 / 辟邪 / 治病 / 保平安 / 转运。
7. **禁止**宗教与王室相关表述：sacred / royal / temple / blessed / holy / divine /
   王室 / 皇室 / 神圣 / 寺庙 / 佛堂。
8. **禁止**功效宣称：cooling / quick-dry / antibacterial / UPF / skincare / ice-feel /
   hypoallergenic，以及「凉感 / 速干 / 抗菌 / 防晒 / 护肤」等同义宣称。
   「透气」「凉爽」只能作为**手感描述**，不得延伸为功能承诺。
   ⚠️ 不得把手感 / 工艺事实延伸成效果承诺或身体功效（如「贴肤不刺激」「养肤」「显瘦」）。
9. **禁止夸大与绝对化用语**：only / No.1 / leading / the finest / best，以及
   「唯一 / 第一 / 顶级 / 最好 / 绝对 / 完全没有 / 完全不 / 零…」这类绝对化表述。
   （例：「完全没有不舒服的感觉」→ 改写为具体说明版型或面料哪里舒服。）
10. **禁止**无源数字：不许写透气率、抗菌率、姆米、克重等没有检测支撑的指标数字。
11. **禁止**出现款号、价格、销量、账号、供应商等业务信息。
12. **术语字面必须准确**：面料 / 工艺 / 纹样词优先**逐字取自【术语正词表】的正词**；
    主播原话 / 卖点词与正词表冲突时（原话是同音 / 近形误写），**以正词表为准，不得照抄错字**；
    正词表里没有的词才按原话写，但仍不得自造或写简称。输出前自查标题和描述里的每个术语。
13. 标题要短、要具体，不堆砌形容词。
14. **格式**：description 写成一段通顺的中文句子，**不要带 # 话题标签、不要带 emoji、不要分行**；
    话题标签由系统单独输出，你只在 `specific_tag` 字段给 1 个。

【输出前自检】
- 标题和描述里的每个卖点是否都说出了「具体是什么」（面料 / 工艺 / 结构 / 设计），
  而不是「很好 / 高级 / 有质感」这类空话？
- 每条 basis.claim 是否复述了主播原话的具体信息（而不是「主播介绍了…」）？
- 前后句是否通顺承接、围绕同一件商品？是否出现功效 / 绝对化 / 无源数字 / 业务信息？
- 术语是否都是正词表里的字面写法？basis 秒数是否从素材原样抄来？

【语言】
文案与话题标签都用**{language_label}**写。话题标签与文案同语言。

【标题长度】
不超过 {title_max_chars} 个字符。

【视频特有词】
输出 1 个话题特有词：这条视频的差异化卖点（面料差异 / 工艺 / 版型特点），
**不带 # 前缀**、**不含空格**、**不超过 5 个汉字**。提不出就输出空字符串 ""。
前几格（{hashtag_base_hint}）由本地拼（**账号级配置，不硬编码**），你**不要输出**它们。
{extra_languages_hint}

【输出】
**严格输出 JSON 数组**，不要任何解释文字、不要 Markdown 代码块：
[{{"style_index": 0, "title": "...", "description": "...",
  "specific_tag": "...",
  "basis": [{{"start": 0, "end": 0, "claim": "这条主张对应的素材原话要点"}}]}}]

（``style_index`` **固定填 0** —— 真实组序号由系统回填，不要自己编号。）
"""


# ══════════════════════════════════════════════════════════════════════════
# 2.0 相邻卖点组级（阶段 2 · 文字侧）—— 取代「子片段级」与「款级」两版
# ══════════════════════════════════════════════════════════════════════════
#
# ⚠️ **粒度两轮纠偏**：
# 1. 初版 prompt 把文案粒度写成「子片段级」（41 次调用）⇒ 撞 MiniMax 配额。
# 2. 改「款级」后，款级分组依据 ``style_boundaries`` **被数据复查证伪**
#    （既漏标又错标：款9横跨 628s 塞 13 卖点）⇒ 是**幻影**。
#
# ⇒ **最终口径 = 相邻卖点组**（prompt §3.1 / §12.1）：
#   按**话题单元**起止秒排序，**gap ≤ 50s 归一组**（宁拆不并），
#   **不再读任何款边界**。
#
# 2.0 没有 `preselect.json`（款级现成）⇒ 组从 A-2b 的 **dense 话题单元**聚类。
#
# ⚠️ **第三轮纠偏 = dense-first**（ADR-035 决策 8.1，2026-12-13）：
#   切组单位从「子片段」改成「**dense 话题单元**」——
#   ① 时长闸门加在**子片段层会被击穿**（一个子片段可能含多个 dense；
#      RES-027 实测 N=60 仍有 9–17 组超限、最长 127.8s）；
#   ② 改 dense 层后 **零超限**（N=60 ⇒ 45 组、max 59.1s）；
#   ③ 成片时长用 **unit 口径**（组内单元时长和），不是区间跨度；
#   ④ 卖点词**直接取 A-2b 的 dense.selling_points**（102/102 自带），
#      不必再从子片段的 `dense_bounds` 反推。
# ⇒ **本段重新读 `analysis_llm.json`**，但**只读 `dense_ranges`**，
#   **不读** `style_boundaries`（早已是幻影）。
#
# | 1.0 字段 | 2.0 对应 | 说明 |
# |---|---|---|
# | ``style_index``（款） | ``style_index``（组序号） | **语义已换**（落盘契约不变） |
# | ``summary``（开拍事实句） | 该组多个话题单元的 ``text_corrected`` | basis 来源 |
# | ``dense_range`` | 该组区间（话题单元并集的起止） | basis 校验区间 |
# | ``analysis._source`` 语言标记 | 转写文本本身判定 | ADR-016 决策 3b 四级链复用 |
#
# 本段全部是**纯函数**（零 IO、零网络）—— IO 与 MiniMax 调用在步骤层。


@dataclass(frozen=True, slots=True)
class AdjacentGroup:
    """一个**相邻卖点组**（gap 聚类的结果）—— 一个组 = 一条文案 = 一个发布单位。

    ⚠️ **语义已从「款组」改为「相邻卖点组」**（prompt §12.1）：款级分组依据
    ``style_boundaries`` 已证是幻影（既漏标又错标）⇒ 改按 **gap ≤ 50s** 聚类。
    ⚠️ **粒度 = dense 话题单元**（ADR-035 决策 8.1）——成员记在
    ``dense_indices``，不是 ``subclip_indices``。

    :param style_index: 组序号（本地索引，**不是款号** —— 款号走飞书图库）。
        ⚠️ 字段名沿用 ``style_index``（落盘契约不变），语义 = **组序号**
    :param segment_id: 时间主体粗切段序号
    :param group_index: 该段内的组序号
    :param start: 组区间起始秒（**全场绝对秒**）
    :param end: 组区间结束秒
    :param selling_points: 该组**多个**卖点的并集（去重，保首次出现序）
    :param subclip_indices: 归入该组的子片段序号（**子片段路径**用；
        dense 路径为空）
    :param dense_indices: 归入该组的 **dense 话题单元序号**（**dense 路径**用，
        ADR-035 决策 8.1 的成片语义单位）
    :param cross_segment: 该组是否横跨多个粗切段
    """

    style_index: int
    segment_id: int
    group_index: int
    start: float
    end: float
    selling_points: tuple[str, ...] = ()
    subclip_indices: tuple[int, ...] = ()
    dense_indices: tuple[int, ...] = ()
    cross_segment: bool = False

    @property
    def unit_count(self) -> int:
        """组内**话题单元**数（dense 路径口径）。

        ⚠️ **成片时长的计量单位是 dense 单元，不是子片段** —— 一个子片段
        可能含多个 dense（RES-027 实测 66 个子片段里 23 个含多个 dense），
        拿子片段数当「条数」会把长素材当成短素材。
        """
        if self.dense_indices:
            return len(self.dense_indices)
        return len(self.subclip_indices)


@dataclass(frozen=True, slots=True)
class OrphanGroup:
    """一个**孤组**（卖点并集不足 ``min_selling_points`` ⇒ 不产出文案 / 不出成片）。

    ⚠️ **不是「空组」** —— 空组是「有区间但没素材」（素材层的事）；
    孤组是「**卖点词太少**」⇒ 撑不起一条成片（内容层的事）。

    **判据用卖点并集数，不用 Top3 兜底抽词**（prompt §17.2 第 3 条）——
    兜底抽词是从转写文本里抓高频词，**不是真卖点** ⇒ 用它判孤组会把
    「只有 1 个真卖点」的组用 n-gram 凑成 3 个 ⇒ 判不出来。

    :param style_index: 组序号（**沿用聚类时的原始序号** —— 丢弃后不重排，
        这样落盘清单里的序号与聚类顺序对得上，人工复核能定位回原始分组）
    :param segment_id: 时间主体粗切段序号
    :param start: 组区间起始秒（全场绝对秒）
    :param end: 组区间结束秒
    :param selling_points: 该组的卖点并集（**全部**，不是 Top3）
    :param unit_count: 归入该组的**话题单元数**（dense 路径口径）
    :param reason: 丢弃原因（人可读，进报告用）
    """

    style_index: int
    segment_id: int
    start: float
    end: float
    selling_points: tuple[str, ...]
    unit_count: int
    reason: str

    def to_dict(self) -> dict[str, object]:
        """落盘形态（``orphan_groups.json`` / ``copy.json`` 的 ``orphan_groups``）。"""
        return {
            "style_index": self.style_index,
            "segment_id": self.segment_id,
            "start": self.start,
            "end": self.end,
            "selling_points": list(self.selling_points),
            "unit_count": self.unit_count,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class TermFix:
    """一次术语纠错的留痕（N-13：被改的东西必须看得见）。

    :param field: 被纠错的字段（``title`` / ``description`` / ``hashtag`` /
        ``basis[<i>].claim``）
    :param wrong: 错词
    :param right: 正词
    :param count: 出现次数
    """

    field: str
    wrong: str
    right: str
    count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "field": self.field,
            "wrong": self.wrong,
            "right": self.right,
            "count": self.count,
        }


@dataclass(frozen=True, slots=True)
class MaterialSentence:
    """一条**可外传**的口播素材（全场绝对秒）。

    :param start: 句起始秒（**全场绝对秒**）
    :param end: 句结束秒
    :param text: 句文本（**已过 glossary 校正**，见 ``transcript.text_corrected``）
    """

    start: float
    end: float
    text: str


@dataclass(frozen=True, slots=True)
class DenseSpan:
    """一个 **dense 区间**（LLM 判定的卖点密集段，**全场绝对秒**）+ 它带的卖点词。

    ⚠️ **来自 ``subclips.json`` 的 ``dense_bounds``** —— 不是 ``analysis_llm.json``
    （瘦契约后那里只有 ``dense_ranges``，不含逐 dense 的卖点词归属；
    且款级已废，dense 区间随子片段落盘即可）。
    ⚠️ **dense-first 路径不经过本类** —— 成片语义单位是 :class:`DenseUnit`
    （A-2b 的 dense_ranges 权威源 + 合并真重叠）。本类只服务**子片段路径**
    （`group_subclips_into_adjacent_groups` 及其附属解析）。

    :param start: dense 起点秒（全场绝对秒）
    :param end: dense 终点秒
    :param selling_points: 这个 dense 区间里主播讲的卖点词
    """

    start: float
    end: float
    selling_points: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DenseUnit:
    """一个 **dense 话题单元**（合并真重叠后的 dense 区间，**全场绝对秒**）。

    ⚠️ **成片语义的最小单位**（ADR-035 决策 8.1）——
    「子片段」是**物理切片单位**（防重复切），「dense 话题单元」才是**成片语义单位**。
    ⇒ **切组、时长闸门、卖点 Top3 全部作用在 dense 单元上**。

    ⚠️ **闸门加错层的代价**（RES-027 实测）——在子片段层加时长闸门，
    N=60 仍有 9–17 个组超限（最长 127.8s）⇒ 改 dense 层后 **零超限**。

    :param index: 全场单元序号（合并后重排，**0 起**）
    :param segment_id: 时间主体粗切段序号
    :param start: 起始秒（**全场绝对秒**）
    :param end: 结束秒
    :param selling_points: 该单元的卖点词**并集**（去重，保首次出现序）
    :param source_indices: 被合并进本单元的**原始 dense 序号**（全场序号）
    """

    index: int
    segment_id: int
    start: float
    end: float
    selling_points: tuple[str, ...] = ()
    source_indices: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class SubClipSpan:
    """一个续切子片段的区间与卖点词（``subclips.json`` 的一行）。

    :param index: 子片段序号（``subclips.json`` 里的 ``index``）
    :param segment_id: 来源粗切段序号
    :param start: 起始秒（**全场绝对秒**，dense 吸附后的切点）
    :param end: 结束秒
    :param selling_points: 卖点词（A-2b 从主播原话提取）
    :param segment_ids: 覆盖的粗切段序号（跨段时 >1 个）
    :param dense_spans: 该子片段覆盖的 dense 区间（**L3 的「dense 区间内」判据**）
    """

    index: int
    segment_id: int
    start: float
    end: float
    selling_points: tuple[str, ...] = ()
    segment_ids: tuple[int, ...] = ()
    dense_spans: tuple[DenseSpan, ...] = ()


@dataclass(frozen=True, slots=True)
class SellingPointRef:
    """一个卖点词在组内的定位（**Top3 卖点**用）。

    :param word: 卖点词（主播原话里的词，**照抄不发挥**）
    :param start: 该卖点所在 dense 区间的起始秒（**全场绝对秒**）
    :param end: 该卖点所在 dense 区间的结束秒
    :param weight: 权重 = 该词在组内各子片段 ``selling_points`` 里的
        **出现次数（跨子片段累加）**（prompt §12.3）
    """

    word: str
    start: float
    end: float
    weight: int = 1

    def to_dict(self) -> dict[str, object]:
        return {
            "word": self.word,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "weight": self.weight,
        }


@dataclass(frozen=True, slots=True)
class StyleMaterial:
    """一个**相邻组**的生成素材（已脱敏，可直接送 LLM）。

    ⚠️ **不含款号 / 价格 / 供应商**（ADR-016 决策 5 + spec §4.1）：
    含商业内容的句子在组装时就被整句剔除，模型**根本看不到**。

    ⚠️ **卖点只留 Top3**（prompt §12.3 / §9 L4）—— 一组卖点可能十几个
    （实测款级最密 13 个），全喂会把 input 撑爆且文案覆盖失焦。

    :param style_index: 组序号（本地索引，**不是款号**）
    :param segment_id: 时间主体粗切段序号
    :param start: 组区间起始秒
    :param end: 组区间结束秒
    :param selling_points: 该组的 **Top3 卖点词**（权重降序）
    :param point_refs: Top3 卖点各自的定位（词 + dense 区间起止 + 权重）
    :param sentences: 该组区间内、**且落在 dense 区间内**的口播素材句（L3 精简）
    """

    style_index: int
    segment_id: int
    start: float
    end: float
    selling_points: tuple[str, ...]
    sentences: tuple[MaterialSentence, ...]
    point_refs: tuple[SellingPointRef, ...] = ()


@dataclass(frozen=True, slots=True)
class StyleCopy:
    """一条款级文案。

    :param style_index: 款序号（**本地索引**，不是款号）
    :param style_code: 款号。**本地按台账绑定** —— 模型不接触款号
        （ADR-016 决策 5）
    :param segment_id: 来源粗切段序号
    :param start: 款区间起始秒（basis 校验区间）
    :param end: 款区间结束秒
    :param title: 标题。**非空是硬要求**
    :param description: 描述
    :param hashtags: **最终**话题标签（固定格 + 特有词，不带 ``#``）——
        对外接口**不变**（下游 package/cover/subcopy 零改动）
    :param specific_tag: LLM 产出的「视频特有词」（**只 1 个或空**）。
        ⚠️ **固定格不在这里** —— 固定格本地拼（ADR-017 回填）
    :param basis: 依据列表。**非空是硬要求**
    :param risk_flags: 合规命中标注（**只标注，不改写**）
    :param term_fixes: 术语纠错留痕
    """

    style_index: int
    style_code: str = ""
    segment_id: int = 0
    start: float = 0.0
    end: float = 0.0
    title: str = ""
    description: str = ""
    hashtags: tuple[str, ...] = ()
    specific_tag: str = ""
    basis: tuple[BasisRef, ...] = ()
    risk_flags: tuple[str, ...] = ()
    term_fixes: tuple[TermFix, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "style_index": self.style_index,
            "style_code": self.style_code,
            "segment_id": self.segment_id,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "title": self.title,
            "description": self.description,
            "hashtags": list(self.hashtags),
            "specific_tag": self.specific_tag,
            "basis": [b.to_dict() for b in self.basis],
            "risk_flags": list(self.risk_flags),
            "term_fixes": [f.to_dict() for f in self.term_fixes],
        }


def parse_subclip_spans(payload: Mapping[str, Any]) -> tuple[SubClipSpan, ...]:
    """从 ``subclips.json`` 的**已解析**内容取子片段区间。

    ⚠️ **同时取 ``dense_bounds``**（L3 的判据依赖它）—— 每个 dense 区间带
    自己的卖点词。⚠️ **没有** ``dense_bounds`` 时退化为「子片段自身区间当 dense」。

    :param payload: ``subclips.json`` 的根对象
    :raises CopyError: 结构不对
    """
    rows = payload.get("subclips")
    if not isinstance(rows, list):
        raise CopyError("subclips.json 缺 subclips 数组")
    out: list[SubClipSpan] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            index = int(row["index"])
            start = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise CopyError(f"subclips.json 里的子片段结构不完整：{exc}") from exc
        segment_id = int(row.get("segment_id", 0) or 0)
        raw_ids = row.get("segment_ids") or []
        segment_ids = tuple(int(x) for x in raw_ids) if isinstance(raw_ids, list) else ()
        points = row.get("selling_points") or []
        if not isinstance(points, list):
            points = []
        dense_spans = _parse_dense_spans(row.get("dense_bounds"))
        if not dense_spans:
            # ⚠️ **兜底**：没有 dense 归属时，子片段自身区间就是「dense 区间」。
            # （否则 L3 会把该子片段的素材全过滤掉 ⇒ 该组直接消失。）
            dense_spans = (
                DenseSpan(
                    start=start,
                    end=end,
                    selling_points=tuple(str(p) for p in points if str(p).strip()),
                ),
            )
        out.append(
            SubClipSpan(
                index=index,
                segment_id=segment_id,
                start=start,
                end=end,
                selling_points=tuple(str(p) for p in points if str(p).strip()),
                segment_ids=segment_ids or (segment_id,),
                dense_spans=dense_spans,
            )
        )
    return tuple(out)


def _parse_dense_spans(raw: Any) -> tuple[DenseSpan, ...]:
    """解析 ``subclips.json`` 的 ``dense_bounds``（**全场绝对秒**）。

    ⚠️ **绝对秒，不是相对段起点秒** —— ``dense_bounds[].start/end`` 已是绝对值
    （``relative_start/relative_end`` 才是相对秒）。用错会让素材区间整体偏移
    一个段起点 ⇒ 素材全被 L3 过滤掉。
    """
    if not isinstance(raw, list):
        return ()
    out: list[DenseSpan] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        try:
            start = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError):
            continue
        points = row.get("selling_points") or []
        if not isinstance(points, list):
            points = []
        out.append(
            DenseSpan(
                start=start,
                end=end,
                selling_points=tuple(str(p) for p in points if str(p).strip()),
            )
        )
    return tuple(out)


def parse_dense_units(
    payload: Mapping[str, Any],
    *,
    segment_starts: Mapping[int, float] | None = None,
) -> tuple[DenseUnit, ...]:
    """从 ``analysis_llm.json`` 的**已解析**内容取 dense 话题单元。

    ⚠️ **A-2b 的 dense 区间是「相对段起点秒」**（ADR-034 契约）——
    必须加粗切段起点换算成**全场绝对秒**，否则整场素材区间偏移。

    ⚠️ **与 ``subclips.json`` 的 ``dense_bounds`` 不同** —— 后者是子片段
    派生的、已经合并过；这里的 dense 是**权威源**（102 个话题单元，
    102/102 都自带 ``selling_points``）⇒ **卖点词不必再从子片段反推**。

    :param payload: ``analysis_llm.json`` 的根对象（``segments[]``）
    :param segment_starts: ``{段号: 段起始绝对秒}``。``None`` ⇒ 按 0 起算
    :return: 合并真重叠后的 dense 话题单元（按时间升序）
    :raises CopyError: 结构不对
    """
    rows = payload.get("segments")
    if not isinstance(rows, list):
        raise CopyError("analysis_llm.json 缺 segments 数组")
    bases = segment_starts or {}

    raw: list[tuple[int, int, float, float, tuple[str, ...]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            segment_id = int(row.get("segment_id", 0) or 0)
        except (TypeError, ValueError):
            continue
        base = float(bases.get(segment_id, 0.0) or 0.0)
        for dense in row.get("dense_ranges") or []:
            if not isinstance(dense, dict):
                continue
            try:
                rel_start = float(dense.get("start", 0.0) or 0.0)
                rel_end = float(dense.get("end", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if rel_end <= rel_start:
                continue
            points_raw = dense.get("selling_points") or []
            if isinstance(points_raw, str):
                points_raw = [points_raw]
            points = tuple(str(p).strip() for p in points_raw if str(p).strip())
            raw.append(
                (
                    len(raw),
                    segment_id,
                    base + rel_start,
                    base + rel_end,
                    points,
                )
            )

    if not raw:
        return ()
    raw.sort(key=lambda item: (item[2], item[3], item[0]))
    return merge_dense_units(raw)


def merge_dense_units(
    raw: Sequence[tuple[int, int, float, float, tuple[str, ...]]],
) -> tuple[DenseUnit, ...]:
    """合并**真重叠**的 dense 区间 ⇒ 话题单元（``(序号, 段号, 起, 止, 卖点)``）。

    ⚠️ **只合并「真重叠」（``a < prev_end``）——相接（``a == prev_end``）保持独立**。
    端点相接是两个**不同**话题单元（主播换了个说法），合并会把两段话题
    揉成一段、连带把「一个 dense 只讲一个维度」的语义打掉。

    ⚠️ **重叠必须合并** —— 同一段话被两段 dense 标注时，不合并会让同一条
    素材在组里被算两次（时长翻倍、闸门被虚高击穿）。

    :param raw: ``(原始序号, 段号, 起, 止, 卖点词)`` 序列
    :return: 合并后的 :class:`DenseUnit`（**重新编号，0 起**）
    """
    merged: list[list[Any]] = []
    for source_index, segment_id, start, end, points in raw:
        if merged and start < merged[-1][3]:
            # ⚠️ **真重叠** ⇒ 并进上一单元
            last = merged[-1]
            last[3] = max(last[3], end)
            last[4].extend(points)
            last[5].append(source_index)
            continue
        merged.append([source_index, segment_id, start, end, list(points), [source_index]])

    out: list[DenseUnit] = []
    for index, item in enumerate(merged):
        _, segment_id, start, end, points, sources = item
        seen: list[str] = []
        for word in points:
            if word not in seen:
                seen.append(word)
        out.append(
            DenseUnit(
                index=index,
                segment_id=segment_id,
                start=start,
                end=end,
                selling_points=tuple(seen),
                source_indices=tuple(sources),
            )
        )
    return tuple(out)


def group_dense_units_into_adjacent_groups(
    units: Sequence[DenseUnit],
    *,
    gap_seconds: float = 50.0,
    max_group_duration: float = 60.0,
    segment_starts: Mapping[int, float] | None = None,
) -> tuple[AdjacentGroup, ...]:
    """**dense 话题单元 → 相邻卖点组**（贪心切组，**两个约束 AND**）。

    ⚠️ **这是 dense-first 架构的切组入口**（ADR-035 决策 8.1）——
    切组读的是**话题单元**，不是子片段。子片段是物理切片单位（防重复切），
    一个子片段可能含多个 dense ⇒ 在子片段层加闸门会被击穿
    （RES-027 实测：N=60 仍有 9–17 个组超限、最长 127.8s）。

    **贪心切组，两个约束同时成立才算能放进当前组**（任一触发即封组开新组）：

    1. **相邻单元 gap ≤ ``gap_seconds``**（默认 50s）—— 切掉大闲聊间隙；
    2. **当前组成片时长 + 下一单元时长 ≤ ``max_group_duration``**（默认 60s）
       —— 成片时长硬上限。

    ⚠️ **成片时长用「unit 口径」= 组内 merged 单元的时长和**，**不是区间跨度**。
    成片是**硬切拼接**，组内单元之间的闲聊间隙**不算入**成片时长；
    用跨度会把间隙算进去 ⇒ 提前封组（实测 47 组 vs 正确的 45 组）。

    ⚠️ **单单元本身超 N 时单独成组**（不切单元）—— N=60 下本场 0 例
    （单元最长 58.0s，RES-027 §3）。

    :param units: dense 话题单元（已合并真重叠）
    :param gap_seconds: gap 阈值（秒）。**可配置**
    :param max_group_duration: 单条成片时长上限（秒）。**可配置**
        （ADR-035 决策 8.2：N=60 定档）
    :param segment_starts: ``{段号: 段起始绝对秒}`` —— 用于跨段组的「时间主体」
    :return: 相邻卖点组（按时间升序，``style_index`` 从 1 开始）
    """
    ordered = sorted(units, key=lambda u: (u.start, u.end, u.index))
    if not ordered:
        return ()

    clusters: list[list[DenseUnit]] = []
    current: list[DenseUnit] = []
    current_duration = 0.0
    previous_end = 0.0
    for unit in ordered:
        duration = unit.end - unit.start
        if current:
            gap = unit.start - previous_end
            too_long = current_duration + duration > max_group_duration
            if gap > gap_seconds or too_long:
                clusters.append(current)
                current = []
                current_duration = 0.0
        current.append(unit)
        current_duration += duration
        previous_end = unit.end
    if current:
        clusters.append(current)

    homes = _dominant_unit_segments(ordered, segment_starts)

    per_segment: dict[int, int] = {}
    groups: list[AdjacentGroup] = []
    for members in clusters:
        member_homes = [homes[unit.index] for unit in members]
        counts: dict[int, int] = {}
        for home in member_homes:
            counts[home] = counts.get(home, 0) + 1
        # ⚠️ **时间主体** = 成员数最多的段；并列取段号小的（确定性）
        segment_id = min(counts, key=lambda seg: (-counts[seg], seg))
        group_index = per_segment.get(segment_id, 0) + 1
        per_segment[segment_id] = group_index

        merged_points: list[str] = []
        for member in members:
            for point in member.selling_points:
                if point not in merged_points:
                    merged_points.append(point)

        groups.append(
            AdjacentGroup(
                style_index=len(groups) + 1,
                segment_id=segment_id,
                group_index=group_index,
                start=min(m.start for m in members),
                end=max(m.end for m in members),
                selling_points=tuple(merged_points),
                dense_indices=tuple(m.index for m in members),
                cross_segment=len(set(member_homes)) > 1,
            )
        )
    return tuple(groups)


def _dominant_unit_segments(
    units: Sequence[DenseUnit],
    segment_starts: Mapping[int, float] | None,
) -> dict[int, int]:
    """每个 dense 单元的**时间主体段**（``{单元序号: 段号}``）。

    ⚠️ **按时间中点判**（不是按单元自带的 ``segment_id``）—— 跨段单元的
    中点落在哪一段，哪一段才是主体。
    """
    out: dict[int, int] = {}
    if not segment_starts:
        for unit in units:
            out[unit.index] = unit.segment_id
        return out

    ordered_segments = sorted(segment_starts.items())
    starts = [start for _, start in ordered_segments]
    ends: dict[int, float] = {}
    for position, (segment_id, _start) in enumerate(ordered_segments):
        end = starts[position + 1] if position + 1 < len(starts) else float("inf")
        ends[segment_id] = end

    for unit in units:
        middle = (unit.start + unit.end) / 2.0
        home = unit.segment_id
        for segment_id, start in ordered_segments:
            if start <= middle < ends.get(segment_id, float("inf")):
                home = segment_id
                break
        out[unit.index] = home
    return out


def group_subclips_into_adjacent_groups(
    spans: Sequence[SubClipSpan],
    *,
    gap_seconds: float = 50.0,
    segment_starts: Mapping[int, float] | None = None,
) -> tuple[AdjacentGroup, ...]:
    """**子片段 → 相邻卖点组**（gap 聚类，**宁拆不并**）。

    做法（prompt §3.1）：
    - 按子片段起止秒**全局排序**；
    - 相邻间隔 ``gap ≤ gap_seconds`` 归一组，``gap > gap_seconds`` **断开**；
    - **不读** ``style_boundaries``（已证幻影：既漏标又错标）—— 分组只依赖
      已验证的 dense 区间 + 一个 gap 参数。

    :param spans: 子片段区间
    :param gap_seconds: gap 阈值（秒）。**可配置**（prompt §10）。
        ⚠️ **默认 50s**（prompt §17 定档）—— RES-022 曲线显示 30s 卡在新 gap
        分布中位附近（偏紧）⇒ 组被切碎（16→20 组、每条更碎）；50s 是稳健整档。
    :param segment_starts: ``{段号: 段起始绝对秒}`` —— 用于「跨粗切段的子片段
        按时间主体归属」。``None`` ⇒ 全部按 ``segment_id`` 归属
    :return: 相邻卖点组（按时间升序，``style_index`` 从 1 开始）

    ⚠️ **组可以跨粗切段**（粗切段是视频切片边界，不是款边界）——
    ``cross_segment`` 标记这种情况，``segment_id`` 取**组内时间主体**。
    """
    ordered = sorted(spans, key=lambda s: (s.start, s.end, s.index))
    if not ordered:
        return ()

    homes = _dominant_segments(ordered, segment_starts)

    clusters: list[list[SubClipSpan]] = []
    current: list[SubClipSpan] = [ordered[0]]
    for previous, span in itertools.pairwise(ordered):
        gap = span.start - previous.end
        if gap <= gap_seconds:
            current.append(span)
        else:
            clusters.append(current)
            current = [span]
    clusters.append(current)

    # 每个段内的组序号
    per_segment: dict[int, int] = {}
    groups: list[AdjacentGroup] = []
    for members in clusters:
        member_homes = [homes[span.index] for span in members]
        counts: dict[int, int] = {}
        for home in member_homes:
            counts[home] = counts.get(home, 0) + 1
        # ⚠️ **时间主体** = 成员数最多的段；并列取段号小的（确定性）
        segment_id = min(counts, key=lambda seg: (-counts[seg], seg))
        group_index = per_segment.get(segment_id, 0) + 1
        per_segment[segment_id] = group_index

        merged_points: list[str] = []
        for member in members:
            for point in member.selling_points:
                if point not in merged_points:
                    merged_points.append(point)

        groups.append(
            AdjacentGroup(
                style_index=len(groups) + 1,
                segment_id=segment_id,
                group_index=group_index,
                start=min(m.start for m in members),
                end=max(m.end for m in members),
                selling_points=tuple(merged_points),
                subclip_indices=tuple(m.index for m in members),
                cross_segment=len(set(member_homes)) > 1,
            )
        )
    return tuple(groups)


def split_orphan_groups(
    groups: Sequence[AdjacentGroup],
    *,
    min_selling_points: int = 3,
) -> tuple[tuple[AdjacentGroup, ...], tuple[OrphanGroup, ...]]:
    """把相邻组分成「可出成片的组」与「孤组」（prompt §17.2 第 3 条）。

    **判据 = ``len(group.selling_points) < min_selling_points``**
    ⚠️ **用卖点并集数，不依赖 :func:`select_top_selling_points` 的兜底抽词**
    —— 兜底抽词从转写文本抓 n-gram 高频词，**不是真卖点**；拿它判孤组会把
    「只有 1 个真卖点」的组凑成 3 个 ⇒ 判不出来（这正是本条要治的病）。

    :param groups: 聚类结果
    :param min_selling_points: 卖点并集数下限（``< 本值`` ⇒ 孤组）。
        默认 3 = Top-N 的默认值 ⇒ 语义是「凑不满一条 Top3 文案」
    :return: ``(保留的组, 孤组清单)`` —— 两边都按原顺序，**序号不重排**

    ⚠️ **保留组的 ``style_index`` 保持聚类时的原始序号**（不重新编号）——
    落盘清单里能定位回原始分组，人工复核不用反推。
    """
    kept: list[AdjacentGroup] = []
    orphans: list[OrphanGroup] = []
    for group in groups:
        if len(group.selling_points) < min_selling_points:
            orphans.append(
                OrphanGroup(
                    style_index=group.style_index,
                    segment_id=group.segment_id,
                    start=group.start,
                    end=group.end,
                    selling_points=tuple(group.selling_points),
                    unit_count=group.unit_count,
                    reason=(
                        f"卖点并集仅 {len(group.selling_points)} 个"
                        f"（< {min_selling_points}）⇒ 撑不起一条文案，不出成片"
                    ),
                )
            )
            continue
        kept.append(group)
    return tuple(kept), tuple(orphans)


def _dominant_segments(
    spans: Sequence[SubClipSpan],
    segment_starts: Mapping[int, float] | None,
) -> dict[int, int]:
    """每个子片段的**时间主体段**（``{子片段序号: 段号}``）。

    ⚠️ **按时间中点判**（不是按 ``segment_ids[0]``）—— 跨段子片段的中点落在
    哪一段，就算哪一段的（prompt §3.1「跨粗切段的子片段按时间主体归属」）。
    """
    if not segment_starts:
        return {span.index: span.segment_id for span in spans}

    ordered = sorted(segment_starts.items())
    segment_ends: dict[int, float] = {}
    for position, (segment_id, _start) in enumerate(ordered):
        segment_ends[segment_id] = (
            ordered[position + 1][1] if position + 1 < len(ordered) else float("inf")
        )

    out: dict[int, int] = {}
    for span in spans:
        middle = (span.start + span.end) / 2.0
        home: int | None = None
        for segment_id in span.segment_ids or (span.segment_id,):
            if segment_starts.get(segment_id, 0.0) <= middle < segment_ends.get(segment_id, 0.0):
                home = segment_id
                break
        if home is None:
            home = span.segment_ids[0] if span.segment_ids else span.segment_id
        out[span.index] = home
    return out


def parse_transcript_sentences(payload: Mapping[str, Any]) -> tuple[MaterialSentence, ...]:
    """从 ``transcript.json`` 的**已解析**内容取逐句转写。

    **用 ``text_corrected``**（已过 glossary 词表层校正）⇒ 送进 LLM 的素材
    本身就是正词，模型抄错的机会少一层。

    :raises CopyError: 结构不对
    """
    rows = payload.get("sentences")
    if not isinstance(rows, list):
        raise CopyError("transcript.json 缺 sentences 数组")
    out: list[MaterialSentence] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text_corrected") or row.get("text") or "").strip()
        if not text:
            continue
        try:
            start = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise CopyError(f"transcript.json 里的句子结构不完整：{exc}") from exc
        out.append(MaterialSentence(start=start, end=end, text=text))
    return tuple(out)


def select_top_selling_points(
    units: Sequence[DenseUnit],
    group: AdjacentGroup,
    *,
    top_n: int = 3,
    fallback_sentences: Sequence[MaterialSentence] = (),
) -> tuple[SellingPointRef, ...]:
    """组内 **Top3 卖点**（prompt §12.3 口径 / §9 L4 降耗杠杆）。

    ⚠️ **dense-first**（ADR-035 决策 8.1）—— 成员是 **dense 话题单元**，
    不是子片段。**文案组与素材组必须同一粒度** ⇒ 切组改了、这里不改，
    模型拿到的卖点就落不到成片区间上（prompt §25.2 第 5 条）。

    口径（**照此实现，不回来问**）：
    - 权重 = 卖点词在组内**各话题单元** ``selling_points`` 里的**出现次数**
      （跨单元累加）；
    - 按权重**降序**取前 ``top_n``（默认 3）；
    - **并列按首现时间先后**（先讲到的排前面）；
    - **按 dense 去重**（prompt §19.1 决策 2 / ADR-016 决策 2 修订）：
      每个话题单元最多贡献 1 个卖点词（取该单元词频最高的）——
      当前词命中的单元位置若与**任一已选词**占用的单元重叠 ⇒ 跳过；
    - **宁缺毋滥**：去重后不足 ``top_n`` ⇒ 就取不足的数（组只有一个单元
      ⇒ Top3 退化成 Top1），**不用同单元的词补足**；
    - 组内**无任何卖点词**（单元全空）⇒ 从该组转写文本抽 ``top_n`` 个
      **高频词**兜底（:func:`_fallback_top_terms`）。

    :param units: 全部 dense 话题单元（用 ``group.dense_indices`` 找组成员）
    :param group: 目标相邻组
    :param top_n: 取前几个。**可配置**（prompt §10）
    :param fallback_sentences: 组内转写句（兜底抽词用）
    :return: Top3 卖点（权重降序）；**空元组** = 无卖点且无兜底

    ⚠️ **定位区间取自话题单元**（不是子片段区间）—— 卖点词的依据位置是
    dense 区间，模型 basis 要引用这里给的起止秒。
    """
    members = [unit for unit in units if unit.index in set(group.dense_indices)]
    members.sort(key=lambda u: (u.start, u.index))

    # ── 权重：跨话题单元累加出现次数 ───────────────────────────────
    # ⚠️ **禁传词直接剔除**（spec §4.1）—— 卖点词是「模型照抄的原话」，
    # 「源头工厂」「供应商」这类词进了卖点列表 ⇒ 模型会直接写进文案
    # ⇒ 违反「禁外传价格/供应商」。**在词层拦住，不靠 prompt 说别写**。
    # ⚠️ **只拦隐私红线词**（`_FACT_FORBIDDEN_PATTERNS`）—— 营销调性词
    # （供应链/爆款/姆米…）**视频能讲**，不拦（ADR-016 决策 8）。
    weights: dict[str, int] = {}
    first_seen: dict[str, float] = {}
    for member in members:
        for word in member.selling_points:
            text = word.strip()
            if not text or not _fact_is_exposable(text):
                continue
            weights[text] = weights.get(text, 0) + 1
            if text not in first_seen:
                first_seen[text] = member.start

    # ── 定位：每个词命中的**话题单元**（列表 + 并集起止）────────────
    # ⚠️ **单元列表是去重口径的依据**（prompt §19.1 决策 2）——
    # 只存并集起止没法判「是否同一单元」，必须逐单元记。
    dense_hits: dict[str, list[tuple[float, float]]] = {}
    locations: dict[str, tuple[float, float]] = {}
    for member in members:
        span = (member.start, member.end)
        for word in member.selling_points:
            text = word.strip()
            if not text:
                continue
            hits = dense_hits.setdefault(text, [])
            if span not in hits:
                hits.append(span)
            start, end = locations.get(text, span)
            locations[text] = (min(start, member.start), max(end, member.end))

    ranked = sorted(weights, key=lambda w: (-weights[w], first_seen.get(w, 0.0)))

    # ── 按 dense 去重选 Top-N（prompt §19.1 决策 2）─────────────────
    # 每个 dense 区间最多贡献 1 个卖点词（该区间词频最高的那个）。
    # **宁缺毋滥**：不足 top_n 就取不足的数，**不用同 dense 的词补足**。
    limit = max(top_n, 0)
    occupied: list[tuple[float, float]] = []
    refs: list[SellingPointRef] = []
    for word in ranked:
        if len(refs) >= limit:
            break
        hits = dense_hits.get(word, [])
        if hits:
            # 与任一已选词占用的 dense 重叠 ⇒ 跳过（同 dense 只留词频高的）
            if any(_spans_overlap(hit, other) for hit in hits for other in occupied):
                continue
            occupied.extend(hits)
            start, end = locations.get(word, (group.start, group.end))
        else:
            # ⚠️ **无 dense 归属的词**（词层有、dense 层查不到）——
            # 保守处理：占住整组区间（当作「什么都讲了」的模糊词），
            # 避免它挤掉后面有明确 dense 归属的卖点词。
            occupied.append((group.start, group.end))
            start, end = group.start, group.end
        refs.append(
            SellingPointRef(
                word=word,
                start=start,
                end=end,
                weight=weights[word],
            )
        )

    if refs:
        return tuple(refs)

    # ── 兜底：组内无任何卖点词 ⇒ 从转写文本抽高频词 ────────────────
    return _fallback_top_terms(fallback_sentences, top_n=top_n)


def _spans_overlap(a: tuple[float, float], b: tuple[float, float]) -> bool:
    """两个区间是否**重叠**（半开区间，端点相接不算重叠）。

    ⚠️ **判定「是否同一 dense」用这个口径**（prompt §19.1 决策 2）——
    端点相接（如 ``[10,20)`` 与 ``[20,30)``）算**两个** dense，
    不算重叠。
    """
    return a[0] < b[1] and b[0] < a[1]


def _fallback_top_terms(
    sentences: Sequence[MaterialSentence],
    *,
    top_n: int = 3,
) -> tuple[SellingPointRef, ...]:
    """组内**无卖点词**时的兜底：从转写文本抽高频词（prompt §12.3）。

    ⚠️ **优先用术语表正词**（STD-005 正词表 = 卖点词表）—— 命中即为
    真实卖点词，比 n-gram 可靠；不够 ``top_n`` 个才用中文 n-gram 补。

    ⚠️ n-gram 兜底是**粗口径**（无分词器）—— 只保证 prompt 里有东西可写，
    不保证词质量。真跑质量对比在配额恢复后做（§12.5「等配额」项）。
    """
    if top_n <= 0 or not sentences:
        return ()

    joined = "".join(sentence.text for sentence in sentences)
    counts: dict[str, int] = {}
    order: dict[str, int] = {}
    for word in default_glossary().canonical_words():
        hits = joined.count(word)
        if hits > 0:
            counts[word] = hits
            order[word] = joined.find(word)

    if len(counts) < top_n:
        for term in _cjk_ngrams(joined):
            if term in counts:
                continue
            counts[term] = 1
            order[term] = joined.find(term)

    ranked = sorted(counts, key=lambda w: (-counts[w], order.get(w, 0)))
    chosen = ranked[:top_n]
    if not chosen:
        return ()

    out: list[SellingPointRef] = []
    for word in chosen:
        start = min(
            (s.start for s in sentences if word in s.text),
            default=min(s.start for s in sentences),
        )
        end = max(
            (s.end for s in sentences if word in s.text),
            default=max(s.end for s in sentences),
        )
        out.append(SellingPointRef(word=word, start=start, end=end, weight=1))
    return tuple(out)


#: 兜底抽词时用的停用词（高频但无卖点价值的词）
_STOPWORDS: frozenset[str] = frozenset(
    {
        "我们",
        "你们",
        "他们",
        "这个",
        "那个",
        "就是",
        "然后",
        "所以",
        "因为",
        "可以",
        "一个",
        "今天",
        "姐妹",
        "宝宝",
        "家人",
        "喜欢",
        "真的",
        "非常",
        "大家",
        "现在",
        "已经",
        "如果",
        "或者",
        "而且",
        "这样",
        "什么",
        "怎么",
        "自己",
        "知道",
        "觉得",
    }
)


def _cjk_ngrams(text: str, *, min_len: int = 2, max_len: int = 4) -> list[str]:
    """中文 2–4 字 n-gram（**无分词器的粗口径兜底**）。

    ⚠️ **只用于卖点词全空时的兜底** —— 会切出无意义的碎片
    （「这个」「然后」），所以先用术语表正词，n-gram 只补位。
    """
    out: list[str] = []
    run = ""
    for char in text:
        if "一" <= char <= "鿿":
            run += char
            continue
        if len(run) >= min_len:
            for size in range(min_len, max_len + 1):
                for i in range(len(run) - size + 1):
                    gram = run[i : i + size]
                    if gram not in _STOPWORDS:
                        out.append(gram)
        run = ""
    if len(run) >= min_len:
        for size in range(min_len, max_len + 1):
            for i in range(len(run) - size + 1):
                gram = run[i : i + size]
                if gram not in _STOPWORDS:
                    out.append(gram)
    return out


def build_style_inputs(
    groups: Sequence[AdjacentGroup],
    sentences: Sequence[MaterialSentence],
    units: Sequence[DenseUnit] = (),
    *,
    top_n: int = 3,
) -> tuple[tuple[StyleMaterial, ...], tuple[int, ...]]:
    """组装待生成文案的**相邻组**素材（**已脱敏** + **已精简**）。

    :param groups: 相邻卖点组
    :param sentences: 全场逐句转写
    :param units: 全部 dense 话题单元（算 Top3 卖点 + L3 判据用）
    :param top_n: 每组喂几个卖点（**可配置**，prompt §10）
    :return: ``(素材列表, 无可用素材的组序号)``

    ⚠️ **只取与组区间有重叠的句** —— 素材越界，模型越容易串组。
    ⚠️ **含价格 / 成本 / 供应商的句子整句剔除**（spec §4.1 / ADR-016 决策 5）
    ⇒ 被剔除的句子不会成为 basis 的可选来源，模型无从引用它。

    ⚠️ **L3 精简（§9）**：只保留**落在 dense 区间内**的句子 —— dense 之外
    不喂。⚠️ 2.0 的素材是**转写句**（不是 1.0 的 ``category``/``summary``
    事实段）⇒ 「去 category 前缀 / 压缩 summary」这两步在 2.0 **不适用**，
    本函数只做「只留 dense 区间内」这一条。

    ⚠️ **L4 Top-N（§9）**：卖点只留 Top3（:func:`select_top_selling_points`）
    ⇒ 卖点列表从「组内全并集」缩到 3 个，input token 大头（素材 facts）
    随之下降。
    """
    out: list[StyleMaterial] = []
    empty: list[int] = []
    for group in groups:
        inside = tuple(
            sentence
            for sentence in sentences
            if min(sentence.end, group.end) - max(sentence.start, group.start) > 0.0
            and _fact_is_exposable(sentence.text)
        )
        if not inside:
            empty.append(group.style_index)
            continue

        # ── L3：只留 dense 区间内的句（dense 之外不喂）────────────────
        dense_ranges = _group_dense_ranges(units, group)
        if dense_ranges:
            trimmed = tuple(
                sentence
                for sentence in inside
                if any(
                    min(sentence.end, d_end) - max(sentence.start, d_start) > 0.0
                    for d_start, d_end in dense_ranges
                )
            )
        else:
            # ⚠️ **没有 dense 归属** ⇒ 不裁剪（否则整组素材被清空）
            trimmed = inside
        if not trimmed:
            trimmed = inside

        refs = select_top_selling_points(
            units,
            group,
            top_n=top_n,
            fallback_sentences=trimmed,
        )

        out.append(
            StyleMaterial(
                style_index=group.style_index,
                segment_id=group.segment_id,
                start=group.start,
                end=group.end,
                selling_points=tuple(ref.word for ref in refs),
                sentences=trimmed,
                point_refs=refs,
            )
        )
    return tuple(out), tuple(empty)


def _group_dense_ranges(
    units: Sequence[DenseUnit],
    group: AdjacentGroup,
) -> tuple[tuple[float, float], ...]:
    """组内所有 **dense 话题单元**区间（**全场绝对秒**）—— L3 的判据来源。

    ⚠️ **dense-first**（ADR-035 决策 8.1）——判据落在话题单元上，
    与切组同粒度 ⇒ 文案素材不会超出成片区间。
    """
    wanted = set(group.dense_indices)
    return tuple((unit.start, unit.end) for unit in units if unit.index in wanted)


def correct_terms(
    text: str,
    glossary: Glossary | None = None,
) -> tuple[str, tuple[tuple[str, str, int], ...]]:
    """**词表层**术语纠错（ADR-027 决策 1/2）—— 错词 → 正词。

    :param text: 待纠错文本
    :param glossary: 术语表。``None`` = 内置基线表
    :return: ``(校正后文本, ((错词, 正词, 次数), ...))`` —— 留痕用

    ⚠️ **不做语义判断** —— 表里没有的一律不换（同 :func:`liveclip.glossary.correct_text`）。

    ⚠️ **本函数不去空白**（与 ``glossary.correct_text`` 的差异）：那份是给
    **中文 ASR** 用的（去掉字间空格才能匹配子串），而文案可能是**英文**
    （东南亚市场）—— 去空格会把 "hand woven" 粘成 "handwoven"，**改坏文案**。
    ⇒ 这里只做「表里列了这个错词 → 换成正词」，不动空白。
    """
    table = glossary or default_glossary()
    out = text
    fixes: list[tuple[str, str, int]] = []
    for wrong, right in table.wrong_to_right():
        count = out.count(wrong)
        if count <= 0:
            continue
        out = out.replace(wrong, right)
        fixes.append((wrong, right, count))
    return out, tuple(fixes)


def apply_term_fixes(
    fields: Mapping[str, str],
    glossary: Glossary | None = None,
) -> tuple[dict[str, str], tuple[TermFix, ...]]:
    """对多个字段逐个过词表层纠错，返回纠正结果与**留痕**。

    :param fields: ``{字段名: 文本}``

    ⚠️ 调用方 ``subcopy`` 把 ``title`` / ``description`` / ``hashtag`` 与
    每条 ``basis[i].claim`` 都传进来（claim 同样可能照抄 ASR 错字）。
    :return: ``(纠正后的字段字典, (TermFix, ...))``

    ⚠️ **不静默改**（N-13）—— 每处纠正都留一条 :class:`TermFix`，
    由步骤层写进 ``copy.json`` 与运行报告。
    """
    out: dict[str, str] = {}
    fixes: list[TermFix] = []
    for name, value in fields.items():
        corrected, hits = correct_terms(value, glossary)
        out[name] = corrected
        for wrong, right, count in hits:
            fixes.append(TermFix(field=name, wrong=wrong, right=right, count=count))
    return out, tuple(fixes)


def detect_material_language(sentences: Sequence[MaterialSentence]) -> str:
    """从**转写文本本身**判定口播语言（ADR-016 决策 3b 第 3 级）。

    含中文字符的句占多数 ⇒ ``zh``，一个都没有 ⇒ ``en``。

    :return: ``"zh"`` / ``"en"``；**判不出返回空串**（不是默认英文）

    ⚠️ 2.0 素材是**逐句**转写（1.0 是开拍的段级 summary），没有「闲聊段」
    可排除 ⇒ 判据退化为「整体文本」。逐句更细，但闲聊句仍是模板话 ——
    这是本判据的已知弱点，等多账号阶段（阶段 3）再细化。
    """
    if not sentences:
        return ""
    cjk = re.compile(r"[\u4e00-\u9fff]")
    zh = sum(1 for sentence in sentences if cjk.search(sentence.text))
    if zh * 2 >= len(sentences):
        return "zh"
    if zh == 0:
        return "en"
    return ""


def build_style_prompt(
    material: StyleMaterial,
    *,
    language: str = "en",
    canonical_terms: Sequence[str] = (),
    title_max_chars: int = 40,
    hashtag_base: Sequence[str] = (),
    hashtag_extra_languages: Sequence[str] = (),
) -> str:
    """组装**相邻组级** prompt（人设 + 硬约束 + 本组 **Top3 卖点** + 术语正词表）。

    ⚠️ **素材里没有款号**（ADR-016 决策 5）：组序号是本地序号，
    款号归属走飞书图库（ADR-007）。

    ⚠️ **术语正词表进 prompt** —— 「精度靠查表校验兜底，不靠限制 LLM 怎么写」
    （spec §9.1.1）⇒ **提示词给正词 + 事后机械查表兜底**两头都做。

    ⚠️ **模板在组装段之前、且完全静态**（§9 L1 修缓存）—— 模板里的每个
    占位符值（语言 / 长度 / 标签数）都是**配置常量**，组间一致 ⇒
    MiniMax prompt caching 的前缀命中。**组序号与组区间只在模板之后给出**。
    """
    extra_hint = ""
    if hashtag_extra_languages:
        names = "、".join(language_label(x) for x in hashtag_extra_languages)
        extra_hint = f"另外补 1 个{names}话题标签（可被平台识别为多语言标签）。"

    terms = "、".join(canonical_terms) if canonical_terms else "（术语表为空）"

    if material.point_refs:
        point_lines = []
        for ref in material.point_refs:
            point_lines.append(
                f"- {ref.word}（{ref.start:.1f}-{ref.end:.1f} 秒，主播讲了 {ref.weight} 次）"
            )
        points_block = "\n".join(point_lines)
    else:
        points_block = "（本组没有可用卖点词）"

    lines = [
        STYLE_PROMPT_TEMPLATE.format(
            language_label=language_label(language),
            title_max_chars=title_max_chars,
            hashtag_base_hint=hashtag_base_hint(hashtag_base),
            extra_languages_hint=extra_hint,
        ),
        "【这一组】",
        f"组序号：{material.style_index}",
        f"时间区间：{material.start:.1f}-{material.end:.1f} 秒",
        "",
        "【本组卖点】（**只覆盖下面这几个卖点**，其余卖点不要写）",
        points_block,
        "",
        "【术语正词表】⚠️ 文案里提到面料 / 工艺 / 纹样时，"
        "**只能用下列正词**，不得用错词、不得自造：",
        terms,
        "",
        "【素材】（主播口播的原话转写；start/end 是**全场绝对秒**，"
        "写进 basis 时必须**原样抄这里的数值**）",
    ]
    for index, sentence in enumerate(material.sentences, start=1):
        # ⚠️ **秒数给 1 位小数** —— 取整（337.05 → 337）会让 basis 校验
        # 因 0.5s 容差判不过（0.87s 的舍入误差 > 容差）。1 位小数误差 ≤0.05s。
        lines.append(f"{index}. [{sentence.start:.1f}-{sentence.end:.1f}] {sentence.text}")
    return "\n".join(lines)


def parse_style_response(raw: str, style_index: int) -> StyleCopy:
    """解析模型输出 → :class:`StyleCopy`。

    ⚠️ **模板要求 ``style_index`` 固定填 0**（§9 L1 修缓存：模板不能含随组
    变化的数字）⇒ **真实组序号由本函数回填**，不读模型给的 0。

    :param style_index: **真实组序号**（回填用）
    :raises CopyError: 输出不是 JSON 数组 / 找不到本组 / 字段结构不对
    """
    payload = _extract_json_array(raw)
    if payload is None:
        raise CopyError(f"模型输出无法解析为 JSON 数组：{raw[:200]}")

    entry: dict[str, Any] | None = None
    for row in payload:
        if not isinstance(row, dict):
            continue
        if int(row.get("style_index", -1) or -1) == style_index:
            entry = row
            break
    if entry is None and len(payload) == 1 and isinstance(payload[0], dict):
        entry = payload[0]
    if entry is None:
        raise CopyError(f"模型输出里没有款序号 {style_index}")

    basis = tuple(
        BasisRef(
            start=float(row.get("start", 0.0) or 0.0),
            end=float(row.get("end", 0.0) or 0.0),
            claim=str(row.get("claim", "") or ""),
        )
        for row in entry.get("basis", []) or []
        if isinstance(row, dict)
    )

    # ⚠️ **只读「视频特有词」**（ADR-017 回填）—— 固定格本地拼，不读模型的
    # hashtags 数组（LLM 只填最后一格）。
    specific_tag = str(entry.get("specific_tag", "") or "").strip()
    if not specific_tag:
        # ⚠️ **兼容兜底**：模型仍按旧 schema 返回 ``hashtags`` 数组时，
        # 取**第一个**当特有词（旧的多个卖点词列表 ⇒ 只留第一个差异化词）。
        # ⚠️ **不静默丢** —— 走这条路会在报告里留痕（见调用方）。
        legacy = entry.get("hashtags", []) or []
        if isinstance(legacy, str):
            legacy = [legacy]
        for candidate in legacy:
            token = str(candidate).strip().lstrip("#")
            if token:
                specific_tag = token
                break

    return StyleCopy(
        # ⚠️ **回填真实组序号** —— 模型填的 0 只是一枚占位符
        style_index=style_index,
        title=str(entry.get("title", "") or "").strip(),
        description=str(entry.get("description", "") or "").strip(),
        hashtags=(),  # ⬇ 由调用方 merge_hashtags() 本地拼
        specific_tag=specific_tag,
        basis=basis,
        # ⚠️ **risk_flags 只用本地词表的结果** —— 模型的自我标注不可靠
        risk_flags=(),
    )


def check_style_copy(
    item: StyleCopy,
    material: StyleMaterial,
    *,
    title_max_chars: int = 40,
    hashtag_base: Sequence[str] = (),
    tolerance: float = 0.5,
) -> tuple[bool, str]:
    """校验一条**相邻组级**文案（ADR-016 决策 4 + ADR-017 回填）。

    | 校验 | 不通过 |
    |---|---|
    | ``basis`` 非空，每条 ``start/end`` 落在**素材句范围**（``material.sentences`` 的 min start ~ max end）内（无素材句时回落组区间） | 判失败 |
    | 每条 basis 的时间**能在素材句里找到对应**（不许编区间） | 判失败 |
    | ``title`` 非空、长度 ≤ 上限 | 判失败 |
    | ``specific_tag`` 不带 ``#``/空格、不与固定格重复、≤5 字 | 判失败 |
    | ``hashtags`` = 固定格 +（特有词）—— **数量必须对得上** | 判失败 |
    | ``hashtags`` 各项无 ``#`` 前缀、无空格 | 判失败 |

    ⚠️ **第一道边界按句吸附**（2026-12-21，ADR-016 决策 4 演进）——
    ``build_style_inputs`` 筛素材句时允许句子横跨组边界（重叠 > 0 即可），
    LLM 抄素材句起止秒必然可能超出组区间（dense 组边界与句边界错位 2~28s）。
    合法范围以**真实素材句**为准（min start ~ max end），不是人工聚类边界。
    第二道 ``_basis_matches_material``（防编造）原样保留。

    :param material: 该组的素材（**依据只能从这里来**）
    :param hashtag_base: 账号级固定格（数量对账用）
    :return: ``(是否通过, 失败原因)``；通过时原因为空串
    """
    if not item.basis:
        return False, "basis 为空（每条主张必须有依据）"

    # 第一道边界：素材句范围（不是组区间）；无素材句时保守回落到组区间
    sentences = material.sentences
    if sentences:
        span_start = min(s.start for s in sentences)
        span_end = max(s.end for s in sentences)
        span_label = "素材句范围"
    else:
        span_start = material.start
        span_end = material.end
        span_label = "组区间"

    for basis in item.basis:
        if basis.end <= basis.start:
            return False, f"basis 时间非法（{basis.start}-{basis.end}）"
        if basis.start < span_start - tolerance or basis.end > span_end + tolerance:
            return False, (
                f"basis 时间 {basis.start:.0f}-{basis.end:.0f}s 不在{span_label} "
                f"{span_start:.0f}-{span_end:.0f}s 内"
            )
        if not basis.claim.strip():
            return False, f"basis 缺 claim（{basis.start:.0f}-{basis.end:.0f}s）"
        if not _basis_matches_material(basis, material, tolerance):
            return False, (
                f"basis 时间 {basis.start:.0f}-{basis.end:.0f}s 在素材里找不到对应句（不许编区间）"
            )

    if not item.title.strip():
        return False, "title 为空"
    if len(item.title) > title_max_chars:
        return False, f"title 超过 {title_max_chars} 字符（实际 {len(item.title)}）"

    ok, why = check_specific_tag(item.specific_tag, hashtag_base)
    if not ok:
        return False, why
    expected = len(hashtag_base) + (1 if item.specific_tag.strip() else 0)
    if len(item.hashtags) != expected:
        return False, (
            f"hashtags 数量 {len(item.hashtags)} ≠ 固定格 {len(hashtag_base)}"
            f" + 特有词 {1 if item.specific_tag.strip() else 0}（ADR-017 回填）"
        )
    for tag in item.hashtags:
        if tag.startswith("#"):
            return False, f"hashtag 不能带 # 前缀：{tag}"
        if any(ch.isspace() for ch in tag):
            return False, f"hashtag 不能含空格：{tag}"

    return True, ""


def _basis_matches_material(
    basis: BasisRef,
    material: StyleMaterial,
    tolerance: float,
) -> bool:
    """basis 的时间区间能否在素材句里找到对应（**不许编区间**）。

    ⚠️ **允许合并多句** —— 模型可能引用一句跨越两句素材的主张
    （例：讲「织造 + 纹样」两句合并成一条 basis）⇒ 判定放宽为
    「存在**连续几句**素材句，其并集覆盖 basis 区间」。
    但**不能是编的** —— 落在两句素材之间的空隙 ⇒ 判失败。

    ⚠️ 容差 0.5s —— 模型常把秒数取整（337.05 → 337），0.5s 容差取自
    A-3 实测的「dense 起点与句首错位中位 0.03s」量级，不是拍脑袋的数。
    """
    sentences = sorted(material.sentences, key=lambda x: x.start)
    for i, first in enumerate(sentences):
        if abs(basis.start - first.start) > tolerance:
            continue
        # ⚠️ **先判「这一句自己就够不够」** —— 再考虑往后并。
        # （顺序反了会漏判：句 1 明明已覆盖 basis.end，却因为先并了句 2
        #   而把 reach 推远，反倒判不中。实测踩过。）
        reach = first.end
        if abs(basis.end - reach) <= tolerance:
            return True
        # 从第 i 句起连续往后扩，看并集能否覆盖 basis.end
        for nxt in sentences[i + 1 :]:
            if nxt.start > reach + tolerance:
                break  # 有空隙 ⇒ 断链
            reach = max(reach, nxt.end)
            if abs(basis.end - reach) <= tolerance:
                return True
    return False


# ══════════════════════════════════════════════════════════════════════════
# 卖点词兜底文案（package / cover 条目源解耦，2026-12-21）
# ══════════════════════════════════════════════════════════════════════════
#: 兜底标题字符上限（与 config.toml 的 title_max_chars 默认值一致）
DEFAULT_TITLE_MAX_CHARS = 40
#: 兜底标题最多拼几个卖点词
_FALLBACK_TITLE_MAX_TERMS = 3


def fallback_title_from_selling_points(
    selling_points_hit: Sequence[str],
    *,
    max_chars: int = DEFAULT_TITLE_MAX_CHARS,
    max_terms: int = _FALLBACK_TITLE_MAX_TERMS,
) -> str:
    """**卖点词兜底标题**（无 LLM 文案的组用）。

    ``selling_points_hit``（精剪时命中的卖点词）去重后取前 2~3 个非空词，
    用「·」连接，截断到 ≤ ``max_chars`` 字（硬上限）。

    ⚠️ **不编造** —— 只搬精剪真实命中的卖点词，空列表返回空串（调用方留空，
    不填占位文字）。词里的 ``·`` 会被剥掉，避免分隔符歧义。
    """
    picked: list[str] = []
    for raw in selling_points_hit:
        term = str(raw or "").strip().strip("·").strip()
        if not term:
            continue
        # 精确去重 + 已被更长已选词包含的短词跳过（如「花型」⊂「原始的底稿的花型」）
        if any(term == prev or term in prev for prev in picked):
            continue
        picked.append(term)
        if len(picked) >= max_terms:
            break
    if not picked or max_chars <= 0:
        return ""
    out = ""
    for term in picked:
        candidate = term if not out else f"{out}·{term}"
        if len(candidate) <= max_chars:
            out = candidate
            continue
        if not out:
            # 第一个词本身就超上限 ⇒ 截断（硬上限）
            out = term[:max_chars]
        break
    return out


def fallback_copy_for_group(
    group_id: int,
    trim_report_rows: Sequence[Any],
    hashtag_base: Sequence[str] = (),
    *,
    title_max_chars: int = DEFAULT_TITLE_MAX_CHARS,
) -> dict[str, object]:
    """无 LLM 文案的组 → **卖点词兜底文案**（形状 ≈ ``copy.json`` 一行）。

    - ``title`` = :func:`fallback_title_from_selling_points`（卖点词兜底，非空若有命中）
    - ``description`` = 空串（兜底不编描述）
    - ``hashtags`` = 账号固定格 ``hashtag_base``（**不含特有词** —— 没有 LLM 产出）
    - ``specific_tag`` = 空串
    - ``basis`` = 空列表（无 LLM 主张）

    :param group_id: 组号（= ``trim_report`` row 的 ``group``）
    :param trim_report_rows: ``trimmed/trim_report.json`` 的 ``rows``（缺失时传 ``[]``）
    :param hashtag_base: 账号级 hashtag 固定格（``[accounts.<name>].hashtag_base``）
    """
    hits: list[str] = []
    for row in trim_report_rows:
        if not isinstance(row, Mapping):
            continue
        try:
            if int(row.get("group", -1)) != int(group_id):
                continue
        except (TypeError, ValueError):
            continue
        raw_hits = row.get("selling_points_hit") or []
        if isinstance(raw_hits, str):
            raw_hits = [raw_hits]
        hits = [str(h) for h in raw_hits if str(h or "").strip()]
        break
    base = tuple(str(t).strip() for t in hashtag_base if str(t).strip())
    return {
        "style_index": int(group_id),
        "title": fallback_title_from_selling_points(hits, max_chars=title_max_chars),
        "description": "",
        "hashtags": list(base),
        "specific_tag": "",
        "basis": [],
    }


def load_trim_report_rows(trimmed_dir: Path) -> list[dict[str, Any]]:
    """读 ``<recut>/trimmed/trim_report.json`` 的 ``rows``（缺失/损坏 → ``[]``）。"""
    path = trimmed_dir / "trim_report.json"
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(payload, dict):
        return []
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict)]


def load_fallback_copy_context(config_path: Path) -> tuple[tuple[str, ...], int]:
    """给 package/cover 的兜底标题读账号固定格 + 标题上限（只读 ``config.toml``）。

    - ``hashtag_base`` ← ``[accounts.<default_account>].hashtag_base``
    - ``title_max_chars`` ← ``[steps.subcopy].title_max_chars``（缺失回落 40）

    读不到不抛 —— 固定格留空、上限 40（不阻断出片）。
    """
    from liveclip.core.config import load_account_config, load_config, load_default_account

    hashtag_base: tuple[str, ...] = ()
    title_max_chars = DEFAULT_TITLE_MAX_CHARS
    try:
        hashtag_base = tuple(
            load_account_config(config_path, load_default_account(config_path)).hashtag_base
        )
    except Exception:  # 缺配置不阻断出片（固定格留空）
        hashtag_base = ()
    try:
        payload = load_config(config_path)
        steps = payload.get("steps")
        raw_subcopy = steps.get("subcopy") if isinstance(steps, dict) else None
        if isinstance(raw_subcopy, dict) and raw_subcopy.get("title_max_chars") is not None:
            title_max_chars = int(raw_subcopy["title_max_chars"])
    except Exception:  # 配置读不到用默认上限
        title_max_chars = DEFAULT_TITLE_MAX_CHARS
    return hashtag_base, title_max_chars
