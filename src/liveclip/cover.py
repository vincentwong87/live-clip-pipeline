"""封面生成（ADR-018 决策 3）：开拍 ``chat`` 出图 + **本地三行文案**。

**为什么是「开拍出图 + 本地写文案」**（RES-006 §7）：
开拍自主写出的文案是泛化词（「一眼惊艳的东方美学」），没有依据；
本地能从 ``copy.json`` 拿到**带 basis 的可验证事实**。
⇒ 画面交给开拍，文字本地写死。

**提示词精细度决定性**（RES-006 §2.2）：只说「要有点击欲望」的模糊提示词
**完全不出文字**。所以提示词必须写全：画面要求 + 逐字文案 + 版式 + 禁止项。

**三行文案的来源**（全部来自 ``copy.json``，**不生成新卖点**）：

| 行 | 来源 |
|---|---|
| 主标题 | ``title``（款式名，可验证事实） |
| 副标题 | ``description`` 首句里用「、」分隔的**工艺短语**前两个 |
| 小字 | ``hashtags`` 前两个（品类 + 面料标签） |

**合规红线**（RES-006 §7.1）：提示词要过 :func:`liveclip.copy.scan_risk` ——
功效宣称 / 宗教王室词 / 绝对化 / 寓意变功效 / 无源数字，
**命中即停该款，不静默改写**（ADR-016 决策 6）。

⚠️ **纹样失真无法避免**（RES-006 §6）：AI 生图无法保证商品图案一致，
「不得重绘/不得增减/不得移位」写进提示词也无效。**图文不符是已知风险**，
用户已暂时接受（RES-006 §9 待拍板 #2）。

⚠️ **自动选帧的局限**：本模块挑的是「清晰度 + 稳定性」最高的帧
（复用 :mod:`liveclip.frames`），**不做人脸/手部检测** ——
「主体完整、无人脸手」靠提示词里的「去掉人脸和手」由开拍处理。
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from pathlib import Path

from liveclip.copy import scan_risk
from liveclip.core.ffmpeg import run_ffmpeg
from liveclip.core.probe import ProbeError, probe
from liveclip.frames import measure_frame_quality, select_frames
from liveclip.match import frame_no_to_sec

__all__ = [
    "CoverError",
    "build_cover_prompt",
    "cover_lines",
    "generate_cover",
    "pick_frame",
    "scale_cover",
]


class CoverError(RuntimeError):
    """封面生成失败（合规命中 / CLI 失败 / 产物缺失）。"""


#: 提示词模板 —— 结构照 RES-006 §2.3 v3 实测通过的版本（可复用为模板）。
#: 三行文案用 ``{}`` 占位，逐字照写。
COVER_PROMPT_TEMPLATE = """这是一条{fabric_term}短视频里截取的一帧画面。请为它生成一张竖版短视频封面图（9:16）。

【视频内容】主播展示一条{fabric_term}，{color_and_style}。

【画面要求】
1. 主体是这条{fabric_term}，完整保留版型与面料质感；
2. 保留面料原有的光泽与垂感；
3. 去掉画面里的人脸和手，画面中不得出现任何人物；
4. 背景保持暖色调，可适度虚化，整体干净、有高级感。

【文案要求 —— 逐字照写，一个字都不能改】
1. 第一行（主标题，超大字号）：{title}
2. 第二行（副标题，中等字号）：{subtitle}
3. 第三行（小字）：{tagline}

【版式要求】
1. 三行文字全部放在画面上方三分之一的区域内，不得遮挡服装主体；
2. 主标题用暖金色粗体大字加深色描边，副标题用白色，小字用浅米色；
3. 主副标题字号层级必须明显拉开，在手机小图上主标题要一眼看清；
4. 文字与背景之间要有足够对比度，必要时加深色衬底。

【禁止项】
1. 中文字必须完全正确，不得出现错字、乱码、缺笔画或繁简混用；
2. 不得添加上述三行之外的任何文字；
3. 不得改变服装的款式与颜色；
4. 不得把面料质感画成印花或刺绣质感，面料必须是本身的织造质感。

不需要提案，请直接生成并输出图片。
"""


#: 短语切分用的连接词（顿号 / 逗号 / 「和」）。
_PHRASE_SEPARATORS = ("、", "，", "和")

#: 短语开头的**连接性前缀** —— 只在开头出现时剥掉。
#: 例：「面料经过薯莨汁煮练」→「薯莨汁煮练」。
#: ⚠️ **只认这几个词，不做通用分词** —— 剥错实词比不剥更糟。
_LEADING_CONNECTIVES = (
    "面料经过",
    "经过",
    "采用",
    "使用",
    "通过",
    "经由",
    "面料",
    "经",
    "以",
    "用",
)


def cover_lines(
    title: str,
    description: str,
    hashtags: list[str],
) -> tuple[str, str, str]:
    """从 ``copy.json`` 的三段素材提炼封面三行文案。

    **规则（确定性，不生成新卖点）**：

    - 主标题 = ``title`` 原文
    - 副标题 = ``description`` 首句切成短语，取**前两个**，用「 · 」连接；
      切分处为顿号 / 逗号 / 「和」，并剥掉短语开头的连接性前缀
      （「面料经过薯莨汁煮练」→「薯莜汁煮练」）
    - 小字 = ``hashtags`` 前两个，用「 · 」连接

    :return: ``(主标题, 副标题, 小字)``
    :raises CoverError: 素材为空（**不编造**）
    """
    title = title.strip()
    if not title:
        raise CoverError("title 为空 —— 文案未产出，**不编造**")

    sentence = description.strip().split("。")[0].strip()
    if not sentence:
        raise CoverError("description 为空 —— 无法提炼副标题，**不编造**")

    phrases = _split_phrases(sentence)
    if len(phrases) >= 2:
        subtitle = " · ".join(phrases[:2])
    elif phrases:
        subtitle = phrases[0]
    else:
        subtitle = sentence

    tags = [t.strip() for t in hashtags if t.strip()]
    tagline = " · ".join(tags[:2]) if tags else ""

    return (title, subtitle, tagline)


def _split_phrases(sentence: str) -> list[str]:
    """把一句话切成短语序列（去连接词、去空段）。"""
    parts = [sentence]
    for sep in _PHRASE_SEPARATORS:
        expanded: list[str] = []
        for part in parts:
            expanded.extend(part.split(sep))
        parts = expanded

    out: list[str] = []
    for part in parts:
        phrase = part.strip()
        if not phrase:
            continue
        for connective in _LEADING_CONNECTIVES:
            if phrase.startswith(connective) and len(phrase) > len(connective):
                phrase = phrase[len(connective) :].strip()
                break
        if phrase:
            out.append(phrase)
    return out


def build_cover_prompt(
    lines: tuple[str, str, str],
    *,
    fabric_term: str,
    color_and_style: str,
) -> str:
    """拼装提示词全文。

    :param lines: :func:`cover_lines` 的三元组
    :raises CoverError: 三行文案缺失或文案命中合规红线（**停，不改写**）

    ⚠️ **只扫三行文案，不扫提示词全文** —— 提示词模板里的
    「第一行（主标题…）」「第二行」是**版式说明**，会被绝对化词表
    （``第一`` / ``最好``）误命中。合规红线约束的是**对外可见的文案内容**，
    模板本身是本项目写死的固定文本。
    """
    title, subtitle, tagline = lines
    if not tagline:
        raise CoverError("hashtags 为空 —— 小字无从提炼，**不编造**")

    hits = scan_risk(" ".join(lines))
    if hits:
        raise CoverError("封面文案命中合规红线（**不静默改写**，需人决定）：" + "、".join(hits))

    return COVER_PROMPT_TEMPLATE.format(
        fabric_term=fabric_term or "服装",
        color_and_style=color_and_style or "细节可见",
        title=title,
        subtitle=subtitle,
        tagline=tagline,
    )


def pick_frame(
    video: Path,
    out_path: Path,
    *,
    cover_frame: int | None = None,
    frame_interval: float = 1.0,
) -> Path:
    """挑一帧并抽成 jpg。

    **优先用 LLM 选的封面帧**（ADR-038 决策 5）：match 三合一产出的 ``cover_frame``
    帧号 → 反推秒 → 抽那一帧。**帧号 → 秒的换算由代码算**（F_n → 第 n-1 秒，
    与抽帧间隔一致），**不由模型报秒**。

    **物理量选帧降级为兜底**：只有 ``cover_frame`` 缺失时才走
    「清晰度 + 稳定性」最高帧（原逻辑）。

    **不做人脸/手部检测**（无依赖、也不可靠）；「去掉人脸和手」交给提示词。

    :param cover_frame: LLM 报的封面帧号（F_n，1 起）。``None`` ⇒ 走物理量兜底
    :param frame_interval: 抽帧间隔（秒）—— 帧号换算要用它，与 match 侧一致
    :raises CoverError: 视频无法探测 / 选帧失败 / 抽帧失败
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
        if sec is not None and sec >= info.duration_seconds:
            # 帧号超出片长 ⇒ LLM 报了个不存在的帧 ⇒ 退回物理量兜底，不静默用错帧
            sec = None

    if sec is None:
        try:
            qualities = measure_frame_quality(
                video, start=0.0, end=info.duration_seconds
            )
        except Exception as exc:  # frames 模块抛的是 QualityError
            raise CoverError(f"选帧失败：{exc}") from exc

        picked = select_frames(qualities, top_n=1)
        if not picked:
            raise CoverError(f"选不出可用帧：{video}")
        sec = picked[0].sec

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
