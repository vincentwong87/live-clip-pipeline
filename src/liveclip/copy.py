"""环节 2.6 文案生成（ADR-016）。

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

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from liveclip.core.config import CopyConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace

__all__ = [
    "BasisRef",
    "CopyAnalysis",
    "CopyClient",
    "CopyError",
    "CopyFact",
    "CopyItem",
    "CopyStyle",
    "StyleCopyInput",
    "build_payloads",
    "build_prompt",
    "detect_transcript_language",
    "generate",
    "load_copy_analysis",
    "load_copy_index",
    "make_minimax_client",
    "resolve_language",
    "run_copy",
    "scan_risk",
    "validate",
]


class CopyError(RuntimeError):
    """文案生成失败（调用失败 / 输出无法解析 / 校验不通过）。"""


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
    """

    style_index: int
    fabric_term: str
    color_and_style: str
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
    :param hashtags: 话题标签（2–5 个，不带 ``#``）
    :param basis: 依据列表。**非空是硬要求**
    :param risk_flags: 合规命中标注（**只标注，不改写**）
    :param style_code: 款号 —— **本地回绑**，模型不接触
    """

    style_index: int
    title: str = ""
    description: str = ""
    hashtags: tuple[str, ...] = ()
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
            "basis": [b.to_dict() for b in self.basis],
            "risk_flags": list(self.risk_flags),
        }


#: LLM 客户端签名 —— ``(prompt 文本) -> 原始输出文本``。
CopyClient = Callable[[str], str]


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
3. 纹样寓意**可以写**（例：「鲤鱼跃龙门」象征上进、适合考试或毕业场合），
   前提是主播本场确实讲过，且必须带 basis 引用主播原话。
   ⚠️ 寓意**不得**延伸成效果承诺：不许写改运 / 招财 / 辟邪 / 治病 / 保平安 / 转运。
4. **禁止**宗教与王室相关表述：sacred / royal / temple / blessed / holy / divine /
   王室 / 皇室 / 神圣 / 寺庙 / 佛堂。
5. **禁止**功效宣称：cooling / quick-dry / antibacterial / UPF / skincare / ice-feel /
   hypoallergenic，以及「凉感 / 速干 / 抗菌 / 防晒 / 护肤」等同义宣称。
   「透气」「凉爽」只能作为**手感描述**，不得延伸为功能承诺。
6. **禁止**绝对化用语：only / No.1 / leading / the finest / best，以及「唯一 / 第一 / 顶级 / 最好」。
7. **禁止**无源数字：不许写透气率、抗菌率、姆米、克重等没有检测支撑的指标数字。
8. **禁止**出现款号、价格、销量、账号、供应商等业务信息。
9. 标题要短、要具体，不堆砌形容词。

【语言】
文案与话题标签都用**{language_label}**写。话题标签与文案同语言。

【标题长度】
不超过 {title_max_chars} 个字符。

【话题标签】
{hashtag_min} 到 {hashtag_max} 个；每个都**不带 # 前缀**、**不含空格**。
{extra_languages_hint}

【输出】
**严格输出 JSON 数组**，不要任何解释文字、不要 Markdown 代码块：
[{{"style_index": {style_index}, "title": "...", "description": "...",
  "hashtags": ["...", "..."],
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


def build_prompt(
    item: StyleCopyInput,
    *,
    language: str = "en",
    title_max_chars: int = 40,
    hashtag_min: int = 2,
    hashtag_max: int = 5,
    hashtag_extra_languages: Sequence[str] = (),
) -> str:
    """组装 prompt（人设 + 硬约束 + 本款素材）。

    ⚠️ **素材里没有款号** —— 这是 ADR-016 决策 5 的落点：外传 payload 只说
    「商品是什么」，不说「生意怎么样」（spec §4.1）。
    """
    extra_hint = ""
    if hashtag_extra_languages:
        names = "、".join(language_label(x) for x in hashtag_extra_languages)
        extra_hint = f"另外补 1 个{names}话题标签（可被平台识别为多语言标签）。"

    dense = item.dense_range
    dense_text = (
        f"{dense[0]:.0f}-{dense[1]:.0f} 秒" if dense else "（本场分析未标注）"
    )

    lines = [
        COPY_PROMPT_TEMPLATE.format(
            language_label=language_label(language),
            title_max_chars=title_max_chars,
            hashtag_min=hashtag_min,
            hashtag_max=hashtag_max,
            extra_languages_hint=extra_hint,
            style_index=item.style_index,
        ),
        "【款式】",
        f"款式序号：{item.style_index}",
        f"面料：{item.fabric_term or '（分析未给出正词）'}",
        f"颜色与款式：{item.color_and_style or '（分析未给出描述）'}",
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
            f"{index}. [{fact.start:.0f}-{fact.end:.0f}] {fact.category}"
            f"{marker}：{fact.summary}"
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


def _fact_is_exposable(summary: str) -> bool:
    """该素材能否外传给 LLM。

    :return: False = 命中禁传内容，**整段剔除**
    """
    return not any(pattern in summary for pattern in _FACT_FORBIDDEN_PATTERNS)


def build_payloads(
    analysis: CopyAnalysis,
    styles: Sequence[CopyStyle],
    selected: Sequence[int],
) -> list[StyleCopyInput]:
    """组装待生成款的素材（**已脱敏**）。

    :param analysis: 内容分析（提供事实分段）
    :param styles: 款级属性列表
    :param selected: 入选的 ``style_index`` 列表
    :return: 每个入选款一个 :class:`StyleCopyInput`

    ⚠️ **只取该款区间内的事实**（含边界重叠）—— 素材越界，模型越容易串款。
    ⚠️ **含价格 / 成本 / 供应商的素材整段剔除**（spec §4.1）—— 见
    :data:`_FACT_FORBIDDEN_PATTERNS`。
    """
    wanted = set(selected)
    by_index = {style.style_index: style for style in styles}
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
                color_and_style=style.color_and_style,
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

    content = tuple(
        fact for fact in analysis.segments if fact.category and not fact.is_chat
    )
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


def make_minimax_client(model_id: str = "MiniMax-M4") -> CopyClient:
    """造一个复用 ``match.call_llm`` 的客户端（**不新增依赖**，ADR-016 决策 3）。

    ⚠️ ``max_tokens`` 固定 ≥8000 —— 实测 3000 时 reasoning token 撞上限、
    推理被截断、content 返回空（ADR-007 代价表）。
    """
    from liveclip.match import call_llm

    def _client(prompt: str) -> str:
        return call_llm(
            [{"type": "text", "text": prompt}],
            model_id=model_id,
            max_tokens=8000,
        )

    return _client


def generate(
    item: StyleCopyInput,
    client: CopyClient,
    *,
    language: str = "en",
    retry: int = 1,
    title_max_chars: int = 40,
    hashtag_min: int = 2,
    hashtag_max: int = 5,
    hashtag_extra_languages: Sequence[str] = (),
) -> CopyItem:
    """生成一条文案。

    **只读操作允许重试 1 次**（spec §3.4）—— 写操作零自动重试，文案生成是读操作。

    :raises CopyError: 调用失败或输出始终无法解析
    """
    prompt = build_prompt(
        item,
        language=language,
        title_max_chars=title_max_chars,
        hashtag_min=hashtag_min,
        hashtag_max=hashtag_max,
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
            return _parse_copy_response(raw, item.style_index)
        except CopyError as exc:
            last_error = str(exc)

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

    raw_hashtags = entry.get("hashtags", []) or []
    if isinstance(raw_hashtags, str):
        raw_hashtags = [raw_hashtags]
    hashtags = tuple(str(tag) for tag in raw_hashtags if str(tag).strip())

    return CopyItem(
        style_index=int(entry.get("style_index", style_index)),
        title=str(entry.get("title", "") or "").strip(),
        description=str(entry.get("description", "") or "").strip(),
        hashtags=hashtags,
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
    hashtag_min: int = 2,
    hashtag_max: int = 5,
    tolerance: float = 0.5,
) -> tuple[bool, str]:
    """机械校验一条文案。

    判据（ADR-016 决策 4 的表）：

    | 校验 | 不通过 |
    |---|---|
    | ``basis`` 非空，且每条 ``start/end`` 落在该款区间内 | 判失败 |
    | ``title`` 非空、长度 ≤ 上限 | 判失败 |
    | ``hashtags`` 2–5 个、无 ``#`` 前缀、无空格 | 判失败 |

    :param style_range: 该款的时间区间 ``(起, 止)``（全场绝对秒）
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

    if not (hashtag_min <= len(item.hashtags) <= hashtag_max):
        return False, (
            f"hashtags 数量 {len(item.hashtags)} 不在 {hashtag_min}-{hashtag_max} 之间"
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
) -> StepOutcome:
    """跑一遍文案生成（环节 2.6）。

    :param ws: 落盘根
    :param cfg: 本步骤配置
    :param report: 报告写入器
    :param session_id: 场次 ID。空则自动发现（``segments/*/analysis.json``）
    :param smartedit_lang: ``smartedit`` 的 ``lang`` 参数（判定链第 1 级）
    :param client: LLM 客户端。None ⇒ 用 MiniMax 既有客户端
    :param dry_run: True 时**不调 LLM、不落盘**，只打印将要生成什么
    """
    session = session_id or _discover_session(ws)
    seg_dir = ws.segments / session
    analysis_path = seg_dir / "analysis.json"
    preselect_path = seg_dir / "preselect.json"

    if not analysis_path.exists():
        raise HardFailure(
            f"缺少内容分析 {analysis_path}。请先跑 chat 分析（环节 2.2，0 豆）"
        )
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

    payloads = build_payloads(analysis, analysis.styles, selected)
    if not payloads:
        raise HardFailure(f"入选款 {selected} 在 {analysis_path.name} 里找不到对应款式")

    if dry_run:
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
                hashtag_min=cfg.hashtag_min,
                hashtag_max=cfg.hashtag_max,
                hashtag_extra_languages=cfg.hashtag_extra_languages,
            )
        except CopyError as exc:
            failed += 1
            report.local_failure(
                "copy", f"style_{draft.style_index}", f"文案生成失败：{exc}"
            )
            continue

        ok, reason = validate(
            generated,
            (draft.style_start, draft.style_end),
            title_max_chars=cfg.title_max_chars,
            hashtag_min=cfg.hashtag_min,
            hashtag_max=cfg.hashtag_max,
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
            basis=basis,
            risk_flags=tuple(str(f) for f in row.get("risk_flags", []) or []),
            style_code=str(row.get("style_code", "") or ""),
        )
        if item.style_code:
            out[item.style_code] = item
        out[str(item.style_index)] = item
    return out


def _discover_session(ws: Workspace) -> str:
    """从 ``segments/*/analysis.json`` 找场次 ID。"""
    if not ws.segments.exists():
        raise HardFailure(f"{ws.segments} 不存在")
    candidates = sorted(
        p.parent.name for p in ws.segments.glob("*/analysis.json") if p.is_file()
    )
    if not candidates:
        raise HardFailure(f"{ws.segments} 下没有 analysis.json，请先跑 chat 分析")
    if len(candidates) > 1:
        raise HardFailure(
            f"{ws.segments} 下有多个场次（{', '.join(candidates)}）—— 请显式指定 --session"
        )
    return candidates[0]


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
