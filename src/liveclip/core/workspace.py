"""落盘路径派生。

STD-004 §1 的三条硬规定：

1. **只到目录层，不到文件名** —— 文件名规则（``<unit_id>.mp4`` / ``f_%04d.jpg`` /
   ``<起>-<止>``）属各步骤的业务语义，由步骤自己拼。
2. **不派生当前用不到的目录** —— 需要时再加一行属性。
3. **无行为、无校验、不建目录** —— 目录创建由写入方 ``mkdir(parents=True, exist_ok=True)``
   负责。若 ``Workspace`` 顺手建目录，会让只读步骤产生副作用。

ADR-003 决策 3 挂载点 1：路径由 ``Workspace`` 对象派生，改布局只改一处。

**3.0 生命周期分层**（ADR-060，2026-12-29）—— ``data/`` 顶层按生命周期分层，
来源降级为 ``session_id``（= **unit_id**，带平台前缀）的前缀：

- TikTok（单段）：``unit_id = tt_<replayId>`` → 目录单层 ``<unit>/``；
- 快手（两段，商品→回放，ADR-058 决策 2）：``unit_id = ks_<itemId>_<videoId>``
  → 目录**两层** ``ks_<itemId>/<videoId>/``（unit_id 里第二个 ``_`` = 目录的 ``/``）。

```
data/raw/<unit_dir>/             原始素材（不可变，只增不删）
data/work/<unit_dir>/            过程数据（可重算，可安全清理）
  segments/ audio/ unmatched/ clips/ recut/
data/output/<unit_dir>/          成片（交付物，要备份；原 clips/_packaged/）
data/ledger/ reports/ cache/ assets/ archive/   全局状态（不变）
```

⚠️ **``session_id`` 语义 = 落盘单位 ID（unit_id）**，不是开拍（kaipai）LLM
会话 ID —— ``cover.py`` / ``package.py`` 里的 ``session_id`` 参数是开拍会话 ID，
那是另一个概念，两者无关（改这两个模块时勿混）。

**账本不内聚**（plan §6.1 修正了 spec §2.2.1 的原文）：``data/ledger/`` 保持全局 ——
查重（N-9）/ 上传幂等 / 删除回填（D-3）三个下游全是**跨场**的，按场次内聚会查不全。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "PREFIX_PLATFORMS",
    "UNIT_PLATFORMS",
    "UnitKey",
    "Workspace",
    "iter_work_units",
    "make_unit_id",
    "parse_unit_id",
    "parse_unit_key",
    "remap_legacy_path",
    "resolve_unit_id",
]

#: 平台 → unit_id 前缀（ADR-060 决策 2：来源降级为前缀）
UNIT_PLATFORMS: dict[str, str] = {"tiktok": "tt", "kuaishou": "ks"}
#: 前缀 → 平台（parse_unit_id 用）
PREFIX_PLATFORMS: dict[str, str] = {v: k for k, v in UNIT_PLATFORMS.items()}


@dataclass(frozen=True, slots=True)
class UnitKey:
    """``unit_id`` 的拆解结果（ADR-058 决策 2：快手两段、TikTok 单段）。

    :param platform: ``tiktok`` / ``kuaishou``；无合法前缀（如测试用 ``s1``）为空串
    :param item_id: 快手第一段 = 商品 ID（``itemId``）；TikTok / 无前缀为空串
    :param source_id: 平台原始 ID（TikTok = replayId；快手 = videoId）
    """

    platform: str
    item_id: str
    source_id: str


def make_unit_id(platform: str, source_id: str, *, item_id: str = "") -> str:
    """组装 ``unit_id``（ADR-058 决策 2）：

    - TikTok：``tt_<source_id>``（单段：场次即主键）；
    - 快手：``ks_<item_id>_<source_id>``（两段：商品主键 + 回放子项，**要求 item_id**）。

    已带合法前缀的值原样返回（幂等）。
    """
    source_id = source_id.strip()
    item_id = item_id.strip()
    prefix, sep, rest = source_id.partition("_")
    if sep and prefix in PREFIX_PLATFORMS and rest:
        return source_id
    try:
        code = UNIT_PLATFORMS[platform]
    except KeyError as exc:
        raise ValueError(f"未知平台 {platform!r}（已实现：{sorted(UNIT_PLATFORMS)}）") from exc
    if platform == "kuaishou":
        if not item_id or item_id == "0":
            raise ValueError(
                f"快手的 unit_id 需要 item_id（ks_<itemId>_<videoId>）—— item_id={item_id!r} 不合法"
            )
        return f"{code}_{item_id}_{source_id}"
    return f"{code}_{source_id}"


def parse_unit_key(unit_id: str) -> UnitKey:
    """拆 ``unit_id`` → :class:`UnitKey`（平台 / 商品 ID / 原始 ID）。

    - ``tt_<replayId>`` → ``(tiktok, "", replayId)``；
    - ``ks_<itemId>_<videoId>`` → ``(kuaishou, itemId, videoId)``；
    - 旧形态 ``ks_<videoId>``（迁移前单段，无商品段）→ ``(kuaishou, "", videoId)``
      （只用于兼容读取历史数据，新写入一律两段）；
    - 无合法前缀（如测试用 ``s1``）→ ``("", "", unit_id)``。
    """
    prefix, sep, rest = unit_id.partition("_")
    if sep and prefix in PREFIX_PLATFORMS and rest:
        platform = PREFIX_PLATFORMS[prefix]
        if platform == "kuaishou":
            item_id, sep2, video_id = rest.partition("_")
            if sep2 and video_id:
                return UnitKey(platform=platform, item_id=item_id, source_id=video_id)
            return UnitKey(platform=platform, item_id="", source_id=rest)
        return UnitKey(platform=platform, item_id="", source_id=rest)
    return UnitKey(platform="", item_id="", source_id=unit_id)


def parse_unit_id(unit_id: str) -> tuple[str, str]:
    """拆 ``unit_id`` → ``(platform, source_id)``（兼容旧调用）。

    - 合法前缀（``tt_`` / ``ks_``）→ 对应平台 + 平台原始 ID
      （快手两段 ``ks_<itemId>_<videoId>`` 的 ``source_id`` = ``videoId``；
      要拿 ``itemId`` 用 :func:`parse_unit_key`）；
    - 无合法前缀（如测试用 ``s1``）→ ``("", unit_id)``。
    """
    key = parse_unit_key(unit_id)
    return key.platform, key.source_id


def unit_dir_relpath(unit_id: str) -> Path:
    """``unit_id`` → 生命周期目录下的相对路径（ADR-058 决策 2 + ADR-060）。

    - 快手两段 ``ks_<itemId>_<videoId>`` → ``ks_<itemId>/<videoId>``（**两层**）；
    - TikTok 单段 ``tt_<replayId>`` / 无前缀 id → 单层 ``<unit_id>``。
    """
    key = parse_unit_key(unit_id)
    if key.platform == "kuaishou" and key.item_id and key.source_id:
        code = UNIT_PLATFORMS["kuaishou"]
        return Path(f"{code}_{key.item_id}") / key.source_id
    return Path(unit_id)


def _has_unit_artifacts(work_dir: Path) -> bool:
    """目录里已有 unit 产物（``segments/`` 或 ``recut/``）⇒ 是 Work flow 落盘单位。"""
    return (work_dir / "segments").is_dir() or (work_dir / "recut").is_dir()


def iter_work_units(root: Path) -> list[str]:
    """列出 ``<root>/work`` 下已有产物的 ``unit_id``（升序）—— :func:`unit_dir_relpath` 的逆。

    兼容两种布局（ADR-058 / ADR-060）：

    - 单层 ``work/<unit_id>/``（TikTok / 无前缀 id / 迁移前旧布局）→ ``unit_id``；
    - 快手两层 ``work/ks_<itemId>/<videoId>/`` → ``ks_<itemId>_<videoId>``。

    ``_`` / ``.`` 开头目录跳过；以「存在 ``segments/`` 或 ``recut/`` 子目录」判有产物。
    只读，不建目录。
    """
    work = Path(root) / "work"
    if not work.is_dir():
        return []
    out: list[str] = []
    for child in sorted(work.iterdir()):
        if not child.is_dir() or child.name.startswith(("_", ".")):
            continue
        if _has_unit_artifacts(child):
            out.append(child.name)
            continue
        for sub in sorted(child.iterdir()):
            if sub.is_dir() and not sub.name.startswith(("_", ".")) and _has_unit_artifacts(sub):
                out.append(f"{child.name}_{sub.name}")
    return out


def resolve_unit_id(
    raw: str,
    *,
    config_path: Path | None = None,
    account: str | None = None,
) -> str:
    """入口层 `--session` → ``unit_id``。

    - 已带合法前缀（``tt_`` / ``ks_``）→ 原样；
    - **纯数字**（TikTok 存量回放 ID 形态，如 ``7719888801599179541``）→ 按平台前缀组装
      （平台从 ``config.toml`` 的账号段读，缺省 ``tiktok``；集中在这里，不散落硬编码）；
    - 其他（测试 / 探针 / 自定义 id 如 ``s1``）→ 原样（不强行加前缀）。
    """
    value = raw.strip()
    if not value:
        return value
    prefix, sep, rest = value.partition("_")
    if sep and prefix in PREFIX_PLATFORMS and rest:
        return value
    if not value.isdigit():
        return value
    platform = "tiktok"
    if config_path is not None and Path(config_path).exists():
        try:
            from liveclip.core.config import load_account_config, load_default_account

            active = account if account is not None else load_default_account(Path(config_path))
            platform = load_account_config(Path(config_path), active).platform
        except Exception:
            platform = "tiktok"
    if platform == "kuaishou":
        raise ValueError(
            "快手 unit_id 是两段（ks_<itemId>_<videoId>），不能从纯数字推断 —— 请直接传完整 unit_id"
        )
    return make_unit_id(platform, value)


@dataclass(frozen=True, slots=True)
class Workspace:
    """一次运行的落盘根。

    :param root: 数据根目录，如 ``data/``
    :param session_id: **落盘单位 ID（unit_id）**，如 ``tt_7719888801599179541``
        （TikTok 单段）或 ``ks_<itemId>_<videoId>``（快手两段）。**必填** ——
        路径派生全依赖它。⚠️ 与开拍 LLM 会话 ID 无关。
    :param tenant_id: 租户标识。V1 只有一个使用者，恒为 ``default``；
        字段存在的意义是**将来加租户前缀时不必逐处改路径**（ADR-003 决策 3）。
    """

    root: Path
    session_id: str
    tenant_id: str = "default"

    # ── unit 身份 ────────────────────────────────────────────────────────
    @property
    def unit_id(self) -> str:
        """落盘单位 ID 别名（= ``session_id``，值带平台前缀）。"""
        return self.session_id

    @property
    def platform(self) -> str:
        """平台（``tiktok`` / ``kuaishou``）；无前缀的 id 返回空串。"""
        return parse_unit_key(self.session_id).platform

    @property
    def item_id(self) -> str:
        """商品 ID（快手第一段 ``itemId``）；TikTok / 无前缀为空串。"""
        return parse_unit_key(self.session_id).item_id

    @property
    def source_id(self) -> str:
        """平台原始 ID（TikTok = 回放 ID；快手 = videoId）。"""
        return parse_unit_key(self.session_id).source_id

    @property
    def unit_relpath(self) -> Path:
        """生命周期目录下的相对路径：快手两层 ``ks_<itemId>/<videoId>``，其余单层。"""
        return unit_dir_relpath(self.session_id)

    # ── 生命周期分层（ADR-060）────────────────────────────────────────────
    @property
    def raw(self) -> Path:
        """① 原始素材目录：``data/raw/<unit_dir>/``（不可变，只增不删）。"""
        return self.root / "raw" / self.unit_relpath

    @property
    def work_dir(self) -> Path:
        """② 过程数据根：``data/work/<unit_dir>/``（可重算，可安全清理）。"""
        return self.root / "work" / self.unit_relpath

    @property
    def session_dir(self) -> Path:
        """**兼容别名** = :attr:`work_dir`（旧平面结构中间态部分的别名）。

        新代码用 ``work_dir``；保留是为了少量老调用方不硬断。⚠️ 不再包含 ``raw``
        与 ``output``（那两处在分层后各自独立）。
        """
        return self.work_dir

    @property
    def output(self) -> Path:
        """③ 成片出口：``data/output/<unit_dir>/``（交付物，要备份）。

        原 ``clips/_packaged/`` 的位置；package / cover / upload_prepare / publish 共用。
        """
        return self.root / "output" / self.unit_relpath

    @property
    def segments(self) -> Path:
        """切分 / 分析产物目录（``work/<unit_id>/segments``）。"""
        return self.work_dir / "segments"

    @property
    def recut(self) -> Path:
        """**选片产物**目录（``work/<unit_id>/recut``）。

        - ``group<NN>_素材.mp4`` —— 精剪后的组素材（match 的视频输入）
        - ``scoring/quality_score.json`` —— 打分产物（match 的选组输入）
        - ``match/match_result.json`` —— 款号 + 封面帧匹配结果
        """
        return self.work_dir / "recut"

    @property
    def clips(self) -> Path:
        """中间切片落盘目录（``work/<unit_id>/clips``：``_pending`` / ``_rejected`` / …）。

        ⚠️ 成片已不在 ``clips/_packaged/`` —— 在 :attr:`output`。
        """
        return self.work_dir / "clips"

    @property
    def unmatched(self) -> Path:
        """缺口目录 —— 空档期与匹配不上的片段（``work/<unit_id>/unmatched``）。"""
        return self.work_dir / "unmatched"

    @property
    def audio(self) -> Path:
        """中间音频目录（A-2a 抽出的 16k 单声道 wav；``work/<unit_id>/audio``）。"""
        return self.work_dir / "audio"

    # ── 全局部分（不内聚 —— 跨场共享）────────────────────────────────────
    @property
    def ledger(self) -> Path:
        """账本目录（append-only）。**全局**，不按场次拆。"""
        return self.root / "ledger"

    @property
    def reports(self) -> Path:
        """运行报告目录。"""
        return self.root / "reports"

    @property
    def cache(self) -> Path:
        """本地缓存目录（款图缓存等）。"""
        return self.root / "cache"

    @property
    def assets(self) -> Path:
        """资产目录（全局）—— 资产台账 + 候选清单（ADR-049 资产清单与分层，2.1 新增）。"""
        return self.root / "assets"

    @property
    def archive(self) -> Path:
        """归档目录（全局）—— ``archive_session.py`` 归档中间态的目标（ADR-020）。"""
        return self.root / "archive"

    # ── 常用子路径的便捷派生（仍只到目录层，不含文件名） ────────────────────
    @property
    def feishu_img(self) -> Path:
        """款图本地缓存目录（ADR-007 决策 4）。"""
        return self.cache / "feishu_img"

    @property
    def frames_cache(self) -> Path:
        """抽帧缓存目录。"""
        return self.cache / "frames"


def remap_legacy_path(recorded: str) -> Path | None:
    """把旧布局路径（台账里记的 ``raw_clip_path`` / ``clip_paths``）映射到新分层路径。

    ADR-060 迁移后，旧台账（``data/ledger/edited.json``）仍保留 ``data/sessions/<sid>/...`` /
    ``data/recut/<sid>/...`` 的相对路径 —— 账本 append-only 不重写，读取侧按映射解析：

    - ``data/sessions/<sid>/clips/_packaged/<rest>`` → ``data/output/tt_<sid>/<rest>``
    - ``data/sessions/<sid>/raw/<rest>`` → ``data/raw/tt_<sid>/<rest>``
    - ``data/sessions/<sid>/<other rest>`` → ``data/work/tt_<sid>/<rest>``
    - ``data/recut/<sid>/<rest>`` → ``data/work/tt_<sid>/recut/<rest>``

    非旧布局路径返回 ``None``。
    """
    norm = recorded.replace("\\", "/")
    idx = norm.find("data/")
    if idx >= 0:
        prefix = norm[:idx]
        rel = norm[idx + len("data/") :]
    else:
        prefix = ""
        rel = norm
    if rel.startswith("sessions/"):
        _tail = rel[len("sessions/") :]
        sid, _, rest = _tail.partition("/")
        if not sid:
            return None
        unit = sid if sid.startswith(("tt_", "ks_")) else f"tt_{sid}"
        if rest.startswith("clips/_packaged/"):
            mapped = f"output/{unit}/{rest[len('clips/_packaged/') :]}"
        elif rest == "clips/_packaged":
            mapped = f"output/{unit}"
        elif rest.startswith("raw/"):
            mapped = f"raw/{unit}/{rest[len('raw/') :]}"
        elif rest:
            mapped = f"work/{unit}/{rest}"
        else:
            mapped = f"work/{unit}"
        return Path(f"{prefix}data/{mapped}")
    if rel.startswith("recut/"):
        _tail = rel[len("recut/") :]
        sid, _, rest = _tail.partition("/")
        if not sid:
            return None
        unit = sid if sid.startswith(("tt_", "ks_")) else f"tt_{sid}"
        mapped = f"work/{unit}/recut" + (f"/{rest}" if rest else "")
        return Path(f"{prefix}data/{mapped}")
    return None
