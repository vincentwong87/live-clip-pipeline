"""封面生成（ADR-018 决策 3 + **ADR-040 封面整体方案**）：开拍 ``chat`` 出图 + **本地两行文案**。

**封面 = 吸引点击，不是展示细节**（ADR-040 决策 1）：
封面停留时间短，第一眼能看见的才值得强约束；细节（省道、偏移幅度、盘扣数量、
下摆弧度）既不必要、AI 也保不住（RES-006 §6 纹样失真天花板）。
⇒ 保真只到「第一眼大结构」，文案只求「钩子」，不追求 1:1 还原。

**画面来源（ADR-040 决策 2）**：**商品图参考（首选）+ 切片帧兜底**。

| 优先级 | 参考图 | 何时用 |
|---|---|---|
| 1（首选） | **sku 商品图** ``data/cache/feishu_img/<sku>.jpg`` | sku 在图库有图 |
| 2（兜底） | **切片帧**（成片时间轴 ``cover_sec`` 秒抽帧；``cover_frame`` 已退役） | sku 无商品图 |

**商品图为什么强**（ADR-040 背景）：干净、完整、无水印、设计点（门襟偏移、
盘扣样式）清楚，开拍照图重绘比照切片帧准得多。v3 实证：喂商品图后门襟
「斜线转直」大走势保住，而 v1 喂切片帧（物理量挑到空人台帧）直接虚构一件衣服。

**物理量兜底彻底退役**（ADR-040 决策 2）：``pick_frame`` 的「清晰度+稳定性自动
挑帧」在封面场景删除 —— v1 实锤挑到「空人台 + 花艺」帧（画面无衣服），
开拍据此虚构衣服。

**两行文案（ADR-040 决策 4 + ADR-039）**：主标题 + 副标题**都由 LLM 钩子生成**
（参考 ``title`` + ``hashtags`` 卖点词）。

⚠️ **hashtags 是「卖点词」不是「钩子句」** —— 机械取词产出的是准确的卖点罗列
（「四经绞罗 · 版型」），不是吸引点击的钩子 ⇒ 改由 LLM 参考卖点词生成钩子。

**合规红线**（RES-006 §7.1）：文案要过 :func:`liveclip.copy.scan_risk` ——
功效宣称 / 宗教王室词 / 绝对化 / 寓意变功效 / 无源数字，
**命中即停该款，不静默改写**（ADR-016 决策 6）。

⚠️ **款号 sku 禁传** —— 钩子生成的 LLM prompt 只传 title/hashtags。

⚠️ **纹样失真无法避免**（RES-006 §6）：AI 生图无法保证商品图案一致，
「不得重绘/不得增减/不得移位」写进提示词也无效。**图文不符是已知风险**，
用户已暂时接受（RES-006 §9 待拍板 #2）。
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from pathlib import Path
from typing import Any

from liveclip.copy import scan_risk
from liveclip.core.ffmpeg import run_ffmpeg
from liveclip.core.probe import ProbeError, probe
from liveclip.match import LLMUsage

__all__ = [
    "COVER_BLACKLIST_TERMS",
    "COVER_COPY_PROMPT",
    "COVER_VISION_ATTRS",
    "COVER_VISION_CATEGORIES",
    "COVER_VISION_FIELD_GROUPS",
    "COVER_VISION_PROMPT",
    "COVER_VISION_PROMPT_TEMPLATE",
    "CoverError",
    "VisualAttrs",
    "build_cover_prompt",
    "build_cover_prompt_from_attrs",
    "build_cover_prompt_template",
    "build_vision_prompt",
    "cover_lines",
    "detect_attr_issues",
    "extract_visual_attrs",
    "fields_for_category",
    "generate_cover",
    "generate_cover_copy",
    "infer_category_hint",
    "locate_torso_frame",
    "pick_frame",
    "resolve_cover_reference",
    "scale_cover",
]


class CoverError(RuntimeError):
    """封面生成失败（合规命中 / CLI 失败 / 产物缺失）。"""


#: 款图库目录（相对仓库根）—— 商品图参考的查找位置。
GALLERY_DIR = Path("data/cache/feishu_img")

#: **品类/穿搭词 + 泛词黑名单**（ADR-039 决策 1 / ADR-040 决策 4）。
#:
#: 用于把 hashtags 里的「非卖点词」滤掉，只留卖点词喂给钩子生成。
#: ⚠️ **红线**：「显瘦」「显高」「垂感」「透气」「手工」这类是**卖点不是泛词**，
#: **绝不能进黑名单** —— 黑名单只放「明确是品类/穿搭/泛泛形容词」的词。
#: 误杀卖点比漏杀泛词更糟（宁少勿多）。
COVER_BLACKLIST_TERMS: tuple[str, ...] = (
    # 品类/穿搭词
    "女装",
    "男装",
    "上衣",
    "裤子",
    "裙",
    "连衣裙",
    "半身裙",
    "外套",
    "卫衣",
    "T恤",
    "衬衫穿搭",
    "穿搭",
    "服饰",
    "中式服饰",
    "传统服饰",
    "新中式",
    "汉服",
    "旗袍",
    "马面裙",
    "国风",
    # 泛词
    "面料",
    "面料手感",
    "舒适",
    "优雅",
    "高级",
    "高级感",
    "气质",
    "百搭",
)

#: 钩子生成 prompt（ADR-040 决策 4 **输入来源演进** hashtags→basis）——
#: **完整模板，落地为代码常量，方便后续调**。
#:
#: ⚠️ **款号 sku 不进这个 prompt**（只传 title/basis，沿用数据外传红线）。
#:
#: ⚠️ **输入是 ``basis``（主播原话卖点要点），不是 hashtags** —— hashtags 已
#: 回填成**账号级固定格**（香云纱/丝绸/新加坡/马来西亚 + 特有词），
#: **不再承载卖点词** ⇒ 钩子的卖点线索改从 basis 取。
#:
#: ⚠️ **红线不变**（ADR-040 决策 4）：款号不进 prompt / 不与内容脱节 /
#: **不放技术术语**（basis 里可能有「省道」这类原话，钩子不得照搬）。
COVER_COPY_PROMPT = """你是短视频封面文案专家。给这条卖衣服的切片写封面主标题和副标题，唯一目标是让人想点进来。

款式：{title}
主播原话里的卖点要点（**你的钩子必须从这里面提炼**，不要自己编卖点）：
{basis_block}

要求（逐条遵守）：
1. 主标题 = 钩子（痛点/结果/数字/反差/疑问，任选其一），6~12 字，写「最有冲突感或利益点」的那一句，不是写「这是什么」。
2. 副标题 = 补一个卖点或承诺，不超过 10 字。
3. 不出现技术术语（省、制版、工艺词这类客户看不懂的词）—— **原话里的技术词也要翻译成买家听得懂的话，不要照搬**。
4. 不标题党到与内容脱节（钩子可以夸张，但不能说内容里根本没有的东西）。
5. 不要 AI 味（「惊艳」「一眼」「高级感」这类泛词一律不用）。
6. 主副标题都严格控制在字数上限内。

只输出 JSON，不要任何解释：{{"title": "...", "subtitle": "..."}}"""

#: **basis 为空时的副标题兜底泛词**（ADR-040 决策 4 兜底）。
#:
#: ⚠️ basis 空 ⇒ 没有卖点线索 ⇒ 硬编卖点就是标题党 ⇒ 副标题降级用泛词。
COVER_FALLBACK_SUBTITLE = "高定女装"


def resolve_cover_reference(
    sku: str,
    color: str | None = None,
    *,
    gallery_dir: Path | None = None,
) -> Path | None:
    """解析封面参考图（**商品图优先**，ADR-040 决策 2）。

    | 情况 | 返回 |
    |---|---|
    | sku 有图 + **无 color** | ``<gallery>/<sku>.jpg``（主图） |
    | sku 有图 + **有 color** | ``<gallery>/<sku>_<color>.jpg``（变体图） |
    | sku 无图 | ``None`` ⇒ 调用方走切片帧兜底 |

    ⚠️ **不存在的 sku 返回 None，不报错** —— 走切片帧兜底是正常路径，不是错误。

    :param sku: 款号（禁传字段，只本地查文件系统）
    :param color: 颜色后缀（如 ``black``）。**显式传入**才选变体图 ——
        缺省用主图。颜色自动获取留后续（ADR-040 代价 3）
    :param gallery_dir: 款图库目录（默认 :data:`GALLERY_DIR`）
    """
    if not sku or not sku.strip():
        return None
    base = gallery_dir if gallery_dir is not None else GALLERY_DIR
    key = sku.strip()
    main = _gallery_main_file(base, key)

    if color and color.strip():
        safe_key = key.replace("/", "_")
        for variant_name in (f"{key}_{color.strip()}.jpg", f"{safe_key}_{color.strip()}.jpg"):
            variant = base / variant_name
            if variant.exists():
                return variant
        # 变体图不存在 ⇒ 退回主图（不报错，主图仍可能是对的颜色）
        return main

    return main


def _gallery_main_file(base: Path, sku: str) -> Path | None:
    """款号 ⇒ 主图路径（**优先按款图库 ``index.json`` 的 sku→file 映射**）。

    ⚠️ 不能直接拼 ``<sku>.jpg``：款号可能含 ``/``（如飞书同图多款
    ``101-ZLC26506/ZLC26505``），索引里的文件名是清洗过的
    ``101-ZLC26506_ZLC26505.jpg`` —— 直接拼会拼出不存在的嵌套路径
    （2026-12-16 任务九D 实测：group28 封面因此被判「无商品图」跳过 ⇒
    upload_prepare 缺封面停线）。
    """
    index = base / "index.json"
    if index.exists():
        try:
            rows = json.loads(index.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            rows = []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if str(row.get("sku", "")).strip() != sku:
                    continue
                fname = str(row.get("file", "") or "").strip()
                if fname and (base / fname).exists():
                    return base / fname
                break
    # 回退：约定文件名（含把 "/" 清成 "_" 的兼容尝试）
    for fname in (f"{sku}.jpg", f"{sku.replace('/', '_')}.jpg"):
        candidate = base / fname
        if candidate.exists():
            return candidate
    return None


def _basis_claims(basis: list[dict[str, Any]] | None) -> list[str]:
    """从 ``basis`` 取出**主播原话**（去重、保序 + **黑名单过滤**）。

    ⚠️ **不本地硬切词** —— basis 的 ``claim`` 是主播原话整句，机械切词会
    把「主播表示这个料子就是一个顶配的料子」这类句子切碎或整句留下
    （实测：按长度过滤后只剩 1 个词，主卖点全丢）。
    ⇒ **原话直接给模型，由 Flash 自己提炼**（prompt 里写明「你的钩子必须
    从这里面提炼」）—— **提炼是模型的活，不是本地硬编**。

    ⚠️ **黑名单在「喂给模型前」拦原话**（ADR-039 决策 1 的新落点）——
    hashtags 已回填成账号级固定格（不再承载卖点词）⇒ 黑名单改拦
    **含泛词的原话**（实测：「好的衣服要从好的面料开始」这类原话喂进去，
    模型就会把「面料」搬进钩子）。**整句含黑名单词就丢掉整句** ——
    句子是卖点原话，拆半句更糟。

    :param basis: ``[{"start":…, "end":…, "claim":…}]``
    :return: 可用的原话列表
    """
    if not basis:
        return []
    blacklist = set(COVER_BLACKLIST_TERMS)
    out: list[str] = []
    for row in basis:
        claim = str(row.get("claim", "") or "").strip()
        if not claim or claim in out:
            continue
        if any(word in claim for word in blacklist):
            continue
        out.append(claim)
    return out


def generate_cover_copy(
    title: str,
    basis: list[dict[str, Any]] | None = None,
    *,
    model_id: str = "MiniMax-M3.1-Flash",
    max_tokens: int = 4000,
    reasoning_effort: str = "low",
) -> tuple[str, str]:
    """调一次 **Flash** LLM 生成封面钩子文案（ADR-040 决策 4）。

    **为什么是 Flash 而不是 M4**：钩子是结构化输出（JSON），不需要旗舰推理；
    且封面是高频环节，用 Flash 边际成本≈0（RES-021 已实证 Flash+low 质量够用）。

    **输入**：``title``（款式名）+ ``basis``（**主播原话卖点要点**）。
    ⚠️ **不再传 hashtags**（ADR-040 决策 4 **输入来源演进**）—— hashtags 已
    回填成账号级固定格，**不再承载卖点词** ⇒ 钩子的卖点线索改从 basis 取。

    **输出**：``(主标题, 副标题)``。

    ⚠️ **款号 sku 不进 prompt**（禁传红线，只传 title/basis）。
    ⚠️ **合规**：生成结果**过 :func:`liveclip.copy.scan_risk`**，命中即停不改写。
    ⚠️ **basis 空 ⇒ 副标题降级泛词**（:data:`COVER_FALLBACK_SUBTITLE`）——
    没有卖点线索时硬编卖点就是标题党。

    :param basis: ``[{"start":…, "end":…, "claim":…}]``（``copy.json`` 的 basis）
    :raises CoverError: title 为空 / LLM 调用失败 / 返回不是合法 JSON /
        合规红线命中
    """
    from liveclip.match import MatchError, call_llm

    title = title.strip()
    if not title:
        raise CoverError("title 为空 —— 钩子生成需要款式名，**不编造**")

    claims = _basis_claims(basis)
    basis_block = (
        "\n".join(f"- {claim}" for claim in claims)
        if claims
        else "（本条没有可用卖点要点 —— 副标题请用泛词，不要编卖点）"
    )
    prompt = COVER_COPY_PROMPT.format(
        title=title,
        basis_block=basis_block,
    )

    try:
        raw = call_llm(
            [{"type": "text", "text": prompt}],
            model_id=model_id,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
    except MatchError as exc:
        raise CoverError(f"钩子文案生成失败：{exc}") from exc

    payload = _parse_cover_copy(raw)
    main_title = str(payload.get("title", "")).strip()
    subtitle = str(payload.get("subtitle", "")).strip()
    if not main_title:
        raise CoverError(f"钩子文案缺少主标题 —— 模型返回：{raw[:200]}")
    if not subtitle:
        # ⚠️ **basis 空 ⇒ 副标题降级泛词**（不硬编卖点）
        if not claims:
            subtitle = COVER_FALLBACK_SUBTITLE
        else:
            raise CoverError(f"钩子文案缺少副标题 —— 模型返回：{raw[:200]}")

    hits = scan_risk(f"{main_title} {subtitle}")
    if hits:
        raise CoverError("封面文案命中合规红线（**不静默改写**，需人决定）：" + "、".join(hits))

    return (main_title, subtitle)


def _parse_cover_copy(raw: str) -> dict[str, str]:
    """解析钩子生成的 JSON 输出（容忍 ```json 包裹）。"""
    text = raw.strip()
    if text.startswith("```"):
        text = text[3:]
        if text.lower().startswith("json"):
            text = text[4:]
        if "```" in text:
            text = text.split("```")[0]
    text = text.strip().strip("`").strip()

    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise CoverError(f"钩子文案不是合法 JSON —— 模型返回：{raw[:200]}")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise CoverError(f"钩子文案 JSON 解析失败：{exc} —— 模型返回：{raw[:200]}") from exc
    if not isinstance(payload, dict):
        raise CoverError(f"钩子文案 JSON 根节点必须是对象 —— 模型返回：{raw[:200]}")
    return {str(k): str(v) for k, v in payload.items()}


#: 提示词模板 —— **两行文案**（ADR-039 决策 2 删小字行）。
#:
#: 两种模式：**商品图参考**（有「第一眼保真清单」）/ 切片帧参考（无清单）。
COVER_PROMPT_TEMPLATE = """这是一条{fabric_term}短视频里截取的一帧画面。请为它生成一张竖版短视频封面图（9:16）。

【视频内容】主播展示一条{fabric_term}{visual_description}。

{reference_block}【画面要求】
1. 主体是这条{fabric_term}，完整保留版型与面料质感；
2. 保留面料原有的光泽与垂感；
3. 去掉画面里的人脸和手，画面中不得出现任何人物；
4. 背景保持暖色调，可适度虚化，整体干净、有高级感。

【文案要求 —— 逐字照写，一个字都不能改】
1. 第一行（主标题，超大字号）：{title}
2. 第二行（副标题，中等字号）：{subtitle}

【版式要求】
1. 两行文字全部放在画面上方三分之一的区域内，不得遮挡服装主体；
2. 主标题用暖金色粗体大字加深色描边，副标题用白色；
3. 主副标题字号层级必须明显拉开，在手机小图上主标题要一眼看清；
4. 文字与背景之间要有足够对比度，必要时加深色衬底。

【禁止项】
1. 中文字必须完全正确，不得出现错字、乱码、缺笔画或繁简混用；
2. 不得添加上述两行之外的任何文字；
3. 不得改变服装的款式与颜色；
4. 不得把面料质感画成印花或刺绣质感，面料必须是本身的织造质感。

不需要提案，请直接生成并输出图片。
"""

#: **商品图参考时的保真清单**（ADR-040 决策 3）——「第一眼大结构」5 项。
#:
#: ⚠️ **不纠结的细节**：省道、偏移幅度、盘扣数量/样式、下摆收省幅度、纹理密度
#: —— 封面停留时间短，人眼在封面上也看不出，AI 也保不住。
COVER_FIDELITY_BLOCK = """【参考图 —— 唯一标准，逐项严格照它】
1. 颜色：精确到具体色（不准「红色」这种模糊词），不得改色；
2. 款式大轮廓：上衣/下装、领型、袖长，照参考图；
3. 门襟走势：对襟/偏襟、斜线转直这种一眼特征 —— 本款灵魂，最重要；
4. 盘扣：有/无，照参考图；
5. 面料质感：织造/印花，一眼区分，不得画成印花或刺绣质感。
参考图里有的（颜色/款式/门襟）逐项保持；参考图里没有的（立领/口袋/腰带/印花）一律不加。

【呈现形态 —— 不照参考图的摆放方式】
6. 把衣服穿在无头人台（人体模型架）上，肩部撑开、袖子自然下垂，完整展示上身效果；
   衣服必须「穿起来」呈现，不得复刻参考图的挂衣架/平铺形态。

"""


#: **通用视觉属性字段框架**（12 项，按「服装通用维度」设计，T47 定稿；2026-12-30 补 ``embroidery``）。
#:
#: ⚠️ **通用原则，不做 case 补丁** —— 任何款都这么切，跟款号无关。
#:
#: **三组**（通用 4 + 上身 5 + 下身 3）：
#:
#: | 组 | 字段 |
#: |---|---|
#: | 通用（4） | ``color`` / ``silhouette`` / ``fabric_texture`` / ``hem`` |
#: | 上身（5） | ``collar`` / ``placket`` / ``sleeve`` / ``fastening`` / ``embroidery`` |
#: | 下身（3） | ``length`` / ``waist`` / ``leg`` |
#:
#: **相对 9 字段版的两个语义修正**：
#:
#: - 砍 ``inner_color`` —— 封面呈现形态是上人台（ADR-040），内里不可见；
#: - ``buttons`` → ``fastening`` —— ``buttons`` 语义是「纽扣」，而中式盘扣是
#:   **绳结扣不是纽扣**，字段名有偏差 ⇒ 改中性名 + prompt 里枚举闭合方式。
COVER_VISION_ATTRS: tuple[str, ...] = (
    # 通用
    "color",
    "silhouette",
    "fabric_texture",
    "hem",
    # 上身
    "collar",
    "placket",
    "sleeve",
    "fastening",
    "embroidery",
    # 下身
    "length",
    "waist",
    "leg",
)

#: **字段分组**（通用 / 上身 / 下身）—— 品类分派的底座。
COVER_VISION_FIELD_GROUPS: dict[str, tuple[str, ...]] = {
    "common": ("color", "silhouette", "fabric_texture", "hem"),
    "upper": ("collar", "placket", "sleeve", "fastening", "embroidery"),
    "lower": ("length", "waist", "leg"),
}

#: **品类档位 → 适用字段组**（T47 定稿）。
#:
#: | category | 字段 | 数 |
#: |---|---|---|
#: | ``上装`` | 通用4 + 上身5 | 9 |
#: | ``连体`` | 通用4 + 上身5 + ``length``/``waist`` | 11 |
#: | ``下装`` | 通用4 + ``length``/``waist``/``leg`` | 7 |
#: | ``套装`` | 通用4 + 上身5 + 下身3（common+upper+lower） | 12 |
#:   ⚠️ 「套装」= 上衣+下装两件套（2026-12-16 02 拍板，ADR-041 决策 2）。
#:   字段组天然不重叠 ⇒ **不需新字段、只加组合**；外搭套装（旗袍+外套，两件都占
#:   上身字段）**不判套装**，按主件（内搭连体）判（不做 pieces[]，留 3.0）。
COVER_VISION_CATEGORIES: tuple[str, ...] = ("上装", "连体", "下装", "套装")

_CATEGORY_GROUPS: dict[str, tuple[str, ...]] = {
    "上装": ("common", "upper"),
    "连体": ("common", "upper", "length", "waist"),
    "下装": ("common", "length", "waist", "leg"),
    "套装": ("common", "upper", "lower"),
}


def fields_for_category(category: str) -> tuple[str, ...]:
    """品类档位 → 该品类**适用**的字段（按框架顺序）。

    ⚠️ **不拿「领型」去问一条裤子** —— 分派后只问适用字段，
    避免模型对不适用字段瞎编（T47）。

    :param category: ``上装`` / ``连体`` / ``下装`` / ``套装``
    :raises CoverError: 品类非法
    """
    key = (category or "").strip()
    if key not in _CATEGORY_GROUPS:
        raise CoverError(
            f"品类 {category!r} 非法 —— 只支持 {'/'.join(COVER_VISION_CATEGORIES)}"
            "（**不静默猜**：由 M4 视觉自判或显式传合法枚举）"
        )
    out: list[str] = []
    for group in _CATEGORY_GROUPS[key]:
        for field in COVER_VISION_FIELD_GROUPS.get(group, (group,)):
            if field not in out:
                out.append(field)
    return tuple(out)


#: **字段 → 识别口径描述**（进识别 prompt 的 JSON 骨架）。
COVER_VISION_FIELD_DESCRIPTIONS: dict[str, str] = {
    "color": "主色（具体色名，如「深炭灰黑」）",
    "silhouette": "廓形/版型：肩→腰→下摆的宽窄变化（收腰？伞摆？直筒？），只看图B",
    "fabric_texture": "材质质感（织造/印花/提花光泽）",
    "hem": "下摆形状",
    "collar": "领型（圆领？立领？交领？）",
    "placket": "门襟线的位置与走势（从领口到下摆，线在什么位置、怎么走），只看图A",
    "sleeve": "袖型（袖长 + 袖型）",
    "fastening": (
        "闭合方式：盘扣（绳结扣，沿门襟排列）/ 纽扣 / 拉链 / 松紧带 / 系带 —— "
        "写实际看到的那一种及其排列位置"
    ),
    "embroidery": "刺绣/绣花：位置 + 图案 + 颜色（如袖口刺绣、衣身绣花），如实提取，没有就写「无」",
    "length": "长度（裙长/裤长/衣长落在什么位置：膝下？脚踝？九分？）",
    "waist": "腰型/腰线（高腰？低腰？腰头有无？是否收腰）",
    "leg": "裤腿/裙摆廓形（A字？直筒？阔腿？微喇？）",
}

#: **下装档的字段口径微调**（同一字段在不同品类下的说法不同）。
_CATEGORY_FIELD_DESC_OVERRIDES: dict[str, dict[str, str]] = {
    "下装": {
        "hem": "裙摆/裤脚形状（开叉？收口？波浪？平直？）",
        "silhouette": "廓形/版型：腰→下摆/裤脚的宽窄变化（阔腿？直筒？A字？），只看图B",
    },
    # 套装 = 两件套 ⇒ 单件口径会混淆：颜色/廓形/下摆都要分上衣与下装写
    "套装": {
        "color": "两件主色，上衣色 + 下装色（分开写，如「上衣米白、下装藏青」）",
        "silhouette": "整套整体廓形：上衣肩→腰→下摆 + 下装腰→下摆/裤脚的宽窄变化，只看图B",
        "hem": "上衣下摆 + 下装裤脚/裙摆（分开写）",
    },
}


def field_description(field: str, category: str = "") -> str:
    """字段的识别口径描述（按品类取覆盖）。"""
    override = _CATEGORY_FIELD_DESC_OVERRIDES.get((category or "").strip(), {})
    return override.get(field, COVER_VISION_FIELD_DESCRIPTIONS.get(field, field))


#: **字段来源分工**（方案级核心，ADR-041 决策 2）。
#:
#: | 字段 | 数据源 | 为什么 |
#: |---|---|---|
#: | ``silhouette`` | **直播人台帧** | 穿上身才有的立体信息，商品图（挂衣架）没有 |
#: | 其余 8 项 | **商品图** | 挂衣架图细节清晰、无水印 |
#:
#: 切分依据是**「图里有没有这个信息」**，不是某一款的特例。
COVER_VISION_SILHOUETTE_SOURCE = "torso"

#: **品类自判（任务八）** —— 画面语义 hint 关键词表（软提示，不额外调 LLM）。
#: 顺序 = 优先级：「连衣」含「裙」字样，必须先判「连体」再判「下装」。
#: ⚠️ **套装必须排在「下装」之前**：否则画面描述「上衣+裤」会被「裤」字
#: 先命中判成下装（本档要防的核心）。「连体」仍排最前（「连衣」含「裙」，
#: 且外搭套装如「旗袍+外套」按主件判连体，不判套装）。
_CATEGORY_HINT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("连体", ("连衣", "旗袍", "连体")),
    ("套装", ("套装", "两件套", "上下装", "上衣加", "上衣+", "连衣裙加")),
    ("下装", ("裤", "半身裙", "裙", "下装")),
    (
        "上装",
        (
            "上衣",
            "衬衫",
            "开衫",
            "外套",
            "小衫",
            "T恤",
            "t恤",
            "polo",
            "Polo",
            "针织衫",
            "马甲",
            "卫衣",
            "打底",
        ),
    ),
)


def infer_category_hint(text: str) -> str:
    """从画面语义描述（match 的 ``video_description``）提取品类 hint。

    ⚠️ **只看首句** —— ``video_description`` 可能在后文提到「另一件商品」（如
    group17 开衫描述末尾出现黑底橘花连衣裙）⇒ 全句扫关键词会被带偏。
    ⚠️ **只是 hint**（软提示）—— 最终品类由 M4 看图自判；取不到返回空串。
    """
    s = (text or "").strip()
    if not s:
        return ""
    for sep in ("。", "\n", "；"):
        if sep in s:
            s = s.split(sep, 1)[0]
    for category, keywords in _CATEGORY_HINT_KEYWORDS:
        if any(keyword in s for keyword in keywords):
            return category
    return ""


def _normalize_category(raw: object) -> str:
    """把 M4 返回的 ``category`` 归一成枚举；非法/空返回空串（不硬失败）。"""
    text = str(raw or "").strip()
    if text in COVER_VISION_CATEGORIES:
        return text
    hits = [cat for cat in COVER_VISION_CATEGORIES if cat in text]
    return hits[0] if len(hits) == 1 else ""


def _category_fields_block() -> str:
    """全档字段清单（四档：每档适用字段 + 字段口径说明）。"""
    blocks: list[str] = []
    for cat in COVER_VISION_CATEGORIES:
        fields = fields_for_category(cat)
        lines = [f"- {field}：{field_description(field, cat)}" for field in fields]
        blocks.append(f"【{cat}（{len(fields)} 字段）】\n" + "\n".join(lines))
    return "\n\n".join(blocks)


def _json_skel_block() -> str:
    """全档 JSON 骨架（四档：每档只列该品类适用字段）。"""
    lines: list[str] = []
    for cat in COVER_VISION_CATEGORIES:
        fields = fields_for_category(cat)
        parts = [f'"category":"{cat}"'] + [f'"{field}":"…"' for field in fields]
        lines.append(f"- {cat}：{{{','.join(parts)}}}")
    return "\n".join(lines)


#: **双图视觉识别 prompt 模板**（品类自适应版，任务八/任务十 —— 四档全列 + M4 自判 category）。
#:
#: ⚠️ **不给某个字段单独写判定步骤** —— 02 实测：给「门襟」单独加判定步骤后，
#: 模型对**别的**字段也开始套先验；通用版反而更稳。
#:
#: ⚠️ **品类不再由外部传入** —— M4 在一次双图识别调用里先判 ``category``
#: （上装/连体/下装/套装），再按自判品类只输出适用字段（不拿「领型」问一条裤子）。
COVER_VISION_PROMPT_TEMPLATE = """这是同一件中式女装的两张图：
- 图A 是商品图（挂衣架拍的平面图）：颜色、门襟、闭合方式、领型等平面细节清晰，但挂衣架状态看不出立体廓形。
- 图B 是同一件衣服穿在人台上的直播画面：能看出穿上身之后的立体廓形（收腰、伞摆、直筒等）。

第一步：结合两张图（以图B 的实物形态为主）判断这件服装的品类 category，只能是 上装 / 连体 / 下装 / 套装 之一：
- 上装：衬衫、上衣、开衫、外套、卫衣、马甲等上身穿着的服装；
- 连体：连衣裙、旗袍、连体裤等一体式服装；
- 下装：裤子、半身裙、裙裤等下身穿着的服装；
- 套装：**上衣 + 下装** 两件套（上下装套装，如「上衣+裤」「上衣+裙」），两件是配套的一整套。
  ⚠️ **外搭套装边界**：若两件**都占上身字段**（如「旗袍+外套」「连衣裙+开衫」），
  **不判套装**，判「连体」（按内搭主件判），外套细节由画面语义描述兜底。
{category_hint}
第二步：按你判定的 category，只按该品类的适用字段清单提取视觉属性。

**套装档字段归属**（仅判 category="套装" 时）：
- 上身字段（collar/placket/sleeve/fastening/embroidery）写**上衣**；
- 下身字段（length/waist/leg）写**下装**；
- color 写「上装主色 + 下装主色」（两件分开写）；
- silhouette 写**整套整体廓形**（套装卖点就是一套的版型）。

【四档字段清单（全列 —— 只输出你所判品类那一档）】
{category_fields_block}

**字段来源分工（严格）**：
- silhouette（廓形/版型）—— 只看图B（图B是人台立体上身效果，能看出肩→腰→下摆的宽窄变化）；
- 其余所有字段 —— 只看图A，完全忽略图B。

【识别总要求 —— 通用】
1. 只描述确实看到的，不推测不脑补；
2. 每个字段给具体可核对描述，禁「一般/常见/普通」模糊词；
3. 警惕「常见形态」先验：图里衣服实际是什么就写什么，不要套「直筒」「对襟」这种默认形态；
4. 拿不准写「看不清」；
5. **先写 category，再只输出该品类适用字段** —— 不要输出其它品类的字段
   （如判下装时不写 collar/placket/sleeve/fastening；判上装时不写 length/waist/leg；
   判套装时 12 个字段全输出：上身 5 字段写上衣、下身 3 字段写下装、color/hem 两件分开写）。

只输出 JSON 对象，第一个键必须是 "category"（上装/连体/下装/套装 四选一），按所判品类只输出该档字段：
{json_skel_block}
"""

#: **非人台帧（挂拍/展开）的识别 prompt 变体**（prompt-03-v2-wrapup 任务四）。
#: ⚠️ 图B 不是「穿在身上」的画面 ⇒ 不得写「上身效果 / 袖子自然下垂」这类
#: 只对穿着轮廓成立的表述（挂拍/展开帧写了就是张冠李戴）；silhouette 只按
#: 可见轮廓给保守近似。
COVER_VISION_PROMPT_NON_TORSO_TEMPLATE = """这是同一件中式女装的两张图：
- 图A 是商品图（挂衣架拍的平面图）：颜色、门襟、闭合方式、领型等平面细节清晰，但挂衣架状态看不出立体廓形。
- 图B 是同一件衣服在直播中的「{frame_type}」展示画面（衣服**未被穿着**，只是挂起/展开状态）：只能看到挂起/展开状态下衣服外轮廓的宽窄变化，不能推断穿着在身上的效果。

第一步：结合两张图（以图B 的实物形态为主）判断这件服装的品类 category，只能是 上装 / 连体 / 下装 / 套装 之一：
- 上装：衬衫、上衣、开衫、外套、卫衣、马甲等上身穿着的服装；
- 连体：连衣裙、旗袍、连体裤等一体式服装；
- 下装：裤子、半身裙、裙裤等下身穿着的服装；
- 套装：**上衣 + 下装** 两件套（上下装套装，如「上衣+裤」「上衣+裙」），两件是配套的一整套。
  ⚠️ **外搭套装边界**：若两件**都占上身字段**（如「旗袍+外套」「连衣裙+开衫」），
  **不判套装**，判「连体」（按内搭主件判），外套细节由画面语义描述兜底。
{category_hint}
第二步：按你判定的 category，只按该品类的适用字段清单提取视觉属性。

**套装档字段归属**（仅判 category="套装" 时）：
- 上身字段（collar/placket/sleeve/fastening/embroidery）写**上衣**；
- 下身字段（length/waist/leg）写**下装**；
- color 写「上装主色 + 下装主色」（两件分开写）；
- silhouette 写**整套整体廓形**（套装卖点就是一套的版型）。

【四档字段清单（全列 —— 只输出你所判品类那一档）】
{category_fields_block}

**字段来源分工（严格）**：
- silhouette（廓形/版型）—— 只看图B，只按画面可见的肩/腰/下摆宽窄变化做保守描述（挂拍/展开状态近似）；
  **不得写「上身效果」「收腰显瘦」「袖子自然下垂」这类只有穿在身上才成立的表述**；
- 其余所有字段 —— 只看图A，完全忽略图B。

【识别总要求 —— 通用】
1. 只描述确实看到的，不推测不脑补；
2. 每个字段给具体可核对描述，禁「一般/常见/普通」模糊词；
3. 警惕「常见形态」先验：图里衣服实际是什么就写什么，不要套「直筒」「对襟」这种默认形态；
4. 拿不准写「看不清」；
5. **先写 category，再只输出该品类适用字段** —— 不要输出其它品类的字段
   （如判下装时不写 collar/placket/sleeve/fastening；判上装时不写 length/waist/leg；
   判套装时 12 个字段全输出：上身 5 字段写上衣、下身 3 字段写下装、color/hem 两件分开写）。

只输出 JSON 对象，第一个键必须是 "category"（上装/连体/下装/套装 四选一），按所判品类只输出该档字段：
{json_skel_block}
"""


def build_vision_prompt(frame_type: str = "人台", *, category_hint: str = "") -> str:
    """渲染识别 prompt（**四档全列 + M4 自判品类**；非人台帧走专用模板）。

    :param frame_type: 参考帧类型（``人台`` / ``挂拍`` / ``展开`` / ``其他``）
    :param category_hint: 画面语义预判 hint（软提示；``上装/连体/下装/套装`` 或空）
    """
    hint = category_hint if category_hint in COVER_VISION_CATEGORIES else ""
    hint_line = (
        f"\n【品类预判 hint（仅参考，以你看图为准）】画面语义描述像「{hint}」，"
        "但最终以你看图判断为准。\n"
        if hint
        else ""
    )
    template = (
        COVER_VISION_PROMPT_TEMPLATE
        if frame_type == "人台"
        else COVER_VISION_PROMPT_NON_TORSO_TEMPLATE
    )
    return template.format(
        frame_type=frame_type or "挂拍",
        category_hint=hint_line,
        category_fields_block=_category_fields_block(),
        json_skel_block=_json_skel_block(),
    )


#: **默认识别 prompt（品类自适应）** —— 保留常量形态供直接引用。
COVER_VISION_PROMPT = build_vision_prompt()

#: **模糊/缺失字段的占位词**（识别结果命中这些词 ⇒ 视为「没识别出来」）。
_VAGUE_MARKERS: frozenset[str] = frozenset(
    {
        "看不清",
        "不清楚",
        "未知",
        "无",
        "n/a",
        "na",
        "none",
        "null",
        "不确定",
        "无法辨认",
        "无法确定",
        "-",
        "—",
    }
)


class VisualAttrs:
    """视觉识别结果 + 字段质量标记。

    **为什么单独一个类型**：识别结果里「哪些字段没识别出来」是**一等信息**
    —— 缺失字段必须标出来交人，**不能脑补**（prompt §八 第 5 点）。

    :param values: 字段 → 描述文本
    :param missing: 空值字段名
    :param vague: 「看不清」这类占位词命中的字段名
    """

    __slots__ = ("category", "category_issues", "missing", "usage", "vague", "values")

    def __init__(
        self,
        values: dict[str, str],
        *,
        missing: list[str] | None = None,
        vague: list[str] | None = None,
        usage: LLMUsage | None = None,
        category: str = "",
        category_issues: list[str] | None = None,
    ) -> None:
        self.values = dict(values)
        self.missing = list(missing or [])
        self.vague = list(vague or [])
        self.usage = usage
        #: M4 自判的品类（``上装``/``连体``/``下装``；空 = 未识别，按上装兜底）
        self.category = category
        #: 品类/字段归属异常（如「判下装却输出了 sleeve」）—— 不静默，交人
        self.category_issues = list(category_issues or [])

    def __getitem__(self, key: str) -> str:
        return self.values[key]

    def get(self, key: str, default: str = "") -> str:
        return self.values.get(key, default)

    def to_dict(self) -> dict[str, object]:
        """落盘形态（**含 usage**，沿 ADR-016 token/豆用量落盘要求）。"""
        payload: dict[str, object] = {
            "category": self.category,
            "category_issues": list(self.category_issues),
            "values": dict(self.values),
            "missing": list(self.missing),
            "vague": list(self.vague),
        }
        if self.usage is not None:
            payload["usage"] = self.usage.to_dict()
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> VisualAttrs:
        """从落盘形态读回。"""
        values = payload.get("values")
        if not isinstance(values, dict):
            values = {}
        return cls(
            {str(k): str(v) for k, v in values.items()},
            missing=[str(x) for x in _str_list(payload.get("missing"))],
            vague=[str(x) for x in _str_list(payload.get("vague"))],
            category=str(payload.get("category", "") or "").strip(),
            category_issues=[str(x) for x in _str_list(payload.get("category_issues"))],
        )

    @property
    def ok(self) -> bool:
        """所有字段都有可用值（无缺失、无模糊）？"""
        return not self.missing and not self.vague

    def __repr__(self) -> str:  # pragma: no cover —— 调试用
        return f"VisualAttrs(values={len(self.values)}, missing={self.missing}, vague={self.vague})"


def _str_list(raw: object) -> list[str]:
    """把任意值转成字符串列表（读落盘 JSON 时用）。"""
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw]


def detect_attr_issues(
    values: dict[str, str],
    *,
    fields: tuple[str, ...] | None = None,
) -> tuple[list[str], list[str]]:
    """检出**缺失**与**模糊**字段（**不脑补**，只标出来）。

    :param values: 字段 → 描述文本
    :param fields: 只检查这些字段（**默认 = 品类适用字段**）。
        ⚠️ **不检查不适用字段** —— 下装不查 ``collar``，否则会误报缺失。
    :return: ``(缺失字段名, 模糊字段名)``
    """
    missing: list[str] = []
    vague: list[str] = []
    for key in fields if fields is not None else COVER_VISION_ATTRS:
        text = str(values.get(key, "") or "").strip()
        if not text:
            missing.append(key)
        elif text.lower() in _VAGUE_MARKERS or text in _VAGUE_MARKERS:
            vague.append(key)
    return missing, vague


def _parse_attrs_json(raw: str) -> dict[str, str]:
    """解析识别输出 JSON（容忍 ```json 包裹 + 前后废话）。"""
    text = raw.strip()
    if text.startswith("```"):
        text = text[3:]
        if text.lower().startswith("json"):
            text = text[4:]
        if "```" in text:
            text = text.split("```")[0]
    text = text.strip().strip("`").strip()

    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise CoverError(f"视觉识别输出不是合法 JSON —— 模型返回：{raw[:300]}")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise CoverError(f"视觉识别 JSON 解析失败：{exc} —— 模型返回：{raw[:300]}") from exc
    if not isinstance(payload, dict):
        raise CoverError(f"视觉识别 JSON 根节点必须是对象 —— 模型返回：{raw[:300]}")
    return {str(k): str(v) for k, v in payload.items()}


def extract_visual_attrs(
    product_img: Path,
    torso_img: Path,
    *,
    category_hint: str = "",
    frame_type: str = "人台",
    model_id: str = "MiniMax-M4",
    max_tokens: int = 8000,
    reasoning_effort: str = "low",
) -> VisualAttrs:
    """**双图视觉识别** —— 商品图 + 直播人台帧 ⇒ 该款具体视觉属性（品类自判，任务八）。

    **为什么要双图**（ADR-041 决策 2，02 实测）：

    - 商品图是**挂衣架**拍的，看不出立体廓形 ⇒ 单商品图识别 ``silhouette``
      **必错成「直筒」**（图里根本没这个信息，再怎么仔细看也看不到）；
    - 直播切片里**有「衣服穿在人台」**的画面 ⇒ 能看出收腰 / 伞摆。

    ⇒ 商品图管平面细节，人台帧管立体廓形，**两者结合才完整**。

    **品类来源三层**（ADR-041 决策 2 修订 / 任务八）：

    1. M4 看图自判 ``category``（同一次识别调用内，不增加调用）；
    2. ``category_hint`` 画面语义软提示（来自 match ``video_description``，不调 LLM）；
    3. 判不出（空/非法）⇒ 不硬失败：按上装默认字段兜底 + 标异常交人。

    ⚠️ **识别文字只是辅助**（ADR-041 决策 3）—— **真正必须写死进 prompt 的是 ``silhouette``**。

    ⚠️ **款号 sku 不进 prompt**（禁传红线）—— 只传两张图。

    ⚠️ **``max_tokens`` 必须 ≥8000** —— 实测 2000 时 reasoning token 撞上限、
    content 返回空（ADR-007 代价表），哪怕只是要一段 JSON。

    :param product_img: 商品图（平面细节来源）
    :param torso_img: 直播人台帧（廓形来源）
    :param category_hint: 画面语义预判 hint（软提示；空 = 不提示）
    :param frame_type: 参考帧类型（``人台``/``挂拍``/``展开``/``其他``）
    :raises CoverError: 图片不存在 / LLM 调用失败 / 输出不是合法 JSON
    """
    from liveclip.match import MatchError, _b64_image, call_llm_with_usage

    prompt = build_vision_prompt(frame_type, category_hint=category_hint)

    for path, name in ((product_img, "商品图"), (torso_img, "人台帧")):
        if not path.exists():
            raise CoverError(f"{name}不存在：{path}")

    frame_label = "直播人台帧" if frame_type == "人台" else f"直播展示帧（{frame_type}）"
    parts: list[dict[str, Any]] = [
        {"type": "text", "text": prompt},
        {"type": "text", "text": "【图A 商品图】"},
        {"type": "image_url", "image_url": {"url": _b64_image(product_img)}},
        {"type": "text", "text": f"【图B {frame_label}】"},
        {"type": "image_url", "image_url": {"url": _b64_image(torso_img)}},
    ]
    try:
        raw, usage = call_llm_with_usage(
            parts,
            model_id=model_id,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
    except MatchError as exc:
        raise CoverError(f"视觉识别失败：{exc}") from exc

    payload = _parse_attrs_json(raw)
    raw_category = str(payload.get("category", "") or "").strip()
    category = _normalize_category(raw_category)
    issues: list[str] = []
    if category:
        fields = fields_for_category(category)
    else:
        # 兜底：判不出品类不硬失败 —— 按上装默认字段 + 标异常交人
        fields = fields_for_category("上装")
        issues.append(f"category 未识别（模型返回 {raw_category!r}）—— 按上装默认字段兜底交人核对")

    # 字段归属校验：不适用字段却输出了值 ⇒ 标异常，不静默
    foreign = [
        field
        for field in COVER_VISION_ATTRS
        if field not in fields and str(payload.get(field, "") or "").strip()
    ]
    if foreign:
        scope = f"品类={category}" if category else "category 未识别/按上装兜底"
        issues.append(f"{scope} 却输出了不适用字段：{', '.join(foreign)}（已忽略，交人核对）")

    values = {key: str(payload.get(key, "") or "").strip() for key in fields}
    missing, vague = detect_attr_issues(values, fields=fields)
    return VisualAttrs(
        values,
        missing=missing,
        vague=vague,
        usage=usage,
        category=category,
        category_issues=issues,
    )


#: **按识别结果拼装的封面 prompt 模板**（ADR-041 决策 3）。
#:
#: ⚠️ **每个字段写死具体值**（如「主色深灰黑」「门襟偏襟，领口右偏→斜线→下摆回前中」），
#: 不是「照参考图」泛指令 —— v3 手写死具体事实的做法，正是要自动化的对象。
#:
#: ⚠️ **保真清单按品类裁剪**（T47）—— 下装不写领型/门襟/袖子，连体不写裤腿。
COVER_PROMPT_FROM_ATTRS_TEMPLATE = """这是一件中式女装的商品图，是这款衣服的唯一标准。请以它为原型，生成一张竖版短视频封面图（9:16）。

【服装保真清单 —— 逐项严格照参考图，任何一项都不得改变】
{fidelity_list}
【不得添加参考图里没有的元素】
1. 参考图中没有的任何设计元素（额外领子/口袋/腰带/印花/多余扣件/配饰），一律不得添加。

【呈现要求】
1. 把衣服穿在无头人台（人体模型架）上，肩部撑开、袖子自然下垂，完整展示上身效果；
   衣服必须「穿起来」呈现，不得复刻参考图的挂衣架/平铺形态；
2. 衣服是画面主体；
3. 背景简洁暖色调，适度虚化，整体干净有高级感；
4. 顶部三分之一留出文字区，不得遮挡服装；
5. 画面中不得出现人物脸部或手。

【文案要求 —— 逐字照写，一个字都不能改】
1. 第一行（主标题，超大字号）：{title}
2. 第二行（副标题，中等字号）：{subtitle}

【版式要求】
1. 两行文字放画面上方三分之一，不得遮挡服装主体；
2. 主标题暖金色粗体大字加深色描边，副标题白色；
3. 主副标题字号层级明显拉开，手机小图主标题一眼看清；
4. 文字与背景足够对比度，必要时加深色衬底。

【禁止项】
1. 中文字必须完全正确，不得错字、乱码、缺笔画、繁简混用；
2. 不得添加上述两行之外的任何文字；
3. 服装款式、颜色、廓形、闭合方式严格照参考图，不得改变；
4. 不得把面料画成印花或刺绣质感。

不需要提案，请直接生成并输出图片。"""

#: **保真清单每行的口径**（字段 → 该行怎么写）。
#:
#: ⚠️ **逐字段写死**（不是「照参考图」泛指令）—— v3 手写死具体事实的做法，
#: 正是要自动化的对象。
_FIDELITY_LINE_TEMPLATES: dict[str, str] = {
    "color": "颜色：主色{color}，不得改色。",
    "silhouette": "廓形/版型（本款核心设计点）：{silhouette}，必须严格按这个宽窄变化走，不得改成直筒；",
    "fabric_texture": "面料质感：{fabric_texture}，不得画成印花或刺绣质感。",
    "hem": "下摆/裙摆/裤脚：{hem}。",
    "collar": "领型：{collar}，不得加立领、交领或任何参考图上没有的领子。",
    "placket": "门襟（本款核心设计点）：{placket}；必须严格按这条走势排列，不得画成其它形式。",
    "sleeve": "袖子：{sleeve}。",
    "embroidery": "刺绣：{embroidery}，如实还原刺绣位置、图案与颜色，不得省略或简化。",
    "fastening": "闭合方式：{fastening}，数量与排列路线照参考图。",
    "length": "长度：{length}。",
    "waist": "腰型/腰线：{waist}。",
    "leg": "裤腿/裙摆廓形：{leg}。",
}


def build_cover_prompt_template(category: str) -> str:
    """按品类渲染封面 prompt 模板（保真清单按适用字段裁剪）。

    ⚠️ **用 ``replace`` 而不是 ``format``** —— 保真清单里的 ``{color}``
    等字段占位符必须**原样保留**给最后一步填值，``format`` 会当场炸掉。

    :param category: ``上装`` / ``连体`` / ``下装`` / ``套装``
    :raises CoverError: 品类非法
    """
    fields = fields_for_category(category)
    lines = [f"{i}. {_FIDELITY_LINE_TEMPLATES[field]}" for i, field in enumerate(fields, start=1)]
    return COVER_PROMPT_FROM_ATTRS_TEMPLATE.replace("{fidelity_list}", "\n".join(lines))


def build_cover_prompt_from_attrs(
    attrs: VisualAttrs | dict[str, str],
    title: str,
    subtitle: str,
    *,
    category: str | None = None,
    frame_type: str = "人台",
) -> str:
    """把视觉识别结果**逐项填进**详细 prompt（ADR-041 决策 3 + T47/任务八 品类分派）。

    :param attrs: :func:`extract_visual_attrs` 的结果（或等价的字段 dict）
    :param title: 主标题（钩子）
    :param subtitle: 副标题
    :param category: 品类档位（``上装``/``连体``/``下装``/``套装``）—— 缺省取
        ``attrs.category``（M4 自判）；自判为空/非法时按 ``上装`` 兜底
    :raises CoverError: 文案缺失 / 文案命中合规红线 / 关键字段缺失 / 品类非法
    """
    title = title.strip()
    subtitle = subtitle.strip()
    if not title or not subtitle:
        raise CoverError("封面文案缺失 —— **不编造**")

    hits = scan_risk(f"{title} {subtitle}")
    if hits:
        raise CoverError("封面文案命中合规红线（**不静默改写**，需人决定）：" + "、".join(hits))

    if category is None or not str(category).strip():
        inferred = attrs.category if isinstance(attrs, VisualAttrs) else ""
        category = inferred or "上装"
    fields = fields_for_category(category)
    values = attrs.values if isinstance(attrs, VisualAttrs) else dict(attrs)
    missing, vague = detect_attr_issues(values, fields=fields)

    # ⚠️ **silhouette 缺失是硬失败** —— 商品图上没有这个信息，
    #    识别不出来就等于没有廓形约束 ⇒ 出图必然退化成直筒。
    if "silhouette" in missing or "silhouette" in vague:
        raise CoverError(
            "silhouette（廓形）未识别出来 —— 它只能来自直播人台帧，"
            "商品图上没有这个信息。**不脑补**：请换一张人台帧重试，"
            "或人工把廓形写进 prompt"
        )

    filled = {key: (str(values.get(key, "")).strip() or "（未识别）") for key in fields}
    template = build_cover_prompt_template(category)
    # ⚠️ **非人台帧不写「上身效果 / 袖子自然下垂」类表述**（prompt-03-v2-wrapup
    # 任务四第 3 点）—— 那些只对「穿在身上的轮廓」成立，挂拍/展开帧写了就是
    # 张冠李戴。仅替换这一句呈现要求，其余版式/保真清单不变。
    default_present_line = (
        "1. 把衣服穿在无头人台（人体模型架）上，肩部撑开、袖子自然下垂，完整展示上身效果；"
    )
    if category == "套装":
        # 套装档（任务十）：画半身 = 丢一件，必须整套上下半身完整呈现
        if frame_type != "人台":
            template = template.replace(
                default_present_line,
                "1. 把上衣+下装完整一套穿在无头人台（人体模型架）上，肩部撑开，"
                "上下半身都完整呈现（上衣与下装缺一不可），不能只画半身；",
            )
        else:
            template = template.replace(
                default_present_line,
                "1. 把上衣+下装完整一套穿在无头人台（人体模型架）上，肩部撑开、袖子自然下垂，"
                "上下半身都完整呈现（上衣与下装缺一不可），不能只画半身；",
            )
    elif frame_type != "人台":
        template = template.replace(
            default_present_line,
            "1. 把衣服穿在无头人台（人体模型架）上，肩部撑开、完整呈现服装整体轮廓；",
        )
    return template.format(
        title=title,
        subtitle=subtitle,
        **filled,
    )


#: **人台帧定位 prompt**（单一问题，低 token）。
#:
#: ⚠️ **只问一个问题** —— 「哪张是衣服穿在人台、遮挡最少」，
#: 不问别的（问多了模型会开始答非所问）。
TORSO_FRAME_PROMPT = """下面是同一段直播切片抽出的若干帧，每帧左上角有编号（F1、F2…）。

请按**分层判据**选出最适合作为「服装版型参考」的一帧，并给出它的类型。

【首选：人台】衣服完整穿在人台/模特身上：
1. 画面里能明显看到**一件完整的衣服**（不是空人台、不是花艺/背景特写、不是主播脸部特写）；
2. 衣服**穿在**人台或模特身上；
3. 领口、门襟、盘扣、袖子、下摆尽量都露出来，主体衣身没有被主播的手或身体大面积挡住；
4. 主体是这一件衣服（背景里出现别的衣服/陈列/花艺不算混入）。

【次选：挂拍 / 展开】如果没有「穿在人台/模特身上」的帧，可以退而选：
- **挂拍**：衣架挂拍、衣服整体可见、有自然轮廓，能看出肩到下摆的宽窄变化；
- **展开**：主播双手把衣服展开、完整展示版型轮廓的帧。
次选同样要求「一件完整衣服、主体衣身未被大面积遮挡」。

【边界口径 —— 以下不算排除】
- 主播的手只是扶着衣架、捏住袖口/下摆一角，或人站在画面一侧 ⇒ 不算遮挡，仍可选；
- 背景里有别的衣服/衣架/陈列 ⇒ 不算「别的款混进来」，只要主体衣服完整清晰即可。

【排除 —— 不得选】衣服揉皱或团在一起看不清轮廓、主体衣身被手/身体大面积遮住
（盖住前片或挡住整体）、局部特写（只拍到袖口/领口/面料一部分）——
这类帧不能判廓形，**宁可跳过也不选**。

只输出一行，不要任何解释：``帧编号|类型``
类型只能是：人台 / 挂拍 / 展开
例如：``F3|人台`` 或 ``F5|挂拍``
如果**所有帧**都属于上面的排除项（揉皱/大面积遮挡/局部特写），才输出 ``NONE``。

可用编号：{labels}
"""

#: 定位不到时的哨兵值（模型回「没有合格帧」）。
_TORSO_NONE = "NONE"

#: 帧类型枚举（prompt-03-v2-wrapup 任务四）。
TORSO_FRAME_TYPES = ("人台", "挂拍", "展开", "其他")


def locate_torso_frame(
    clip: Path,
    work_dir: Path,
    *,
    mode: str = "llm",
    cover_sec: float | None = None,
    frame_count: int = 6,
    model_id: str = "MiniMax-M4",
    max_tokens: int = 8000,
    reasoning_effort: str = "low",
    cols: int | None = None,
    cell: int = 300,
) -> tuple[Path | None, str | None]:
    """定位「服装版型参考帧」（ADR-041 决策 2 + prompt-03-v2-wrapup 任务四分层判据）。

    返回 ``(frame, frame_type)``：``frame_type ∈ {人台, 挂拍, 展开, 其他}``；
    找不到任何合格帧时返回 ``(None, None)``。

    **「谁挑」跟 mode 走**（T46 / ADR-038 决策 6 的延续）：

    | mode | 谁挑 | 成本 |
    |---|---|---|
    | ``manual`` | **人指认**（段2 填回的 ``cover_sec``） | **零 LLM** |
    | ``llm`` | **M4 挑**（抽帧拼编号网格 → 单问） | 约 3k token |

    ⚠️ **manual 档不是「没有帧」而是「帧由人给」** —— 与款号同源：
    段1 出候选帧 → 人挑一张 → 段2 填回秒数 ⇒ 这里直接用那张。
    **不许在 manual 档偷偷调 LLM**（manual 档的立身之本是零 LLM）。

    **为什么必须挑，不能随便取一帧**（02 实测）：切片里**不一定每帧都是人台**
    —— 实测 42 组候选帧里 f_001 是空人台、f_003/f_004 是主播讲话遮挡、
    只有 f_004/f_005 才看得清衣服 ⇒ **必须有「挑」这一步**。

    **流程**：等间隔抽 ``frame_count`` 帧 → 拼成**带编号**网格（编号 F1..Fn）
    → M4 单问挑一帧 → 返回该帧原图。

    ⚠️ **挑不出来就返回 ``None``**（不瞎猜、不静默用一张不合格的帧）——
    ``silhouette`` 只能来自人台帧，用错帧 = 廓形错 = 出图退化。

    ⚠️ **``max_tokens`` 必须 ≥8000** —— 实测 2000 时 reasoning token 撞上限、
    content 返回空（ADR-007 代价表），哪怕只是要一个编号。

    ⚠️ **本函数不挑「商品帧」** —— 它只管「人台帧」（轮廓来源）；
    商品图管平面细节，两者分工见 :data:`COVER_VISION_ATTRS`。

    :param clip: 直播切片
    :param work_dir: 中间产物目录（帧 + 网格 + stdout 留痕）
    :param mode: ``manual``（人指认）/ ``llm``（M4 挑）
    :param cover_sec: **manual 档的人指认秒数**（``match_result.json`` 的
        ``cover_sec``）；``llm`` 档忽略
    :param frame_count: llm 档抽几帧候选
    :return: ``(参考帧路径, frame_type)``；**没有任何合格帧时返回 ``(None, None)``**
    :raises CoverError: 视频探测失败 / 抽帧失败 / LLM 调用失败
    """
    from liveclip.core.ffmpeg import FfmpegError
    from liveclip.core.probe import ProbeError
    from liveclip.match import MatchError, build_frame_grid, call_llm_with_usage

    try:
        info = probe(clip)
    except ProbeError as exc:
        raise CoverError(f"切片探测失败：{exc}") from exc
    if info.duration_seconds <= 0:
        raise CoverError(f"切片时长非法：{clip}")

    if mode not in ("manual", "llm"):
        raise CoverError(f"人台帧定位 mode={mode!r} 非法（只支持 manual / llm）")

    frames_dir = work_dir / "torso_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    # ── manual 档：人指认的那张（零 LLM）────────────────────────────────
    if mode == "manual":
        if cover_sec is None:
            raise CoverError(
                "manual 档的人台帧必须由人指认 —— 请给 --cover-sec"
                "（match 段2 填回的秒数）。"
                "**manual 档不调 LLM 挑帧**（manual 档的立身之本是零 LLM）"
            )
        if cover_sec < 0 or cover_sec >= info.duration_seconds:
            raise CoverError(
                f"人台帧位置越界：sec={cover_sec:.3f}，片长 {info.duration_seconds:.3f}s"
            )
        out = frames_dir / f"manual_{cover_sec:.3f}.jpg"
        if not out.exists():
            try:
                run_ffmpeg(
                    [
                        "-ss",
                        f"{cover_sec:.3f}",
                        "-i",
                        str(clip),
                        "-frames:v",
                        "1",
                        "-q:v",
                        "2",
                        "-y",
                        str(out),
                    ],
                    timeout=300.0,
                )
            except FfmpegError as exc:
                raise CoverError(f"抽帧失败（{cover_sec:.3f}s）：{exc}") from exc
        # manual 档由人指认的帧默认按「人台」语义消费（保持既有文案口径）
        return (out, "人台") if out.exists() else (None, None)

    # ── llm 档：M4 挑 ──────────────────────────────────────────────────
    if frame_count <= 0:
        return (None, None)

    # 等间隔采样点（铺满全片，避免最后一帧越界）
    step = info.duration_seconds / frame_count
    secs = [min(info.duration_seconds - 0.001, i * step + step / 2.0) for i in range(frame_count)]

    frames: list[Path] = []
    for index, sec in enumerate(secs):
        out = frames_dir / f"f_{index + 1:03d}.jpg"
        if not out.exists():
            try:
                run_ffmpeg(
                    [
                        "-ss",
                        f"{sec:.3f}",
                        "-i",
                        str(clip),
                        "-frames:v",
                        "1",
                        "-q:v",
                        "2",
                        "-y",
                        str(out),
                    ],
                    timeout=300.0,
                )
            except FfmpegError as exc:
                raise CoverError(f"抽帧失败（{sec:.3f}s）：{exc}") from exc
        if out.exists():
            frames.append(out)

    if not frames:
        return (None, None)

    # 带编号的网格 —— **编号是模型回答的坐标系**，必须清晰可见
    grid = build_frame_grid(frames, work_dir / "torso_grid.jpg", cols=cols, cell=cell)
    labels = [f"F{i + 1}" for i in range(len(frames))]

    parts: list[dict[str, Any]] = [
        {"type": "text", "text": TORSO_FRAME_PROMPT.format(labels="、".join(labels))},
        {"type": "image_url", "image_url": {"url": _b64_image_local(grid)}},
    ]
    try:
        raw, _usage = call_llm_with_usage(
            parts,
            model_id=model_id,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
    except MatchError as exc:
        raise CoverError(f"人台帧定位失败：{exc}") from exc

    text = raw.strip()
    # 「NONE」或空输出 ⇒ 没有合格帧（宁可跳过，不瞎猜）
    if not text or _TORSO_NONE in text.upper():
        return (None, None)
    # frame_type：按枚举找（人台优先；模型只回编号时默认「其他」= 保守非人台）
    frame_type: str | None = None
    for candidate in TORSO_FRAME_TYPES:
        if candidate in text:
            frame_type = candidate
            break
    # 容忍模型回「F5|人台」「第5帧」这类变体
    digits = ""
    for ch in text:
        if ch.isdigit():
            digits += ch
        elif digits:
            break
    if not digits:
        return (None, None)
    index = int(digits) - 1
    if index < 0 or index >= len(frames):
        return (None, None)
    return frames[index], frame_type or "其他"


def _b64_image_local(path: Path) -> str:
    """图片转 data URL（复用 match 模块的既有实现，避免重复实现）。"""
    from liveclip.match import _b64_image

    return _b64_image(path)


def cover_lines(
    title: str,
    basis: list[dict[str, Any]] | None = None,
    *,
    model_id: str = "MiniMax-M3.1-Flash",
    max_tokens: int = 4000,
    reasoning_effort: str = "low",
) -> tuple[str, str]:
    """产出封面**两行文案**（ADR-040 决策 4：LLM 钩子生成）。

    ⚠️ **description 已退出封面文案链路**（ADR-039 决策 3）—— 它是带 basis 的
    可验证叙述句，切短语天然失效（group42 实锤切出 40 字废话）。

    ⚠️ **hashtags 也退出了**（ADR-040 决策 4 **输入来源演进**）—— hashtags 已
    回填成**账号级固定格**（香云纱/丝绸/新加坡/马来西亚 + 特有词），
    **不再承载卖点词** ⇒ 钩子的卖点线索改从 **basis**（主播原话）取。

    :param title: 款式名（``copy.json`` 的 title）
    :param basis: 卖点依据（``copy.json`` 的 basis）—— 主播原话要点
    :return: ``(主标题, 副标题)``
    :raises CoverError: 生成失败 / 合规命中（详见 :func:`generate_cover_copy`）
    """
    return generate_cover_copy(
        title,
        basis,
        model_id=model_id,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
    )


def build_cover_prompt(
    lines: tuple[str, str],
    *,
    fabric_term: str,
    visual_description: str = "",
    color_and_style: str = "",
    product_reference: bool = False,
) -> str:
    """拼装提示词全文（**两行**）。

    :param lines: :func:`cover_lines` 的二元组 ``(主标题, 副标题)``
    :param visual_description: **画面描述** —— **权威来源 = match 的
        ``video_description``**（ADR-043 决策 1）。空 ⇒ **不写画面描述**，
        只写面料（决策 3 兜底）。
    :param color_and_style: **已废弃**（ADR-043）—— chat 的段级描述，会张冠李戴。
        ⚠️ **仅当 ``visual_description`` 为空且显式传了它时才用**（兼容旧调用）；
        ⚠️ **默认不用**（红线 3：不退回 ``color_and_style``）。
    :param product_reference: **True = 参考图是 sku 商品图** ⇒ 加「第一眼大结构」
        保真清单（ADR-040 决策 3）；**False = 切片帧** ⇒ 不加清单
    :raises CoverError: 文案缺失或文案命中合规红线（**停，不改写**）

    ⚠️ **只扫文案，不扫提示词全文** —— 提示词模板里的
    「第一行（主标题…）」是**版式说明**，会被绝对化词表
    （``第一`` / ``最好``）误命中。合规红线约束的是**对外可见的文案内容**，
    模板本身是本项目写死的固定文本。
    """
    title, subtitle = lines
    if not title or not subtitle:
        raise CoverError("封面文案缺失 —— **不编造**")

    hits = scan_risk(f"{title} {subtitle}")
    if hits:
        raise CoverError("封面文案命中合规红线（**不静默改写**，需人决定）：" + "、".join(hits))

    # ⚠️ **画面描述 = match 的 video_description**（ADR-043 决策 1）。
    # ⚠️ **空 ⇒ 不写这一段**（决策 3 兜底）—— **不退回** chat 的
    # ``color_and_style``（那是另一个时刻的衣服，比没有更糟）。
    description = visual_description.strip()
    if not description:
        description = color_and_style.strip()
    description_block = f"，{description}" if description else ""

    return COVER_PROMPT_TEMPLATE.format(
        fabric_term=fabric_term or "服装",
        visual_description=description_block,
        reference_block=COVER_FIDELITY_BLOCK if product_reference else "",
        title=title,
        subtitle=subtitle,
    )


def pick_frame(
    video: Path,
    out_path: Path,
    *,
    cover_sec: float | None = None,
) -> Path:
    """按指定秒抽一帧（**物理量兜底已退役**，ADR-040 决策 2）。

    ⚠️ **cover_frame 已退役（任务九C）** —— 它曾是 match 在 trim15 前对**粗剪素材**
    抽帧的帧号，换算成秒在**精剪成片**上不同轴 ⇒ 张冠李戴（RES-048 §8.8）。
    任何路径都不得再把帧号换算成秒去 cover 抽帧。

    - ``cover_sec`` 给出 ⇒ 直接按**成片**秒抽（manual 档人挑候选帧后反查的成片秒数）
    - **``cover_sec`` 为 None ⇒ ``raise CoverError``**（报错交人工，**不自动挑帧**）

    ⚠️ **为什么退役物理量兜底**（v1 实锤）：「清晰度 + 稳定性」最高帧会挑到
    「空人台 + 花艺」帧（画面无衣服）⇒ 开拍据此虚构一件衣服。物理量分不清
    「花艺/空镜段 vs 商品段」（RES-038 §3 实测 5 个信号全失效）。

    **不做人脸/手部检测**（无依赖、也不可靠）；「去掉人脸和手」交给提示词。

    :param cover_sec: 封面帧秒数（**成片时间轴**，manual 档）
    :raises CoverError: 视频无法探测 / 未给秒数 / 帧秒越界 / 抽帧失败
    """
    try:
        info = probe(video)
    except ProbeError as exc:
        raise CoverError(f"视频探测失败：{exc}") from exc
    if info.duration_seconds <= 0:
        raise CoverError(f"视频时长非法：{video}")

    sec: float | None = float(cover_sec) if cover_sec is not None else None
    if sec is None:
        raise CoverError(
            "cover_sec 没给 —— **物理量兜底已退役**（v1 实锤挑到空人台帧导致虚构衣服，"
            "ADR-040 决策 2）；cover_frame 也已退役（任务九C，粗剪素材时间轴不用于成片抽帧）。"
            "请给成片时间轴上的封面帧秒数（manual 档 cover_sec）"
        )
    if sec < 0 or sec >= info.duration_seconds:
        raise CoverError(
            f"封面帧位置越界：sec={sec:.3f}，片长 {info.duration_seconds:.3f}s（{video}）"
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        [
            "-ss",
            f"{sec:.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            "-y",
            str(out_path),
        ],
        timeout=300.0,
    )
    if not out_path.exists():
        raise CoverError(f"抽帧失败：{out_path}")
    return out_path


def scale_cover(src: Path, dest: Path, *, width: int = 1080, height: int = 1920) -> Path:
    """把开拍出的图缩放到目标尺寸（默认 1080×1920）。

    **为什么缩放**：开拍出图尺寸不固定（实测 1024×1824 / 1152×2048），
    平台封面要求 9:16 且长边对齐 ⇒ 本地统一缩放（RES-006 §9 待拍板 #4）。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        [
            "-i",
            str(src),
            "-vf",
            f"scale={width}:{height}:flags=lanczos",
            "-q:v",
            "2",
            "-y",
            str(dest),
        ],
        timeout=300.0,
    )
    if not dest.exists():
        raise CoverError(f"封面缩放失败：{dest}")
    return dest


def generate_cover(
    frame: Path,
    prompt: str,
    dest: Path,
    *,
    work_dir: Path,
    timeout: float = 900.0,
    session_id: str = "",
) -> Path:
    """调开拍 ``chat`` 出图 → 下载 → 缩放 → 落到 ``dest``。

    **只调一次，不重试**（RES-006 §4：生成类意图首轮走提案审批，
    CLI 无 interrupt 句柄 ⇒ 提示词里前置「不需要提案」绕过；
    ⚠️ **跳过提案 = 免确认烧豆**，自动化前须补豆数上限，RES-006 §9 #5 未决）。

    :param session_id: **复用已有开拍会话**（不重调 chat ⇒ **不烧豆**）。
        给了就直接去该会话里取产物 URL；用于「chat 已出图但本地解析失败」的补救。
    :raises CoverError: CLI 失败 / 无产物 / 下载失败
    """
    work_dir.mkdir(parents=True, exist_ok=True)

    url = ""
    if session_id:
        url = _artifact_url_from_session(session_id)
    else:
        chat = subprocess.run(
            ["kaipai", "chat", "--image-file", str(frame), "-p", prompt],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if chat.returncode != 0:
            raise CoverError(
                f"kaipai chat 失败（退出码 {chat.returncode}）\n"
                f"stdout: {(chat.stdout or '')[-500:]}\nstderr: {(chat.stderr or '')[-500:]}"
            )
        stdout = chat.stdout or ""
        # 留痕：chat 的 stdout 结构不透明，出问题时要看原文
        with contextlib.suppress(OSError):
            (work_dir / "chat-stdout.log").write_text(stdout, encoding="utf-8")
        url = _artifact_url(stdout)
        if not url:
            # ⚠️ **chat 的 stdout 里不一定带产物 part**（实测：只带任务/会话事件）。
            # ⇒ 兜底：用 stdout 里的会话 ID 去 history-detail 取（**不重新出图、不烧豆**）。
            sid = _session_id(stdout)
            if sid:
                url = _artifact_url_from_session(sid)

    if not url:
        raise CoverError(
            "没找到图片产物 URL —— "
            "可能是走了提案确认点（提示词需含「不需要提案」），"
            "或产物 part 形态变了（用 kaipai history-detail -r <session> 核对）"
        )

    raw_dir = work_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    downloaded = _download(url, raw_dir)
    return scale_cover(downloaded, dest)


def _download(url: str, out_dir: Path) -> Path:
    """下载 artifact（``kaipai download``，读接口不扣费）。"""
    proc = subprocess.run(
        ["kaipai", "download", "--url", url, "--output-dir", str(out_dir)],
        capture_output=True,
        text=True,
        timeout=600.0,
        check=False,
    )
    if proc.returncode != 0:
        raise CoverError(
            f"kaipai download 失败（退出码 {proc.returncode}）\n"
            f"stderr: {(proc.stderr or '')[-500:]}"
        )

    # 优先读 CLI 自己的 JSON 回报（downloaded[].file）
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        for item in payload.get("downloaded", []) or []:
            path = Path(str(item.get("file", "")))
            if path.exists():
                return path

    files = sorted(
        p
        for p in out_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png")
    )
    if not files:
        raise CoverError(f"下载后目录里没有图片：{out_dir}")
    return files[0]


def _artifact_url(stdout: str) -> str:
    """从 CLI 输出里找**出图产物**的 URL。

    两种形态都要认（实测 2026-12-09）：

    | 形态 | 出处 | 特征 |
    |---|---|---|
    | ``artifacts[].parts[]`` | ``kaipai chat`` 的 ``execution.result`` | **无 role 字段** |
    | ``items[].parts[]`` + ``role=ROLE_AGENT`` | ``kaipai history-detail`` | 有 role |

    ⚠️ **必须排除输入帧回显**（RES-006 §4）：``history-detail`` 会把输入帧
    也列进 parts（挂在 ``ROLE_USER`` 上）⇒ 只取 ``ROLE_AGENT`` 的图片 part。
    ``artifacts`` 形态里只有产物，不含输入帧。
    """
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        url = _url_from_artifacts(payload) or _url_from_agent_parts(payload)
        if url:
            return url
    return ""


def _url_from_artifacts(payload: object) -> str:
    """找 ``artifacts[].parts[]`` 形态的图片产物 URL（``kaipai chat`` 的形态）。"""

    def walk(node: object) -> str:
        if isinstance(node, dict):
            artifacts = node.get("artifacts")
            if isinstance(artifacts, list):
                for artifact in artifacts:
                    if not isinstance(artifact, dict):
                        continue
                    for part in artifact.get("parts") or []:
                        if not isinstance(part, dict):
                            continue
                        if str(part.get("mediaType", "")).startswith("image/"):
                            url = str(part.get("url", "") or "")
                            if url.startswith("http"):
                                return url
            for value in node.values():
                found = walk(value)
                if found:
                    return found
        elif isinstance(node, list):
            for item in node:
                found = walk(item)
                if found:
                    return found
        return ""

    return walk(payload)


def _session_id(stdout: str) -> str:
    """从 CLI 输出里找会话 ID（``session_id`` / ``room_id``）。"""
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        found = _find_session_id(payload)
        if found:
            return found
    return ""


def _find_session_id(node: object) -> str:
    """递归找 ``session_id`` / ``room_id`` 字段。"""
    if isinstance(node, dict):
        for key in ("session_id", "room_id", "sessionId", "roomId"):
            value = node.get(key)
            if isinstance(value, str) and value:
                return value
        for value in node.values():
            found = _find_session_id(value)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_session_id(item)
            if found:
                return found
    return ""


def _artifact_url_from_session(session_id: str) -> str:
    """从**已有会话**里取图片产物 URL（``kaipai history-detail``，读接口不扣费）。

    **这是 chat 解析失败时的兜底** —— 服务端已出图并扣了豆，
    不该因为本地没解析出来就重新出图（重复扣费）。

    :raises CoverError: CLI 失败
    """
    proc = subprocess.run(
        ["kaipai", "history-detail", "-r", session_id],
        capture_output=True,
        text=True,
        timeout=120.0,
        check=False,
    )
    if proc.returncode != 0:
        raise CoverError(
            f"kaipai history-detail 失败（退出码 {proc.returncode}）\n"
            f"stderr: {(proc.stderr or '')[-500:]}"
        )
    return _artifact_url(proc.stdout or "")


def _url_from_agent_parts(payload: object) -> str:
    """在事件流里找 ROLE_AGENT 消息的图片 part URL。"""

    def walk(node: object) -> str:
        if isinstance(node, dict):
            role = node.get("role")
            parts = node.get("parts")
            if role == "ROLE_AGENT" and isinstance(parts, list):
                for part in parts:
                    if not isinstance(part, dict):
                        continue
                    if str(part.get("mediaType", "")).startswith("image/"):
                        url = str(part.get("url", "") or "")
                        if url.startswith("http"):
                            return url
            for value in node.values():
                found = walk(value)
                if found:
                    return found
        elif isinstance(node, list):
            for item in node:
                found = walk(item)
                if found:
                    return found
        return ""

    return walk(payload)
