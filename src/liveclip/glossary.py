"""术语表加载与**词表层机械校正**（STD-005）。

**边界（ADR-027 两层分流）**：本模块只做**词表层**的机械替换 ——
「表里列了这个错词 → 换成正词」，**不做语义判断、不判「该不该替换」**。
语义层（LLM 判断上下文是否真的是那个术语）是 A-2b 的活，不在这里。

**权威源**：[STD-005](../../docs/standards/005-fabric-glossary.md) §2「常见 ASR 错词」列。
本模块内置一份镜像表作为**兜底**（脱离仓库运行时也能用），但**仓库内运行时
一律以 STD-005 文档为准** —— 文档改了、内置表没改是可能的，文档是权威。

**为什么需要**：ADR-031 实测 —— FunASR SenseVoice 与 Paraformer 的错词
（`送锦`/`花螺`/`丝巾角落`）与开拍 chat 实测的错词**一字不差** ⇒ 这是
**音频内在的可听性问题**，换模型救不了，只能靠词表层后处理校正。
实测机械校正一轮后正词命中 9 → **25**、残留错词 **0**（`.workbuddy/memory/measurement-q40-q41-结果.md` §1.5）。

⚠️ **校正只做词表层**：表里没有的错词（如 whisper 侧的 `四星角落`/`香蕴纱`）
**不会被纠正** —— 标注器也识别不到它们，「残留 0」不等于「全对」。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "CARRIER_WORDS",
    "STRONG_SELLING_POINTS",
    "STYLE_SWITCH_WORDS",
    "WEAK_SELLING_POINTS",
    "Glossary",
    "GlossaryHit",
    "annotate",
    "correct_text",
    "default_glossary",
    "load_carrier_words",
    "load_cover_forbidden",
    "load_glossary",
    "load_strong_selling_point_groups",
    "load_strong_selling_points",
    "load_style_switch_words",
    "load_weak_selling_points",
    "match_selling_points",
    "normalize_text",
]

#: STD-005 文档路径（相对仓库根）
GLOSSARY_DOC = Path("docs/standards/005-fabric-glossary.md")

#: **封面禁词**内置镜像表（STD-005 §4.5 的兜底，脱离仓库也能用）。
#:
#: ⚠️ **与 §2 的「ASR 错词」表是不同用途** —— §2 是「错词 → 正词」映射，
#: 本表是**禁词表**（只列词，无映射）。别把本表的词喂进 :func:`correct_text`。
#:
#: 作用层 = **标题层**（ADR-016 决策 8）：这些词**视频里能讲、封面不能写**。
#: ⇒ 素材层不拦，只在 title 生成后校验 → ``risk_flags`` 标注。
_BUILTIN_COVER_FORBIDDEN: tuple[str, ...] = (
    # 供应链话术（标题写出来像 B2B 招商）
    "供应链",
    "供货",
    # 营销形容词（触发销量 / 夸大审核）
    "薄利多销",
    "爆款",
    "卖爆",
    "全部包掉",
    # 面料指标词（触发指标宣称审核）
    "姆米",
    "克重",
    "透气率",
    "抗菌率",
)

#: 内置镜像表（**兜底 + 已实测基线**）。
#:
#: 这份表与 ADR-031 的 Q41 实测脚本（``.workbuddy/measure/measure_q41_local_asr.py``）
#: 用的表**逐条一致** —— 那次实测产出了「校正后正词 25 / 残留 0」的基线数据，
#: 改这张表就等于改基线，必须同时重测。
#:
#: 格式 = 正词 → 变体集合（含正词自身）。
_BUILTIN: dict[str, tuple[str, ...]] = {
    # ── 罗类（STD-005 §2.1）──────────────────────────────────────────
    "四经绞罗": (
        "四经绞罗",
        "似锦角罗",
        "四阴角罗",
        "丝巾角落",
        "市井角楼",
        "市井角罗",
        "四经角罗",
    ),
    "绞罗": ("绞罗", "角罗", "绞螺", "胶罗"),
    "花罗": ("花罗", "花螺", "华罗"),
    "蜀罗": ("蜀罗", "蜀螺"),
    # ── 缎 / 绉 / 锦类（§2.2）─────────────────────────────────────────
    "重缎": ("重缎", "重锻"),
    "重磅": ("重磅", "重邦", "重棒"),
    "老缎": ("老缎", "老锻", "老盾"),
    "顺纡绉": ("顺纡绉", "顺纡皱"),
    "冠乐绉": ("冠乐绉",),
    "浮光锦": ("浮光锦", "浮光金"),
    "蜀锦": ("蜀锦", "蜀金"),
    "宋锦": ("宋锦", "宋金", "送锦"),
    "壮锦": ("壮锦", "壮金"),
    "唐锦": ("唐锦", "唐金"),
    "天华锦": ("天华锦", "天花锦"),
    "提花": ("提花", "提华"),
    # ── 香云纱体系（§2.3）───────────────────────────────────────────
    "香云纱": ("香云纱", "香云沙", "香芸纱", "湘云纱"),
    "红云纱": ("红云纱", "红云沙", "红芸纱"),
    "油丝": ("油丝", "油思", "油司"),
    "薯莨": ("薯莨", "薯良", "署莨", "薯朗"),
    "龟纹": ("龟纹", "缎龟", "归纹", "龟文"),
    "过乌": ("过乌", "过泥", "过污"),
    # ── 通用 ────────────────────────────────────────────────────────
    "扎染": ("扎染",),
    "缎": ("缎", "锻"),
    "姆米": ("姆米", "母米"),
    "真丝": ("真丝", "真细"),
    "香云": ("香云",),
}


@dataclass(frozen=True, slots=True)
class Glossary:
    """一份术语映射表（正词 → 变体集合）。

    :param terms: 正词 → 变体元组。**变体含正词自身**。
    """

    terms: dict[str, tuple[str, ...]]
    def canonical_words(self) -> tuple[str, ...]:
        """全部正词。"""
        return tuple(sorted(self.terms))

    def wrong_to_right(self) -> tuple[tuple[str, str], ...]:
        """(错词 → 正词) 对，**长词优先**（避免「绞罗」抢在「四经绞罗」前面）。"""
        pairs: list[tuple[str, str]] = []
        for canonical, variants in self.terms.items():
            for variant in variants:
                if variant != canonical:
                    pairs.append((variant, canonical))
        pairs.sort(key=lambda p: len(p[0]), reverse=True)
        return tuple(pairs)


@dataclass(frozen=True, slots=True)
class GlossaryHit:
    """一次术语命中（**只标不判**）。"""

    canonical: str
    matched: str
    pos: int
    is_canonical: bool


def normalize_text(text: str) -> str:
    """去掉字符间空白。

    ⚠️ **必做**：Paraformer 带时间戳时输出字间空格（「等 我 一 下 哦」），
    不归一则所有子串匹配失效（测量踩坑 §1.6）。SenseVoice 也统一归一防意外。
    """
    return re.sub(r"\s+", "", text)


def load_glossary(doc_path: Path | None = None) -> Glossary:
    """加载术语表 —— **内置基线表 ∪ STD-005 文档解析表**。

    **为什么要合而不是只读文档**：内置基线表是 ADR-031 Q41 实测用的那份
    （实测产出「校正后正词 25 / 残留 0」的基线数据），它比 STD-005 文档
    多收了 5 个词条（`真丝`/`缎`/`姆米`/`香云`/`扎染`）—— 只读文档的话
    正词命中会掉到 21，**基线数据就复现不出来**。

    **合并规则**：并集，**冲突时以内置基线表为准**（它是被实测验证过的那份）。

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :return: 术语表。文档不存在时返回内置基线表（不抛异常 ——
        脱离仓库运行时不至于整个步骤挂掉）。
    """
    base = dict(_BUILTIN)
    parsed = _parse_doc(doc_path or GLOSSARY_DOC)
    for canonical, variants in parsed.items():
        existing = base.get(canonical)
        if existing is None:
            base[canonical] = variants
        else:
            # 内置基线优先，只补文档里有而基线没有的变体
            base[canonical] = tuple(sorted(set(existing) | set(variants)))
    return Glossary(terms=base)


def default_glossary() -> Glossary:
    """内置镜像表（**兜底**）。"""
    return Glossary(terms=dict(_BUILTIN))


def load_cover_forbidden(doc_path: Path | None = None) -> tuple[str, ...]:
    """加载**封面禁词**表（STD-005 §4.5）。

    **作用层 = 标题层**（ADR-016 决策 8）：这些词**视频里能讲、封面不能写**
    ⇒ 素材层**不拦**（素材照常喂 LLM），只在 ``title`` 生成后机械校验
    → 命中写 ``risk_flags``（**只标注不改写、不硬拦**）。

    ⚠️ **与 §2 的「ASR 错词」表是不同用途** —— §2 是「错词 → 正词」映射，
    本表是**禁词表**（只列词，无映射）。**别把本表的词喂进
    :func:`correct_text`**（那会把「爆款」当成错词换掉）。

    ⚠️ **文档是权威**（与 :func:`load_glossary` 同一原则）：仓库内运行时
    以 STD-005 §4.5 为准；**只有文档缺失 / 解析不出**时才回退内置镜像表。
    （禁词表**不取并集** —— 用户从文档里删掉某个词，就是要让它不再被拦。）

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :return: 禁词元组（文档顺序，去重）
    """
    parsed = _parse_cover_forbidden(doc_path or GLOSSARY_DOC)
    if parsed:
        return parsed
    return _BUILTIN_COVER_FORBIDDEN


def _parse_cover_forbidden(path: Path) -> tuple[str, ...]:
    """解析 STD-005 §4.5「封面禁词」表。

    **只认 §4.5 小节内的表格** —— STD-005 里还有 §2 错词表、§4.1–4.4
    合规表、§5 已知坑表，混进来会把别的东西当封面禁词。

    ⚠️ **§4.5 的说明文字里有反引号词**（如「`姆米/克重/透气率/抗菌率`
    若带数字…」）⇒ **只取表格行**（行首是 ``|``），不取正文。

    :return: 禁词元组；解析不出返回空元组（调用方回退内置表）
    """
    if not path.exists():
        return ()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ()

    lines = text.splitlines()
    # ── 定位 §4.5 小节 ────────────────────────────────────────────
    start: int | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#") and "4.5" in stripped and "封面禁词" in stripped:
            start = index
            break
    if start is None:
        return ()

    words: list[str] = []
    seen: set[str] = set()
    for line in lines[start + 1 :]:
        stripped = line.strip()
        # 下一个标题 ⇒ 小节结束
        if stripped.startswith("#"):
            break
        # ⚠️ **只取表格行** —— §4.5 的说明文字里也有反引号词
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 2:
            continue
        # 分隔行
        if all(c and set(c) <= {"-", ":", " "} for c in cells):
            continue
        # 表头行（第一格 = 「封面禁词」）
        if "封面禁词" in _strip_markup(cells[0]):
            continue
        for word in re.findall(r"`([^`]+)`", cells[0]):
            token = word.strip()
            if token and token not in seen:
                seen.add(token)
                words.append(token)
    return tuple(words)


def _parse_doc(path: Path) -> dict[str, tuple[str, ...]]:
    """从 STD-005 文档解析「常见 ASR 错词」列。

    **只认第 3 列表头含「错词」两字的表** —— STD-005 里还有
    「英文写法」「红线」等三列表，它们不是错词表，混进来会把英文单词
    当成错词（如 `Viscose` → `人丝`）。

    变体提取：只取**反引号或加粗包裹**的 token（`` `重锻` `` / ``**重锻**``），
    忽略同一格里跟在后面的说明文字（如「（知识库 §6.10 明写「大概率笔误」）」）。

    ⚠️ 解析不到任何行时返回空 dict（调用方回退内置表）。
    """
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}

    terms: dict[str, set[str]] = {}
    in_error_column = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            # 非表格行 ⇒ 退出「错词列」上下文
            in_error_column = False
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 3:
            in_error_column = False
            continue
        # 分隔行
        if all(c and set(c) <= {"-", ":", " "} for c in cells):
            continue
        header = _strip_markup(cells[2])
        if "错词" in header:
            in_error_column = True
            continue
        if not in_error_column:
            continue

        canonical = _clean_canonical(cells[0])
        if not canonical:
            continue
        variants: set[str] = {canonical}
        variants.update(_extract_variants(cells[2]))
        terms.setdefault(canonical, set()).update(variants)

    return {k: tuple(sorted(v)) for k, v in terms.items()}


def _strip_markup(cell: str) -> str:
    """去掉 markdown 强调符与反引号。"""
    return cell.replace("`", "").replace("*", "").strip()


def _extract_variants(cell: str) -> set[str]:
    """从「常见 ASR 错词」格里提取变体 token。

    **只取被反引号或加粗包裹的 token** —— 裸词可能是说明文字
    （如 `—`（无错词）、或夹在括号里的中文说明）。

    ⚠️ **先剥加粗再剥反引号**：``**`重锻`**`` 这种嵌套会同时命中两条正则，
    剥完加粗后残留的反引号会让 token 变成 `` `重锻` ``（带反引号 ⇒ 匹配不上）。
    """
    tokens: set[str] = set()
    # 加粗形态优先（含嵌套反引号）
    for match in re.findall(r"\*\*([^*]+)\*\*", cell):
        token = _strip_markup(match)
        if token and not token.startswith("—") and len(token) <= 12:
            tokens.add(token)
    # 反引号形态
    for match in re.findall(r"`([^`]+)`", cell):
        token = match.strip()
        if token and not token.startswith("—"):
            tokens.add(token)
    return tokens


def _clean_canonical(cell: str) -> str:
    """清洗「正词」单元格。

    STD-005 的正词列有三种写法：
    - ``**四经绞罗**`` → 四经绞罗
    - ``**绞罗**（普通）`` → 绞罗（去掉括注）
    - ``**龟纹 / 缎龟**`` → 取首个（龟纹）

    :return: 正词；无有效正词时返回空串。
    """
    raw = cell.strip()
    # 去掉括注（如「（普通）」「（含蛋白）」）
    raw = re.sub(r"（[^）]*）", "", raw)
    raw = _strip_markup(raw)
    if not raw:
        return ""
    # 多正词（`/` 分隔）⇒ 取第一个作为代表
    return raw.split("/")[0].strip()


def correct_text(text: str, glossary: Glossary | None = None) -> str:
    """**词表层机械校正** —— 错词 → 正词。

    **不做「该不该替换」的判断** —— 表里没有的一律不换。
    先归一（去空白）再替换，替换后仍是归一形态。
    """
    table = glossary or default_glossary()
    out = normalize_text(text)
    for wrong, right in table.wrong_to_right():
        out = out.replace(wrong, right)
    return out


def annotate(text: str, glossary: Glossary | None = None) -> list[GlossaryHit]:
    """机械标注：找出所有命中「正词 / 疑似 ASR 错词」的位置。**不判对错**。

    供测试与人工复核用（数「正词命中数」）。
    """
    table = glossary or default_glossary()
    normalized = normalize_text(text)
    hits: list[GlossaryHit] = []
    for canonical, variants in table.terms.items():
        for variant in variants:
            start = 0
            while True:
                pos = normalized.find(variant, start)
                if pos < 0:
                    break
                hits.append(
                    GlossaryHit(
                        canonical=canonical,
                        matched=variant,
                        pos=pos,
                        is_canonical=variant == canonical,
                    )
                )
                start = pos + len(variant)
    hits.sort(key=lambda h: h.pos)
    return hits


# ═══════════════════════════════════════════════════════════════════
# 全局词库（ADR-036 决策 5 —— **唯一权威来源**，多模块复用）
# ═══════════════════════════════════════════════════════════════════
#
# **三分类**：
#
# | 类别 | 语义 | 是否进打分 | 词数 |
# |---|---|---|---|
# | **强词**（7 子类） | 可声明、具体、有信息量 | ✅ 算强卖点 | 131 |
# | **载体词** | 结构词（「面料」「版型」「领」）—— **中性** | ❌ **不进分** | 25 |
# | **弱词** | 泛形容词 —— 弱信号 | ❌ 不进强占比 | 24 |
#
# **消费方**（同一个词库，多处取词）：
#
# | 消费方 | 取哪些词 | 怎么用 |
# |---|---|---|
# | **打分**（选片八维维度 7） | 强词 | 强词数 ÷ 卖点并集数 |
# | **封面质检**（标题层） | 封面禁词（见下） | 命中 ⇒ 标 ⚠️ 不硬拦 |
# | **换款检测**（质检清单） | 换款词（见下） | 命中 ⇒ 标 ⚠️ 需人看 |
# | **未来字幕选款**（3.0） | 强词 + 载体词 | T42 |
#
# ⚠️ **匹配一律【子串命中】不是精确等于**（ADR-036 决策 5）——
# 卖点词是 A-2b 的**转述**（「精心挑选那种玉石扣」要命中「玉石扣」），
# 与 RES-023「卖点词是转述不是摘抄」同一个坑，严格不命中会退化成「随便取」。
#
# ⚠️ **单字词歧义大**：「领」「扣」「袖」在中文里会误命中
# （「带领」「扣子」「袖子」都中）—— 本表**只收这三个单字**，
# 因为它们在卖点语境下几乎只指版型部位；其余部位词都用双字以上。
#
# ⚠️ **覆盖式替换，禁止叠加**（prompt §28.2 第 6 条）：RES-030 落的
# 「五类初值」是**同一张表的旧版**（含载体词混入 + 「罗甸/螺甸」错字 +
# 马面裙错放材质类），本版**整体替换**它 ⇒ 全仓库**只允许一个强词权威源**。

#: **强卖点词 —— 7 子类**（ADR-036 决策 5 权威清单）。
#:
#: ⚠️ **完整清单以 ADR-036 决策 5 为准，本轮不自行增减词**（prompt §28.2 第 1 条）。
#: **消费方**：打分（维度 7「强卖点占比」）/ 封面质检 / 换款检测 / 未来字幕选款（3.0）。
STRONG_SELLING_POINTS: dict[str, tuple[str, ...]] = {
    # ── 子类 1：材质 ────────────────────────────────────────────────
    # 消费方：打分（维度 7）
    "材质": (
        "香云纱",
        "莨纱",
        "莨绸",
        "响云纱",
        "蜀锦",
        "宋锦",
        "云锦",
        "壮锦",
        "真丝",
        "桑蚕丝",
        "丝绸",
        "丝绵",
        "重缎",
        "桑波缎",
        "欧根纱",
        "蕾丝",
        "羊绒",
        "锦缎",
        "花罗",
        "绞罗",
    ),
    # ── 子类 2：工艺 ────────────────────────────────────────────────
    # 消费方：打分（维度 7）
    "工艺": (
        "薯莨",
        "三蒸九煮十八晒",
        "过河泥",
        "过泥",
        "过乌",
        "晒莨",
        "浸莨",
        "封莨水",
        "煮绸",
        "摊雾",
        "织造",
        "织锦",
        "提花",
        "四经绞罗",
        "法绣",
        "盘扣",
        "刺绣",
        "手绣",
        "苏绣",
        "扎染",
        "镂空",
        "钉珠",
        "珠片",
        "烫金",
        "印花",
        "印染",
        "螺钿",
        "压条",
        "包边",
        "前喷",
    ),
    # ── 子类 3：花型 / 纹样 ─────────────────────────────────────────
    # 消费方：打分（维度 7）/ 未来字幕选款
    "花型纹样": (
        "浮翠流丹",
        "梅兰竹菊",
        "龟纹",
        "黑龟纹",
        "冰裂纹",
        "冰裂",
        "几何花型",
        "菱形的花纹",
    ),
    # ── 子类 4：版型 / 款式 ─────────────────────────────────────────
    # 消费方：打分（维度 7）/ 封面质检
    "版型款式": (
        "马面裙",
        "收腰",
        "廓形",
        "开衩",
        "荷叶边",
        "落肩",
        "一体式",
        "阔腿",
        "鱼尾",
        "包臀",
        "A字裙",
        "包臀裙",
        "V字领",
        "省",
        "合体",
        "利落",
        "服帖",
        "修身",
    ),
    # ── 子类 5：功能 / 设计 ─────────────────────────────────────────
    # 消费方：打分（维度 7）
    "功能设计": (
        "透气",
        "防晒",
        "抗菌",
        "垂坠",
        "显瘦",
        "遮肉",
        "显高",
        "保暖",
        "亲肤",
        "防皱",
        "不透肉",
        "不勾丝",
        "耐用",
        "垂感",
        "轻肤",
        "养肤",
        "全松紧",
        "前平后紧",
        "前后松紧",
        "滑爽",
        "挺括",
        "垂顺",
    ),
    # ── 子类 6：做工 / 标准 ─────────────────────────────────────────
    # 消费方：打分（维度 7）/ 未来字幕选款
    "做工标准": (
        "平顺",
        "均匀",
        "整齐",
        "平整",
        "明线",
    ),
    # ── 子类 7：细节 / 设计巧思 ─────────────────────────────────────
    # 消费方：打分（维度 7）/ 封面质检
    "细节巧思": (
        "配色",
        "撞色",
        "同色系",
        "显白",
        "衬肤色",
        "显气色",
        "莫兰迪色系",
    ),
}

#: **载体词**（ADR-036 决策 5）—— 结构词，**中性不进分**。
#:
#: ⚠️ **「载体词 + 空修饰」= 中性，不加负分**（用户 2026-12-13 12:54 定）——
#: 「好」这类空修饰**不收进任何表**（保持未命中），
#: 「合体/利落」这类具体品质**并进强词** ⇒ 靠这一条自动区分
#: 「版型合体 = 强」「版型好 = 中性」，**无需任何额外组合判定逻辑**。
#:
#: **消费方**：打分（**不进分**，仅标注）/ 未来字幕选款（3.0）。
CARRIER_WORDS: tuple[str, ...] = (
    "领",
    "袖",
    "下摆",
    "腰线",
    "裙摆",
    "衣襟",
    "扣",
    "拉链",
    "口袋",
    "腰带",
    "内衬",
    "里衬",
    "缝线",
    "锁边",
    "针脚",
    "走线",
    "压线",
    "织法",
    "包边条",
    "拼接",
    "牙条",
    "衬裙",
    "面料",
    "料子",
    "版型",
)

#: **弱卖点词**（ADR-036 决策 5）—— 泛形容词，**弱信号**。
#:
#: ⚠️ **不是黑名单，是反例参照** —— 用于观察「强词占比低」的组
#: 是不是真的只讲了泛形容词（那是内容问题，不是打分问题）。
#:
#: ⚠️ **不加「好/不错」等空修饰**（用户 12:54 定）⇒ 空修饰保持未命中 = 中性。
#:
#: **消费方**：打分（仅标注，不算强）/ 封面质检。
WEAK_SELLING_POINTS: tuple[str, ...] = (
    "好看",
    "漂亮",
    "优雅",
    "舒服",
    "特别",
    "精致",
    "大气",
    "气质",
    "百搭",
    "时尚",
    "高级",
    "温柔",
    "大方",
    "洋气",
    "质感",
    "有腔调",
    "独特",
    "很有魅力",
    "低调",
    "亮眼",
    "有品质感",
    "更高级",
    "显贵",
    "韵味",
)

#: **换款词初值**（ADR-011 §5 记「换款话术待用户提供」）。
#:
#: ⚠️ **这是初值，不是权威词表** —— 只用来标「需人看」，**不自动淘汰**。
#: 命中任一词 ⇒ 该组可能混进了别的款 ⇒ 人工复核。
#:
#: **消费方**：质检清单（换款检测）。
#: ⚠️ **本场实测 43 条候选 0 命中** ⇒ 初值对本场够用，但**换场仍需校准**
#: （主播话术是场次/主播相关的）。
STYLE_SWITCH_WORDS: tuple[str, ...] = (
    "第一款",
    "第二款",
    "第三款",
    "第四款",
    "换个款式",
    "换一款",
    "另外一款",
    "其他款式",
    "别的款式",
    "再看一个",
    "我们看下一个",
    "这个是另一个",
    "不同款式",
)


def load_strong_selling_points() -> tuple[str, ...]:
    """加载**强卖点词表**（ADR-036 决策 5，7 子类拍平）。

    :return: 强词元组（子类顺序 → 词表顺序，去重）

    ⚠️ **7 子类的分组信息在 :data:`STRONG_SELLING_POINTS` 字典里**，
    本函数返回**拍平后**的元组（消费方只关心「命中没命中」）。
    """
    seen: set[str] = set()
    words: list[str] = []
    for category in STRONG_SELLING_POINTS.values():
        for word in category:
            token = word.strip()
            if token and token not in seen:
                seen.add(token)
                words.append(token)
    return tuple(words)


def load_strong_selling_point_groups() -> dict[str, tuple[str, ...]]:
    """加载**强卖点词按 7 子类分组**的形态（消费方要子类信息时用）。

    :return: ``{子类名: 词元组}``
    """
    return {
        name: tuple(word.strip() for word in words if word.strip())
        for name, words in STRONG_SELLING_POINTS.items()
    }


def load_carrier_words() -> tuple[str, ...]:
    """加载**载体词表**（ADR-036 决策 5）—— 结构词，**中性不进分**。

    :return: 载体词元组（词表顺序，去重）

    ⚠️ **载体词不参与「强卖点占比」计算**（进分会把「面料/版型」这种
    结构性提及算成卖点 ⇒ 强占比虚高，见 RES-030 §4.3）。
    """
    seen: set[str] = set()
    words: list[str] = []
    for word in CARRIER_WORDS:
        token = word.strip()
        if token and token not in seen:
            seen.add(token)
            words.append(token)
    return tuple(words)


def load_weak_selling_points() -> tuple[str, ...]:
    """加载**弱卖点词表**（ADR-036 决策 5）—— 泛形容词，弱信号。

    :return: 弱词元组（词表顺序，去重）
    """
    seen: set[str] = set()
    words: list[str] = []
    for word in WEAK_SELLING_POINTS:
        token = word.strip()
        if token and token not in seen:
            seen.add(token)
            words.append(token)
    return tuple(words)


def load_style_switch_words() -> tuple[str, ...]:
    """加载**换款词表**（收编自质检脚本，ADR-036 决策 5 全局词库）。

    :return: 换款词元组（词表顺序，去重）

    ⚠️ **初值** —— ADR-011 §5 记「换款话术待用户提供」。
    """
    seen: set[str] = set()
    words: list[str] = []
    for word in STYLE_SWITCH_WORDS:
        token = word.strip()
        if token and token not in seen:
            seen.add(token)
            words.append(token)
    return tuple(words)


def match_selling_points(
    words: Sequence[str],
    *,
    strong: Sequence[str] | None = None,
    carrier: Sequence[str] | None = None,
    weak: Sequence[str] | None = None,
) -> dict[str, object]:
    """按**子串命中**判定一组卖点词里哪些是强词 / 载体词 / 弱词 / 未命中。

    ⚠️ **子串命中，不是精确等于**（ADR-036 决策 5）：卖点词是 A-2b 的
    **转述**（「精心挑选那种玉石扣」要命中「玉石扣」）。

    ⚠️ **强词优先**：一个词同时命中强表与弱表时算**强**
    （强表是「具体」判据，弱表是「泛」判据，具体优先）。

    ⚠️ **载体词中性**：命中载体词的词**不算强**，但要单独标出来
    （载体词是「结构性提及」，进分会让强占比虚高 —— RES-030 §4.3）。

    ⚠️ **空修饰中性**：「版型好」里的「好」不在任何表里 ⇒ 保持未命中
    ⇒ 靠这一条自动实现「载体词 + 空修饰 = 中性」，**不需要组合判定**。

    :param words: 卖点词序列（去重前也可以）
    :param strong: 强词表，``None`` 用内置表
    :param carrier: 载体词表，``None`` 用内置表
    :param weak: 弱词表，``None`` 用内置表
    :return: ``{"strong_hits": [...], "carrier_hits": [...], "weak_hits": [...],
    "unmatched": [...], "strong_ratio": float}``

    ⚠️ **``strong_ratio`` 的分母含全部四类**（强 + 载体 + 弱 + 未命中）
    —— ADR-036：「命中的算强词，未命中的按弱词计」。
    """
    strong_table = (
        tuple(strong) if strong is not None else load_strong_selling_points()
    )
    carrier_table = (
        tuple(carrier) if carrier is not None else load_carrier_words()
    )
    weak_table = tuple(weak) if weak is not None else load_weak_selling_points()

    strong_hits: list[str] = []
    carrier_hits: list[str] = []
    weak_hits: list[str] = []
    unmatched: list[str] = []
    seen: set[str] = set()

    for raw in words:
        word = raw.strip()
        if not word or word in seen:
            continue
        seen.add(word)
        if any(token in word for token in strong_table):
            strong_hits.append(word)
        elif any(token in word for token in carrier_table):
            carrier_hits.append(word)
        elif any(token in word for token in weak_table):
            weak_hits.append(word)
        else:
            unmatched.append(word)

    total = len(strong_hits) + len(carrier_hits) + len(weak_hits) + len(unmatched)
    ratio = len(strong_hits) / total if total else 0.0
    return {
        "strong_hits": strong_hits,
        "carrier_hits": carrier_hits,
        "weak_hits": weak_hits,
        "unmatched": unmatched,
        "strong_ratio": ratio,
    }
