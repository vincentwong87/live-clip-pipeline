"""LLM 款匹配（ADR-007 决策 1、5）。

**一次调用**判定整段视频的款，不逐帧、不逐候选（ADR-007 决策 5）：
多帧拼成**一张**帧拼图，候选拼图按 48 格/页分页。

**四条硬约束**（ADR-007 决策 2、3、4）：
① 不阻塞主流程，失败只影响款号字段；
② 可开关，关闭时零开销零副作用；
③ 本地优先缓存；
④ 批量一次调用，禁止逐帧/逐候选。

**⚠️ ``max_tokens`` 必须 ≥8000** —— 实测 3000 时 reasoning token 撞上限、
推理被截断、content 返回空（ADR-007 代价表）。

**数据外传边界**（spec §4.1「业务数据不外传（所有云端服务）」）：
可外传 = 品类、材质、版型、穿着场景、季节；禁止外传 = 款号、价格、成本、
销量、利润、账号、供应商。**适用所有云端服务，不只开拍。**
⇒ 本模块在**组装请求时**就把禁传字段挡在 prompt 之外 ——
"不能靠人记得"（spec §4.1 原话）。

纯计算 + 网络模块：不含落盘逻辑。
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "Confirmed",
    "FrameMatch",
    "MatchError",
    "NeedsConfirm",
    "SkuAssignment",
    "build_candidate_grid",
    "build_frame_grid",
    "match_frames",
    "parse_match_response",
]

#: 禁传字段的关键词（spec §4.1）。出现在要发给模型的文本里就替换掉。
FORBIDDEN_FIELDS: tuple[str, ...] = (
    "款号",
    "价格",
    "成本",
    "销量",
    "利润",
    "账号",
    "供应商",
    "国内价格",
)

#: 候选拼图每页格数（ADR-007 决策 5：48 格/页）
CANDIDATES_PER_PAGE = 48


class MatchError(RuntimeError):
    """匹配失败。**不影响主流程** —— 款号字段留空即可（ADR-007 决策 2）。"""


@dataclass(frozen=True, slots=True)
class Confirmed:
    """已确认的款号归属。

    ADR-008 决策 2：代数类型区分「待确认」，不用 ``str | None + bool``。
    下游只收 ``Confirmed``，拿到 ``NeedsConfirm`` 时 mypy 直接报错。
    """

    sku: str


@dataclass(frozen=True, slots=True)
class NeedsConfirm:
    """有候选但不足以确认 —— 交人工在审核时选。

    :param candidates: Top-N 候选（款号, 分数），按分数降序
    """

    candidates: tuple[tuple[str, float], ...]


#: 款号归属的代数类型
SkuAssignment = Confirmed | NeedsConfirm


@dataclass(frozen=True, slots=True)
class FrameMatch:
    """一次匹配的结论。

    :param sec: 该结论对应的视频时间（秒）
    :param assignment: 款号归属（已确认 / 待确认）
    :param confidence: 模型自报置信度（高/中/低）。**不可靠** ——
        ADR-007 代价表：实测四次都回「高」，无校准依据
    :param raw_output: 模型原始输出（留档，便于事后核对）
    """

    sec: float
    assignment: SkuAssignment
    confidence: str
    raw_output: str

    def to_dict(self) -> dict[str, Any]:
        assignment: dict[str, Any]
        if isinstance(self.assignment, Confirmed):
            assignment = {"status": "confirmed", "sku": self.assignment.sku}
        else:
            assignment = {
                "status": "needs_confirm",
                "candidates": [
                    {"sku": sku, "score": score} for sku, score in self.assignment.candidates
                ],
            }
        return {
            "sec": round(self.sec, 3),
            "assignment": assignment,
            "confidence": self.confidence,
            "raw_output": self.raw_output[:2000],
        }


# ══════════════════════════════════════════════════════════════════════════
# Prompt（ADR-007 决策 1 的关键设计）
# ══════════════════════════════════════════════════════════════════════════

MATCH_PROMPT = """你是服装商品匹配专家。

【任务】
图A 是从一段直播/展示视频里抽取的若干帧（按时间顺序 F1-F6），展示的是同一件（或少数几件）服装。
图B 是商品图库的候选主图，每张左上角有编号（字母）。

请找出：图A 中展示的服装，对应图B 中的哪一个编号？

【判断依据】
- 面料图案（条纹/提花/刺绣/印花）是最强特征，优先级最高
- 其次是颜色组合
- 再次是款式廓形（领型、袖型、长度）
- 忽略：模特姿势、背景、灯光色差、图像清晰度、图库图上的文案横幅/水印/二维码
- 注意：图库图可能是"营销拼贴图"，含文案和多个小图，要从中识别商品主体
- 人台展示与真人穿着会造成长度视觉差，不要仅因长度不同就否定

【输出】
严格输出 JSON，不要其他文字：
{"视频中商品描述":"","候选编号":[""],"置信度":"高/中/低","理由":"","若无匹配":false}"""


def _b64_image(path: Path) -> str:
    """把图片转成 data URL。"""
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    payload = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{payload}"


def _sheets_dir(tmp_root: Path) -> Path:
    """拼图落盘目录。"""
    target = tmp_root / "match_sheets"
    target.mkdir(parents=True, exist_ok=True)
    return target


def build_frame_grid(
    frame_paths: Sequence[Path],
    out: Path,
    *,
    cols: int = 6,
    cell: int = 300,
) -> Path:
    """把多帧拼成**一张**帧拼图（ADR-007 决策 5）。

    :param frame_paths: 帧图片路径，按时间升序
    :param out: 产出路径
    """
    if not frame_paths:
        raise MatchError("帧列表为空")
    _tile(
        [(f"F{i + 1}", p) for i, p in enumerate(frame_paths)],
        out,
        cols=cols,
        cell=cell,
    )
    return out


def build_candidate_pages(
    candidates: Sequence[tuple[str, Path]],
    out_dir: Path,
    *,
    cols: int = 8,
    cell: int = 230,
    per_page: int = CANDIDATES_PER_PAGE,
) -> tuple[tuple[Path, ...], dict[str, str]]:
    """把候选图拼成**分页**候选拼图，编号与款号脱钩（防答案泄漏）。

    **一次构建、多次复用** —— 候选图库是全量共享的，
    每个片段都重建一遍纯属浪费（实测 168 张 × 10 段 = 10 倍重复渲染，
    且并发占用内存会打爆）。

    ⚠️ **编号全局唯一**：跨页连续编号（``A``…``Z``，``AA``…），
    所以「第1页-L」「第2页-FB」这种带页码的返回也能对上号。

    :param candidates: ``(款号, 图片路径)`` 列表
    :param out_dir: 拼图落盘目录
    :return: ``(各页拼图路径, {编号: 款号})``
    """
    if not candidates:
        raise MatchError("候选列表为空")

    codes: dict[str, str] = {}
    pages: list[Path] = []

    for page_index in range(0, len(candidates), per_page):
        chunk = candidates[page_index : page_index + per_page]
        # 字母编号，**不暴露款号** —— 模型只该看图，不该看到答案
        tiles: list[tuple[str, Path]] = []
        for offset, (sku, path) in enumerate(chunk):
            absolute = page_index + offset
            label = _letter_label(absolute)
            codes[label] = sku
            tiles.append((label, path))
        page = out_dir / f"cand_p{page_index // per_page + 1}.jpg"
        _tile(tiles, page, cols=cols, cell=cell)
        pages.append(page)

    return tuple(pages), codes


def _letter_label(index: int) -> str:
    """0→A, 25→Z, 26→AA, 27→AB …（跨页全局连续）。"""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if index < 26:
        return alphabet[index]
    first = alphabet[index // 26 - 1]
    second = alphabet[index % 26]
    return first + second


def build_candidate_grid(
    candidates: Sequence[tuple[str, Path]],
    out: Path,
    *,
    cols: int = 8,
    cell: int = 230,
) -> tuple[Path, dict[str, str]]:
    """把候选图拼成一张候选拼图，**编号与款号脱钩**（防答案泄漏）。

    :param candidates: ``(款号, 图片路径)`` 列表
    :param out: 产出路径
    :return: ``(拼图路径, {编号: 款号})``
    """
    pages, codes = build_candidate_pages(candidates, out.parent, cols=cols, cell=cell)
    return pages[0], codes


def _tile(tiles: Sequence[tuple[str, Path]], out: Path, *, cols: int, cell: int) -> None:
    """拼图（用 ffmpeg 拼，标注用 drawtext）。

    **不引 Pillow/numpy** —— 用 ffmpeg 拼，标注用 drawtext。

    **三个坑（都踩过）**：

    1. ``tile`` 滤镜只吃**一路**输入 —— 多路要先 concat 再 tile，
       否则报 "More input link labels specified for filter 'tile'"。
    2. concat 滤镜要求所有输入参数一致，真实图库图（jpeg/png 混合、尺寸各异）
       会报 ``-22 Invalid argument``。⇒ **先统一转成同尺寸 PNG**。
    3. ``pad`` 会留下非 1:1 的 SAR，concat 会因 SAR 不匹配拒绝连接：
       ``Input link ... parameters (size 230x230, SAR 7199:7215) do not match
       ... (230x230, SAR 1:1)``。⇒ **必须显式 ``setsar=1``**，
       否则拼出来的图只有前几格、后面全白。

    顺序：**归一化转码（scale+pad+setsar）→ drawtext 标号 → concat → tile**。
    """
    import subprocess
    import tempfile

    ffmpeg = _ffmpeg_binary()
    out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="tilepng_") as tmp:
        tmpdir = Path(tmp)
        prepared: list[Path] = []

        for index, (label, path) in enumerate(tiles):
            # ① 统一尺寸、编码与 SAR（消解混合输入与 SAR 不匹配）
            scaled = tmpdir / f"s{index:03d}.png"
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-i",
                    str(path),
                    "-vf",
                    f"scale={cell}:{cell}:force_original_aspect_ratio=decrease,"
                    f"pad={cell}:{cell}:(ow-iw)/2:(oh-ih)/2:color=black,"
                    "setsar=1",
                    "-y",
                    str(scaled),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise MatchError(f"拼图素材缩放失败: {path.name}\n{proc.stderr[-300:]}")

            # ② 加编号标签（drawtext 不可用时退回无标签版本，不让整条链路挂掉）
            labelled = tmpdir / f"l{index:03d}.png"
            drawtext = (
                f"drawtext=text='{label}':x=6:y=4:fontsize=28:"
                "fontcolor=white:box=1:boxcolor=black@0.8:boxborderw=4"
            )
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-i",
                    str(scaled),
                    "-vf",
                    drawtext,
                    "-y",
                    str(labelled),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            prepared.append(labelled if proc.returncode == 0 else scaled)

        # ③ concat → tile
        count = len(prepared)
        inputs: list[str] = []
        for src_path in prepared:
            inputs += ["-i", str(src_path)]
        concat_inputs = "".join(f"[{i}:v]" for i in range(count))
        rows = (count + cols - 1) // cols
        filter_complex = (
            f"{concat_inputs}concat=n={count}:v=1:a=0[cat];"
            f"[cat]tile={cols}x{rows}:padding=8:margin=8:color=white[out]"
        )
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-loglevel",
                "error",
                *inputs,
                "-filter_complex",
                filter_complex,
                "-map",
                "[out]",
                "-frames:v",
                "1",
                "-q:v",
                "3",
                "-y",
                str(out),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise MatchError(f"拼图失败\n{proc.stderr[-500:]}")


def _ffmpeg_binary() -> str:
    override = os.environ.get("LIVE_CLIP_FFMPEG")
    if override:
        return override
    try:
        import imageio_ffmpeg
    except ImportError as exc:  # pragma: no cover
        raise MatchError("imageio-ffmpeg 未安装，无法拼图") from exc
    return str(imageio_ffmpeg.get_ffmpeg_exe())


def sanitize_for_llm(text: str) -> str:
    """把禁传字段从要外发的文本里去掉（spec §4.1）。

    **「不能靠人记得」** —— 拦截点在代码里，不在提示词里。
    款号、价格、成本、销量、利润、账号、供应商一律不外传。
    """
    out = text
    for field in FORBIDDEN_FIELDS:
        out = re.sub(rf"{re.escape(field)}\s*[:：]?\s*[^\s,，。；;]*", "", out)
    return out


def _normalize_label(raw: str) -> str:
    """归一化模型给的候选编号。

    **实测模型会带页码前缀** —— 候选分页（48 格/页）后模型可能回
    ``"第1页-L"`` 而非 ``"L"``。两种都要能对上号。

    :param raw: 模型给的编号
    :return: 纯标签（如 ``"L"``），去掉页码前缀
    """
    text = str(raw).strip().upper()
    if "-" in text:
        # "第1页-L" → "L"；"P1-L" → "L"
        text = text.rsplit("-", 1)[-1]
    # 去掉可能残留的中文/数字前缀
    text = re.sub(r"^[第页\d\s]+", "", text)
    return text.strip()


def parse_match_response(
    raw: str,
    codes: dict[str, str],
    *,
    top_candidates: int = 3,
) -> tuple[SkuAssignment, str]:
    """解析模型输出 → 款号归属。

    **判定规则**（ADR-007 决策 1 + spec §3.8）：

    | 模型输出 | 归属 |
    |---|---|
    | 有明确匹配 + 置信度高 | :class:`Confirmed` |
    | 有候选但不足以确认 | :class:`NeedsConfirm`（Top-N） |
    | ``若无匹配`` = true | **无归属**（不进候选） |

    **代价不对称，所以宁可偏高**（spec §3.8）：判定严了 → 落到候选让用户确认
    （费时间但安全）；判定松了 → 自动采纳错款，成片挂错款，代价大得多。

    **不做硬阈值自动采纳**（ADR-007）：置信度不可靠（实测四次都回「高」）。
    """
    payload = _extract_json(raw)
    if payload is None:
        raise MatchError(f"模型输出无法解析为 JSON：{raw[:200]}")

    confidence = str(payload.get("置信度", "") or "")
    no_match = bool(payload.get("若无匹配", False))

    picked = payload.get("候选编号") or []
    if isinstance(picked, str):
        picked = [picked]
    labels = [_normalize_label(p) for p in picked if str(p).strip()]

    if no_match or not labels:
        # 「无匹配」→ 不给候选（否则 Top3 永远是三个错误选项，白费用户时间）
        return NeedsConfirm(candidates=()), confidence

    skus: list[tuple[str, float]] = []
    seen: set[str] = set()
    for index, label in enumerate(labels):
        sku = codes.get(label)
        if sku is None or sku in seen:
            continue
        seen.add(sku)
        # 第一个候选权重最高
        skus.append((sku, 1.0 / (index + 1)))

    if not skus:
        return NeedsConfirm(candidates=()), confidence

    if len(skus) == 1 and confidence in ("高", "中"):
        return Confirmed(sku=skus[0][0]), confidence

    return NeedsConfirm(candidates=tuple(skus[:top_candidates])), confidence


def _extract_json(raw: str) -> dict[str, Any] | None:
    """从模型输出里抠出 JSON。"""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _model_config(model_id: str) -> tuple[str, str]:
    """取模型端点与凭据。

    凭据从 ``~/.workbuddy/models.json`` 读 —— **不硬编码、不落盘**
    （与 PoC ``minimax_client.py`` 一致）。
    """
    import json as _json
    from pathlib import Path as _Path

    models_file = _Path.home() / ".workbuddy" / "models.json"
    if not models_file.exists():
        raise MatchError(f"找不到 {models_file}，无法取模型凭据。请确认模型已配置（含 apiKey）")
    try:
        models = _json.loads(models_file.read_text(encoding="utf-8"))
    except (OSError, _json.JSONDecodeError) as exc:
        raise MatchError(f"读取模型配置失败: {exc}") from exc

    for entry in models:
        if entry.get("id") == model_id:
            api_key = str(entry.get("apiKey", ""))
            if not api_key:
                raise MatchError(f"模型 {model_id} 没有 apiKey")
            return str(entry.get("url", "")), api_key

    raise MatchError(f"模型配置里找不到 {model_id}")


def call_llm(
    parts: Sequence[dict[str, Any]],
    *,
    model_id: str = "MiniMax-M4",
    max_tokens: int = 8000,
    timeout: float = 300.0,
) -> str:
    """调一次 LLM，返回文本内容。

    **只发一次**（ADR-007 决策 5）。``max_tokens`` 默认 8000 ——
    实测 3000 时 reasoning token 撞上限、content 返回空。

    :raises MatchError: 调用失败 / 返回空
    """
    import httpx

    url, api_key = _model_config(model_id)
    body = {
        "model": model_id,
        "messages": [{"role": "user", "content": list(parts)}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
    }
    try:
        resp = httpx.post(
            url,
            json=body,
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
    except Exception as exc:
        raise MatchError(f"调用 LLM 失败: {exc}") from exc

    if resp.status_code != 200:
        raise MatchError(f"调用 LLM 失败：HTTP {resp.status_code} {resp.text[:300]}")

    try:
        payload = resp.json()
    except ValueError as exc:
        raise MatchError(f"LLM 响应不是 JSON: {exc}") from exc

    content = (payload.get("choices") or [{}])[0].get("message", {}).get("content", "")
    if not content:
        finish = (payload.get("choices") or [{}])[0].get("finish_reason", "")
        raise MatchError(
            f"LLM 返回空内容（finish_reason={finish}）。"
            "若 finish_reason=length，说明 max_tokens 撞上限 —— "
            "ADR-007 要求 max_tokens ≥8000"
        )
    return str(content)


def match_frames(
    frame_paths: Sequence[Path],
    candidates: Sequence[tuple[str, Path]],
    *,
    tmp_root: Path,
    model_id: str = "MiniMax-M4",
    max_tokens: int = 8000,
    top_candidates: int = 3,
    candidate_pages: tuple[Path, ...] | None = None,
    codes: dict[str, str] | None = None,
) -> FrameMatch:
    """**一次调用**判定整段的款号归属。

    :param frame_paths: 帧拼图素材（已预筛）
    :param candidates: ``(款号, 图片路径)`` 候选
    :param tmp_root: 拼图落盘根（调用方负责清理）
    :param candidate_pages: **预先构建好的候选分页**。全量候选图库对所有片段是共享的，
        传进来可避免每段重建一遍（实测 168 张 × 10 段 = 10 倍重复渲染）
    :param codes: 与 ``candidate_pages`` 对应的 ``{编号: 款号}`` 映射
    :raises MatchError: 调用失败或输出不可解析
    """
    if not frame_paths or not candidates:
        raise MatchError("帧或候选为空，无法匹配")

    sheets = _sheets_dir(tmp_root)
    frame_grid = build_frame_grid(frame_paths, sheets / "frames.jpg")

    if candidate_pages is None or codes is None:
        candidate_pages, codes = build_candidate_pages(candidates, sheets)
    all_codes = dict(codes)

    parts: list[dict[str, Any]] = [
        {"type": "text", "text": sanitize_for_llm(MATCH_PROMPT)},
        {"type": "text", "text": "【图A 视频帧】"},
        {"type": "image_url", "image_url": {"url": _b64_image(frame_grid)}},
    ]
    for index, page in enumerate(candidate_pages):
        parts.append({"type": "text", "text": f"【图B 候选商品图 第{index + 1}页】"})
        parts.append({"type": "image_url", "image_url": {"url": _b64_image(page)}})

    raw = call_llm(parts, model_id=model_id, max_tokens=max_tokens)
    assignment, confidence = parse_match_response(raw, all_codes, top_candidates=top_candidates)
    return FrameMatch(
        sec=0.0,
        assignment=assignment,
        confidence=confidence,
        raw_output=raw,
    )
