"""封面生成（ADR-018 决策 3 + **ADR-040 封面整体方案**）：开拍 ``chat`` 出图 + **本地两行文案**。

**封面 = 吸引点击，不是展示细节**（ADR-040 决策 1）：
封面停留时间短，第一眼能看见的才值得强约束；细节（省道、偏移幅度、盘扣数量、
下摆弧度）既不必要、AI 也保不住（RES-006 §6 纹样失真天花板）。
⇒ 保真只到「第一眼大结构」，文案只求「钩子」，不追求 1:1 还原。

**画面来源（ADR-040 决策 2）**：**商品图参考（首选）+ 切片帧兜底**。

| 优先级 | 参考图 | 何时用 |
|---|---|---|
| 1（首选） | **sku 商品图** ``data/cache/feishu_img/<sku>.jpg`` | sku 在图库有图 |
| 2（兜底） | **切片帧**（``cover_frame`` 帧号 or ``cover_sec`` 秒抽帧） | sku 无商品图 |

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

from liveclip.copy import scan_risk
from liveclip.core.ffmpeg import run_ffmpeg
from liveclip.core.probe import ProbeError, probe
from liveclip.match import frame_no_to_sec

__all__ = [
    "COVER_BLACKLIST_TERMS",
    "COVER_COPY_PROMPT",
    "CoverError",
    "build_cover_prompt",
    "cover_lines",
    "generate_cover",
    "generate_cover_copy",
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

#: 钩子生成 prompt（ADR-040 决策 4）—— **完整模板，落地为代码常量，方便后续调**。
#:
#: ⚠️ **款号 sku 不进这个 prompt**（只传 title/hashtags，沿用数据外传红线）。
COVER_COPY_PROMPT = """你是短视频封面文案专家。给这条卖衣服的切片写封面主标题和副标题，唯一目标是让人想点进来。

款式：{title}
核心卖点：{hashtags_joined}

要求（逐条遵守）：
1. 主标题 = 钩子（痛点/结果/数字/反差/疑问，任选其一），6~12 字，写「最有冲突感或利益点」的那一句，不是写「这是什么」。
2. 副标题 = 补一个卖点或承诺，不超过 10 字。
3. 不出现技术术语（省、制版、工艺词这类客户看不懂的词）。
4. 不标题党到与内容脱节（钩子可以夸张，但不能说内容里根本没有的东西）。
5. 不要 AI 味（「惊艳」「一眼」「高级感」这类泛词一律不用）。
6. 主副标题都严格控制在字数上限内。

只输出 JSON，不要任何解释：{{"title": "...", "subtitle": "..."}}"""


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
    main = base / f"{sku.strip()}.jpg"

    if color and color.strip():
        variant = base / f"{sku.strip()}_{color.strip()}.jpg"
        if variant.exists():
            return variant
        # 变体图不存在 ⇒ 退回主图（不报错，主图仍可能是对的颜色）
        return main if main.exists() else None

    return main if main.exists() else None


def _filter_blacklist(hashtags: list[str]) -> list[str]:
    """滤掉品类/穿搭词与泛词，只留卖点词（ADR-039 决策 1）。

    ⚠️ **整词匹配，不做子串判断** —— 「省」是工艺卖点但也是高频字，
    子串判断会误杀（ADR-039 最可能错的地方 #2）。
    """
    blacklist = set(COVER_BLACKLIST_TERMS)
    out: list[str] = []
    for tag in hashtags:
        clean = tag.strip()
        if not clean or clean in blacklist:
            continue
        if clean not in out:
            out.append(clean)
    return out


def generate_cover_copy(
    title: str,
    hashtags: list[str],
    *,
    model_id: str = "MiniMax-M3.1-Flash",
    max_tokens: int = 4000,
    reasoning_effort: str = "low",
) -> tuple[str, str]:
    """调一次 **Flash** LLM 生成封面钩子文案（ADR-040 决策 4）。

    **为什么是 Flash 而不是 M4**：钩子是结构化输出（JSON），不需要旗舰推理；
    且封面是高频环节，用 Flash 边际成本≈0（RES-021 已实证 Flash+low 质量够用）。

    **输入**：``title``（款式名）+ ``hashtags``（**已过滤黑名单**的卖点词）。
    **输出**：``(主标题, 副标题)``。

    ⚠️ **款号 sku 不进 prompt**（禁传红线，只传 title/hashtags）。
    ⚠️ **合规**：生成结果**过 :func:`liveclip.copy.scan_risk`**，命中即停不改写。

    :raises CoverError: title 为空 / LLM 调用失败 / 返回不是合法 JSON /
        合规红线命中
    """
    from liveclip.match import MatchError, call_llm

    title = title.strip()
    if not title:
        raise CoverError("title 为空 —— 钩子生成需要款式名，**不编造**")

    selling_points = _filter_blacklist(hashtags)
    prompt = COVER_COPY_PROMPT.format(
        title=title,
        hashtags_joined="、".join(selling_points) if selling_points else "（无）",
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

【视频内容】主播展示一条{fabric_term}，{color_and_style}。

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

"""


def cover_lines(
    title: str,
    hashtags: list[str],
    *,
    model_id: str = "MiniMax-M3.1-Flash",
    max_tokens: int = 4000,
    reasoning_effort: str = "low",
) -> tuple[str, str]:
    """产出封面**两行文案**（ADR-040 决策 4：LLM 钩子生成）。

    ⚠️ **description 已退出封面文案链路**（ADR-039 决策 3）—— 它是带 basis 的
    可验证叙述句，切短语天然失效（group42 实锤切出 40 字废话）。

    :param title: 款式名（``copy.json`` 的 title）
    :param hashtags: 卖点词（``copy.json`` 的 hashtags）—— 内部过黑名单过滤
    :return: ``(主标题, 副标题)``
    :raises CoverError: 生成失败 / 合规命中（详见 :func:`generate_cover_copy`）
    """
    return generate_cover_copy(
        title,
        hashtags,
        model_id=model_id,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
    )


def build_cover_prompt(
    lines: tuple[str, str],
    *,
    fabric_term: str,
    color_and_style: str,
    product_reference: bool = False,
) -> str:
    """拼装提示词全文（**两行**）。

    :param lines: :func:`cover_lines` 的二元组 ``(主标题, 副标题)``
    :param product_reference: **True = 参考图是 sku 商品图** ⇒ 加「第一眼大结构」
        保真清单（ADR-040 决策 3）；**False = 切片帧** ⇒ 不加清单
    :raises CoverError: 文案缺失或文案命中合规红线（**停，不改写**）

    ⚠️ **只扫文案，不扫提示词全文** —— 提示词模板里的
    「第一行（主标题…）」「第二行」是**版式说明**，会被绝对化词表
    （``第一`` / ``最好``）误命中。合规红线约束的是**对外可见的文案内容**，
    模板本身是本项目写死的固定文本。
    """
    title, subtitle = lines
    if not title or not subtitle:
        raise CoverError("封面文案缺失 —— **不编造**")

    hits = scan_risk(f"{title} {subtitle}")
    if hits:
        raise CoverError("封面文案命中合规红线（**不静默改写**，需人决定）：" + "、".join(hits))

    return COVER_PROMPT_TEMPLATE.format(
        fabric_term=fabric_term or "服装",
        color_and_style=color_and_style or "细节可见",
        reference_block=COVER_FIDELITY_BLOCK if product_reference else "",
        title=title,
        subtitle=subtitle,
    )


def pick_frame(
    video: Path,
    out_path: Path,
    *,
    cover_frame: int | None = None,
    cover_sec: float | None = None,
    frame_interval: float = 1.0,
) -> Path:
    """按指定帧/秒抽一帧（**物理量兜底已退役**，ADR-040 决策 2）。

    **``cover_frame``（帧号，llm 档）与 ``cover_sec``（秒，manual 档）至少给一个**：

    - ``cover_frame`` 给出 ⇒ 帧号 → 秒的换算**由代码算**（F_n → 第 n-1 秒，
      与抽帧间隔一致），**不由模型报秒**
    - ``cover_sec`` 给出 ⇒ 直接按秒抽（manual 档人挑候选帧后由对话层 AI 反查的秒数）
    - **两个都 None ⇒ ``raise CoverError``**（报错交人工，**不自动挑帧**）

    ⚠️ **为什么退役物理量兜底**（v1 实锤）：「清晰度 + 稳定性」最高帧会挑到
    「空人台 + 花艺」帧（画面无衣服）⇒ 开拍据此虚构一件衣服。物理量分不清
    「花艺/空镜段 vs 商品段」（RES-038 §3 实测 5 个信号全失效）。

    **不做人脸/手部检测**（无依赖、也不可靠）；「去掉人脸和手」交给提示词。

    :param cover_frame: LLM 报的封面帧号（F_n，1 起）
    :param cover_sec: 封面帧秒数（manual 档）
    :param frame_interval: 抽帧间隔（秒）—— 帧号换算要用它，与 match 侧一致
    :raises CoverError: 视频无法探测 / 两参皆空 / 帧秒越界 / 抽帧失败
    """
    try:
        info = probe(video)
    except ProbeError as exc:
        raise CoverError(f"视频探测失败：{exc}") from exc
    if info.duration_seconds <= 0:
        raise CoverError(f"视频时长非法：{video}")

    sec: float | None = None
    if cover_frame is not None:
        sec = frame_no_to_sec(cover_frame, interval=frame_interval)
    elif cover_sec is not None:
        sec = float(cover_sec)

    if sec is None:
        raise CoverError(
            "cover_frame 与 cover_sec 都没给 —— **物理量兜底已退役**"
            "（v1 实锤挑到空人台帧导致虚构衣服，ADR-040 决策 2）。"
            "请给封面帧：llm 档给 cover_frame（帧号），manual 档给 cover_sec（秒）"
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
