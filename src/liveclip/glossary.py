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
    "Glossary",
    "GlossaryError",
    "GlossaryHit",
    "SellingPointClass",
    "annotate",
    "correct_text",
    "default_glossary",
    "load_carrier_words",
    "load_cover_forbidden",
    "load_glossary",
    "load_selling_point_classes",
    "load_strong_selling_point_groups",
    "load_strong_selling_points",
    "load_style_switch_words",
    "load_weak_selling_points",
    "match_selling_points",
    "normalize_text",
]

#: STD-005 文档路径（相对仓库根）
GLOSSARY_DOC = Path("docs/standards/005-fabric-glossary.md")

class GlossaryError(RuntimeError):
    """术语表解析失败（**文档缺失 / 表结构对不上**）。

    ⚠️ **报错停，不静默回退内置表**（ADR-037 §29.3 第 3 条）——
    静默回退 = 词库改了文档没生效，但**没人知道**（双轨漂移的温床）。
    """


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
    """加载术语表 —— **纯解析 STD-005 文档**（ADR-037 决策 1/2）。

    ⚠️ **代码里不再存词**（ADR-037 决策 1「配置方便人改，不方便代码」）
    ⇒ **删掉了旧的 ``_BUILTIN`` 镜像 tuple**。
    留着镜像 = 回到「改文档不改镜像」的**双轨漂移**老问题
    （ADR-037「最可能错的地方」第 3 条）。

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :return: 术语表（正词 → 变体元组）
    :raises GlossaryError: **文档缺失 / 解析不出任何词条** —— 报错停，
        **不静默回退内置表**（ADR-037 §29.3 第 3 条）。
    """
    parsed = _parse_doc(doc_path or GLOSSARY_DOC)
    if not parsed:
        raise GlossaryError(
            f"解析 STD-005 术语表失败（{doc_path or GLOSSARY_DOC}）—— "
            "文档缺失或表结构对不上。**不静默回退内置表**（ADR-037）。"
        )
    return Glossary(terms=parsed)


def default_glossary() -> Glossary:
    """默认术语表（**解析 STD-005**，不再有内置镜像）。"""
    return load_glossary()


def load_cover_forbidden(doc_path: Path | None = None) -> tuple[str, ...]:
    """加载**封面禁词**表（STD-005 §4.5）。

    **作用层 = 标题层**（ADR-016 决策 8）：这些词**视频里能讲、封面不能写**
    ⇒ 素材层**不拦**（素材照常喂 LLM），只在 ``title`` 生成后机械校验
    → 命中写 ``risk_flags``（**只标注不改写、不硬拦**）。

    ⚠️ **与 §2 的「ASR 错词」表是不同用途** —— §2 是「错词 → 正词」映射，
    本表是**禁词表**（只列词，无映射）。**别把本表的词喂进
    :func:`correct_text`**（那会把「爆款」当成错词换掉）。

    ⚠️ **文档是权威**（与 :func:`load_glossary` 同一原则）：仓库内运行时
    以 STD-005 §4.5 为准。
    ⚠️ **解析失败报错停，不静默回退**（ADR-037 §29.3 第 3 条）——
    旧的 ``_BUILTIN_COVER_FORBIDDEN`` 镜像**已删**（ADR-037 决策 1）。

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :return: 禁词元组（文档顺序，去重）
    :raises GlossaryError: 文档缺失 / §4.5 解析不出禁词
    """
    parsed = _parse_cover_forbidden(doc_path or GLOSSARY_DOC)
    if not parsed:
        raise GlossaryError(
            f"解析 STD-005 §4.5 封面禁词失败（{doc_path or GLOSSARY_DOC}）—— "
            "**不静默回退内置表**（ADR-037）。"
        )
    return parsed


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
    """从 STD-005 文档解析「常见 ASR 错词」列（正词 → 变体元组）。

    ⚠️ **按表头定位列索引，不硬编码列号** —— §2.5 加「卖点分类」列后
    「错词」从第 3 列挪到第 4 列（ADR-037 决策 2）。
    硬编码列号 = 改一次文档就得改一次代码 = 双轨漂移。

    **只认表头含「错词」两字的表** —— STD-005 里还有「英文写法」「红线」
    等表，它们不是错词表，混进来会把英文单词当错词（如 `Viscose` → `人丝`）。

    变体提取：只取**反引号或加粗包裹**的 token（`` `重锻` `` / ``**重锻**``），
    忽略同一格里跟在后面的说明文字（如「（知识库 §6.10 明写「大概率笔误」）」）。

    ⚠️ 解析不到任何行时返回空 dict（调用方 :func:`load_glossary` **报错停**）。
    """
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}

    terms: dict[str, set[str]] = {}
    error_col = -1
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            # ⚠️ **非表格行不重置「错词列」上下文** —— §2.5 的子表标记行
            # （`**强·工艺**`）夹在「表头」与「数据行」之间，
            # 重置 ⇒ 后面所有数据行都找不到「错词」列
            # （实测：三蒸九煮十八晒/螺钿/浮翠流丹 三个词条整段丢失）。
            # 换表时表头行会**再次出现** ⇒ 天然重新定位。
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 3:
            error_col = -1
            continue
        # 分隔行
        if all(c and set(c) <= {"-", ":", " "} for c in cells):
            continue
        headers = [_strip_markup(c) for c in cells]
        # ⚠️ **表头判定必须看首格** —— 备注列里含「ASR 错词」字样
        # （如「⚠️ **ASR 错词**（ADR-031 Q41 基线词）」），
        # 只按「含错词二字」判 ⇒ **数据行被误当表头** ⇒ 错词列索引错位。
        # ⇒ 判据 = 首格是「正词」**且**存在含「错词」的列。
        if headers and headers[0] == "正词" and any(
            "错词" in h for h in headers
        ):
            error_col = next(i for i, h in enumerate(headers) if "错词" in h)
            continue
        if error_col < 0 or error_col >= len(cells):
            continue

        canonical = _clean_canonical(cells[0])
        if not canonical:
            continue
        variants: set[str] = {canonical}
        variants.update(_extract_variants(cells[error_col]))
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
# 全局词库 —— **纯解析 STD-005，不在代码里存词**（ADR-037 决策 1/2）
# ═══════════════════════════════════════════════════════════════════
#
# **配置分层原则**（ADR-037 决策 1，用户定「配置方便人改，不方便代码」）：
#
# | 数据 | 载体 | 谁解析 |
# |---|---|---|
# | **词库**（知识数据） | **md 文档（STD-005）** | 本模块 |
# | **运行参数**（阈值/权重） | `config.toml` | `core.config` |
#
# ⚠️ **代码里不留任何镜像 tuple** —— 旧的 ``_BUILTIN`` /
# ``_BUILTIN_COVER_FORBIDDEN`` / ``STRONG_SELLING_POINTS`` /
# ``CARRIER_WORDS`` / ``WEAK_SELLING_POINTS`` / ``STYLE_SWITCH_WORDS``
# **全部已删**（ADR-037 §29.3 第 2 条）。
# 留着镜像 = 回到「改文档不改镜像」的**双轨漂移**老问题
# （ADR-037「最可能错的地方」第 3 条）。
#
# **三分类**（STD-005 §2 的「卖点分类」列）：
#
# | 类别 | 语义 | 是否进打分 | 消费方 |
# |---|---|---|---|
# | **强·7 子类** | 可声明、具体、有信息量 | ✅ 算强卖点 | 打分（维度 7）/ 封面质检 / 未来字幕选款 |
# | **载体** | 结构词（「面料」「版型」「领」）—— **中性** | ❌ | 打分（仅标注）/ 未来字幕选款 |
# | **弱** | 泛形容词 —— 弱信号 | ❌ | 打分（仅标注）/ 封面质检 |
# | **禁词** | 封面禁词（标题层） | ❌ | 封面质检 |
# | **—** | 只纠偏不分类 | ❌ | ASR 纠偏 |
#
# **换款词**（STD-005 §2.6 独立表）—— 不参与卖点分类（混款信号，非卖点）。

#: **「卖点分类」值域**（ADR-037 §29.2 第 1 条「值域定死」）。
#:
#: ⚠️ **解析端按此枚举** —— 出现其他写法**报错停**，不静默忽略
#: （否则文档写错分类 ⇒ 词默默不进分，没人知道）。
SELLING_POINT_CLASSES: tuple[str, ...] = (
    "强·材质",
    "强·工艺",
    "强·花型纹样",
    "强·版型款式",
    "强·功能设计",
    "强·做工标准",
    "强·细节巧思",
    "强·文化故事",
    "载体",
    "弱",
    "禁词",
    "—",
)

#: **强词 8 子类**（值域里 ``强·`` 开头的部分）。
STRONG_SELLING_CLASSES: tuple[str, ...] = tuple(
    name for name in SELLING_POINT_CLASSES if name.startswith("强·")
)


@dataclass(frozen=True, slots=True)
class SellingPointClass:
    """STD-005 §2 一行的「卖点分类」信息。

    :param word: 正词（清洗后）
    :param classification: 卖点分类（值域见 :data:`SELLING_POINT_CLASSES`）
    :param variants: 该词的 ASR 错词变体（纠偏用）
    """

    word: str
    classification: str
    variants: tuple[str, ...] = ()

    @property
    def is_strong(self) -> bool:
        """是否强词（7 子类之一）。"""
        return self.classification.startswith("强·")

    @property
    def strong_category(self) -> str:
        """强词子类名（材质 / 工艺 / …）。非强词返回空串。"""
        if not self.is_strong:
            return ""
        return self.classification.split("·", 1)[1]  # 「强·材质」→「材质」


def _parse_selling_point_classes(path: Path) -> list[SellingPointClass]:
    """解析 STD-005 §2 的「卖点分类」列。

    **只认 §2 小节内、表头含「卖点分类」的表** —— §4.5 封面禁词表也带这一列
    （值 = 禁词），§3/§5 的表没有。

    ⚠️ **解析失败报错停**（ADR-037 §29.3 第 3 条）。

    :raises GlossaryError: 文档缺失 / 找不到带「卖点分类」列的表 /
        分类值不在值域内
    """
    if not path.exists():
        raise GlossaryError(f"STD-005 术语表不存在：{path}")

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GlossaryError(f"读 STD-005 失败：{path}（{exc}）") from exc

    lines = text.splitlines()
    # ── 定位 §2 小节 ──────────────────────────────────────────────
    start: int | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("## ") and stripped[3:].strip().startswith("2."):
            start = index
            break
    if start is None:
        raise GlossaryError(
            f"STD-005 里找不到 §2 小节（{path}）—— 术语表结构对不上"
        )

    results: list[SellingPointClass] = []
    seen: set[str] = set()
    class_col = -1
    word_col = -1
    variant_col = -1

    for line in lines[start + 1 :]:
        stripped = line.strip()
        # §3 之后 ⇒ 退出 §2
        if stripped.startswith("## "):
            break
        if not stripped.startswith("|"):
            # ⚠️ **非表格行不重置表头上下文** —— §2.5 的子表标记行
            # （`**强·材质**`）夹在「表头」与「数据行」之间，
            # 重置 ⇒ 后面所有数据行都找不到「卖点分类」列（只解析出 13 词）。
            # 换表时表头行会**再次出现** ⇒ 天然重新定位。
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 2:
            class_col = -1
            continue
        if all(c and set(c) <= {"-", ":", " "} for c in cells):
            continue

        header = [_strip_markup(c) for c in cells]
        if "卖点分类" in header:
            class_col = header.index("卖点分类")
            word_col = 0
            variant_col = next(
                (i for i, h in enumerate(header) if "错词" in h), -1
            )
            continue
        # ⚠️ **表头行必须每次重新识别** —— §2.4「纤维规范名」是**三列表**
        # （无「卖点分类」列），若沿用上一个表的 class_col，会把「规范名（成分栏）」
        # 当成分类值 ⇒ 报错停。
        # ⇒ 遇到任何**表头行**（首格是「正词」/「口语」等）就重置定位。
        if header and header[0] in {"正词", "口语", "换款词"}:
            class_col = -1
            continue
        if class_col < 0 or class_col >= len(cells):
            continue

        classification = _strip_markup(cells[class_col])
        if not classification:
            continue
        if classification not in SELLING_POINT_CLASSES:
            raise GlossaryError(
                f"STD-005 的「卖点分类」值 {classification!r} 不在值域内"
                f"（正词行：{cells[0]!r}）—— 允许值：{' / '.join(SELLING_POINT_CLASSES)}"
            )

        word = _clean_canonical(cells[word_col]) if word_col < len(cells) else ""
        if not word:
            continue
        # 换款词表（§2.6）首列是「换款词」⇒ 分类恒为「—」，不参与卖点分类
        if word in seen:
            continue
        seen.add(word)

        variants: tuple[str, ...] = ()
        if variant_col >= 0 and variant_col < len(cells):
            variants = tuple(sorted(_extract_variants(cells[variant_col])))

        results.append(
            SellingPointClass(
                word=word,
                classification=classification,
                variants=variants,
            )
        )

    if not results:
        raise GlossaryError(
            f"STD-005 §2 里没解析出任何带「卖点分类」的词条（{path}）—— 结构对不上"
        )
    return results


def _parse_style_switch_words(path: Path) -> tuple[str, ...]:
    """解析 STD-005 §2.6「换款词」独立表。

    ⚠️ **不参与「卖点分类」** —— 换款词是**混款信号**不是卖点。

    :raises GlossaryError: 文档缺失 / §2.6 解析不出词
    """
    if not path.exists():
        raise GlossaryError(f"STD-005 术语表不存在：{path}")

    lines = path.read_text(encoding="utf-8").splitlines()
    start: int | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("###") and "2.6" in stripped:
            start = index
            break
    if start is None:
        raise GlossaryError(f"STD-005 里找不到 §2.6 小节（{path}）—— 结构对不上")

    words: list[str] = []
    seen: set[str] = set()
    in_table = False
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if stripped.startswith("###") or stripped.startswith("## "):
            break
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 1:
            continue
        if all(c and set(c) <= {"-", ":", " "} for c in cells):
            continue
        if "换款词" in _strip_markup(cells[0]):
            in_table = True
            continue
        if not in_table:
            continue
        word = _clean_canonical(cells[0])
        if word and word not in seen:
            seen.add(word)
            words.append(word)

    if not words:
        raise GlossaryError(
            f"STD-005 §2.6 里没解析出换款词（{path}）—— 结构对不上"
        )
    return tuple(words)


def load_selling_point_classes(
    doc_path: Path | None = None,
) -> tuple[SellingPointClass, ...]:
    """加载 STD-005 §2 的**卖点分类词条**（全量，含「—」）。

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :raises GlossaryError: 解析失败（**报错停，不静默**）

    **消费方**：打分（维度 7）/ 封面质检 / 未来字幕选款。
    """
    return tuple(_parse_selling_point_classes(doc_path or GLOSSARY_DOC))


def load_strong_selling_points(
    doc_path: Path | None = None,
) -> tuple[str, ...]:
    """加载**强卖点词表**（STD-005 §2，卖点分类 = 强·7 子类）。

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :return: 强词元组（文档顺序，去重）
    :raises GlossaryError: 解析失败

    ⚠️ **7 子类的分组信息**用 :func:`load_strong_selling_point_groups` 取。
    """
    return tuple(
        item.word for item in load_selling_point_classes(doc_path) if item.is_strong
    )


def load_strong_selling_point_groups(
    doc_path: Path | None = None,
) -> dict[str, tuple[str, ...]]:
    """加载**强卖点词按 7 子类分组**的形态（消费方要子类信息时用）。

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :return: ``{子类名: 词元组}``（子类名 = 材质 / 工艺 / …）
    :raises GlossaryError: 解析失败
    """
    groups: dict[str, list[str]] = {}
    for item in load_selling_point_classes(doc_path):
        if item.is_strong:
            groups.setdefault(item.strong_category, []).append(item.word)
    return {name: tuple(words) for name, words in groups.items()}


def load_carrier_words(doc_path: Path | None = None) -> tuple[str, ...]:
    """加载**载体词表**（STD-005 §2，卖点分类 = 载体）—— 结构词，**中性不进分**。

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :return: 载体词元组（文档顺序，去重）
    :raises GlossaryError: 解析失败

    ⚠️ **载体词不参与「强卖点占比」**（进分会把「面料/版型」这种结构性提及
    算成卖点 ⇒ 强占比虚高，见 RES-030 §4.3）。
    """
    return tuple(
        item.word
        for item in load_selling_point_classes(doc_path)
        if item.classification == "载体"
    )


def load_weak_selling_points(doc_path: Path | None = None) -> tuple[str, ...]:
    """加载**弱卖点词表**（STD-005 §2，卖点分类 = 弱）—— 泛形容词，弱信号。

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :return: 弱词元组（文档顺序，去重）
    :raises GlossaryError: 解析失败
    """
    return tuple(
        item.word
        for item in load_selling_point_classes(doc_path)
        if item.classification == "弱"
    )


def load_style_switch_words(doc_path: Path | None = None) -> tuple[str, ...]:
    """加载**换款词表**（STD-005 §2.6 独立表）。

    :param doc_path: STD-005 路径。``None`` = 用默认相对路径。
    :return: 换款词元组（文档顺序，去重）
    :raises GlossaryError: 解析失败

    ⚠️ **初值** —— ADR-011 §5 记「换款话术待用户提供」。
    """
    return _parse_style_switch_words(doc_path or GLOSSARY_DOC)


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
    :param strong: 强词表，``None`` 用 STD-005 解析结果
    :param carrier: 载体词表，``None`` 用 STD-005 解析结果
    :param weak: 弱词表，``None`` 用 STD-005 解析结果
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
