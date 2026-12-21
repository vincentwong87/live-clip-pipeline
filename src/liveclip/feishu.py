"""飞书多维表格**只读**读取（plan §6.4 / ADR-007 决策 4）。

**只读红线**（spec §4.1「商品清单只读读取（飞书多维表格）」）：

> 允许**只读**读取，用作环节 2 的候选清单。**写回、改价、改库存仍然 Out**。
> 历史脚本里的 ``write_records`` / ``upload_media`` **一律不得复用**。

本模块**只有读接口** —— 没有 ``write_records``、没有 ``upload_media``、
没有任何 POST 到 bitable 写端点的调用。这是刻意的：红线不能靠"记得别调"，
要靠**根本没有那个函数**。

**凭据权威位置 = ``~/.workbuddy/secrets.env``（STD-012），环境变量作临时覆盖**：
读凭证顺序 ``os.environ`` > ``~/.workbuddy/secrets.env`` > 报错。凭据**不进仓库、
不进 ``config.toml``**（spec §4.1 精确化见 STD-012）。

**Base / 表 ID 同理不进仓库** —— 仓库公开后不写真值，改由环境变量或
``~/.workbuddy/secrets.env`` 的 ``FEISHU_BASE_ID`` / ``FEISHU_TABLE_ID`` 提供
（优先级：环境变量 > secrets.env > config.toml 入参）。

**数据外传边界**（spec §4.1）：本模块只读**本地**，不外传任何东西。
真正会外传的是匹配环节（帧图 + 候选图发给 LLM）—— 那里的边界在
:mod:`liveclip.match` 里强制执行。

纯 IO 模块：不写文件、不调模型；落盘由调用方决定。
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "ENV_APP_ID",
    "ENV_APP_SECRET",
    "ENV_BASE_ID",
    "ENV_TABLE_ID",
    "FeishuError",
    "Product",
    "download_image",
    "fetch_products",
    "gallery_index_path",
    "load_gallery_files",
    "load_gallery_index",
    "save_gallery_index",
]

#: 飞书开放平台 API 根
API_BASE = "https://open.feishu.cn/open-apis"

#: 凭据的环境变量名
ENV_APP_ID = "FEISHU_APP_ID"
ENV_APP_SECRET = "FEISHU_APP_SECRET"

#: Base / 表 ID 的环境变量名（仓库公开后不写真值，只留环境变量入口）
ENV_BASE_ID = "FEISHU_BASE_ID"
ENV_TABLE_ID = "FEISHU_TABLE_ID"

#: 未配置时的占位符 —— **不是真实值**，填进去只会得到一个明确的报错
DEFAULT_BASE_ID = ""
DEFAULT_TABLE_ID = ""


class FeishuError(RuntimeError):
    """飞书只读接口调用失败。"""


@dataclass(frozen=True, slots=True)
class Product:
    """选品表里的一行 = **一款**。

    STD-003 §1：飞书选品表的 ``sku`` 字段存的是**款式编号（款）**，不是商品编码。
    该表一行 = 一款。

    :param sku: 款号（款式编号，不含色码）
    :param name: 商品名
    :param category: 品类
    :param status: 状态字段（多选，可能为空）
    :param image_tokens: 附件的 file_token 列表
    :param image_paths: 已缓存到本地的图片路径
    """

    sku: str
    name: str
    category: str
    status: tuple[str, ...] = field(default_factory=tuple)
    image_tokens: tuple[str, ...] = field(default_factory=tuple)
    image_paths: tuple[Path, ...] = field(default_factory=tuple)

    @property
    def has_image(self) -> bool:
        """是否有主图。**无图款只提示、不阻断**（spec §6「无图款」）。"""
        return bool(self.image_tokens)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "name": self.name,
            "category": self.category,
            "status": list(self.status),
            "image_tokens": list(self.image_tokens),
            "image_paths": [str(p) for p in self.image_paths],
        }

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> Product:
        return cls(
            sku=str(row.get("sku", "")),
            name=str(row.get("name", "")),
            category=str(row.get("category", "")),
            status=tuple(str(s) for s in row.get("status", []) or []),
            image_tokens=tuple(str(t) for t in row.get("image_tokens", []) or []),
            image_paths=tuple(Path(p) for p in row.get("image_paths", []) or []),
        )


#: 凭据权威文件（STD-012）：``~/.workbuddy/secrets.env``（仓库外，chmod 600）
SECRETS_FILE_REL = Path(".workbuddy") / "secrets.env"


def _load_secrets_file() -> dict[str, str]:
    """读 ``~/.workbuddy/secrets.env``（STD-012）→ ``{KEY: VALUE}``。

    - 文件不存在 / 不可读 ⇒ ``{}``（缺失由后续检查统一报错）；
    - 忽略空行与 ``#`` 开头的注释行；``KEY=VALUE`` 按第一个 ``=`` 切分，
      key / value 两侧 strip；没有 ``=`` 的行跳过；
    - **只用标准库**（不引入第三方 dotenv 依赖）。
    """
    path = Path.home() / SECRETS_FILE_REL
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        out[key] = value.strip()
    return out


def _resolve_ids(base_id: str, table_id: str) -> tuple[str, str]:
    """解析 Base / 表 ID。

    **真值不进仓库**（spec §4.1 / STD-012）—— 仓库公开后，Base / 表 ID 改由
    环境变量或 ``~/.workbuddy/secrets.env`` 提供；``config.toml`` 里只留空占位符。

    优先级：环境变量（临时覆盖）> ``~/.workbuddy/secrets.env``（权威）> 调用方传入
    （``config.toml``）> 报错。

    读不到就报错 —— 静默用空 ID 只会换来一个更难懂的 404。

    :raises FeishuError: Base / 表 ID 未配置
    """
    secrets = _load_secrets_file()
    resolved_base = (
        os.environ.get(ENV_BASE_ID, "").strip() or secrets.get(ENV_BASE_ID, "") or base_id.strip()
    )
    resolved_table = (
        os.environ.get(ENV_TABLE_ID, "").strip()
        or secrets.get(ENV_TABLE_ID, "")
        or table_id.strip()
    )
    missing = [
        name
        for name, value in (
            (ENV_BASE_ID, resolved_base),
            (ENV_TABLE_ID, resolved_table),
        )
        if not value
    ]
    if missing:
        raise FeishuError(
            f"缺少飞书 Base / 表 ID：请设置环境变量 {' 与 '.join(missing)}，"
            "或写入 ~/.workbuddy/secrets.env（STD-012），"
            "或在 config.toml 的 [steps.gallery] 里填写。"
            "仓库公开后不写真值（spec §4.1）"
        )
    return resolved_base, resolved_table


def _credentials() -> tuple[str, str]:
    """读凭据（STD-012）。

    顺序：环境变量（临时覆盖）> ``~/.workbuddy/secrets.env``（权威）> 报错。
    凭据不进仓库、不进 ``config.toml``（spec §4.1 精确化见 STD-012）。
    读不到就报错 —— 静默用空凭据只会换来一个更难懂的错误。
    """
    secrets = _load_secrets_file()
    app_id = os.environ.get(ENV_APP_ID, "").strip() or secrets.get(ENV_APP_ID, "")
    app_secret = os.environ.get(ENV_APP_SECRET, "").strip() or secrets.get(ENV_APP_SECRET, "")
    if not app_id or not app_secret:
        raise FeishuError(
            f"缺少飞书凭据：请设置环境变量 {ENV_APP_ID} 与 {ENV_APP_SECRET}，"
            "或写入 ~/.workbuddy/secrets.env（STD-012）。"
            "凭据不进仓库、不进配置文件（spec §4.1 / STD-012）"
        )
    return app_id, app_secret


def _tenant_token(client: Any) -> str:
    """取 tenant_access_token（自建应用）。"""
    app_id, app_secret = _credentials()
    resp = client.post(
        f"{API_BASE}/auth/v3/tenant_access_token/internal",
        json={"app_id": app_id, "app_secret": app_secret},
        timeout=20,
    )
    if resp.status_code != 200:
        raise FeishuError(f"取 tenant_access_token 失败：HTTP {resp.status_code}")
    body = resp.json()
    if body.get("code") != 0:
        raise FeishuError(f"取 tenant_access_token 失败：{body.get('msg')}")
    return str(body["tenant_access_token"])


def fetch_products(
    base_id: str = DEFAULT_BASE_ID,
    table_id: str = DEFAULT_TABLE_ID,
    *,
    page_size: int = 100,
    client: Any | None = None,
) -> list[Product]:
    """**只读**拉取选品表全部记录。

    分页：``page_size=100`` + ``page_token``（spec §6 已确认的读取方式）。

    :param base_id: Base ID
    :param table_id: 表 ID
    :param page_size: 每页条数
    :param client: 已注入的 httpx.Client（测试用）。None 则自建
    :raises FeishuError: 接口失败 / 凭据缺失
    """
    import httpx

    base_id, table_id = _resolve_ids(base_id, table_id)

    owns_client = client is None
    if client is None:
        client = httpx.Client(timeout=30)

    try:
        client.headers["Authorization"] = f"Bearer {_tenant_token(client)}"

        out: list[Product] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {"page_size": page_size}
            if page_token:
                params["page_token"] = page_token
            resp = client.get(
                f"{API_BASE}/bitable/v1/apps/{base_id}/tables/{table_id}/records",
                params=params,
                timeout=30,
            )
            if resp.status_code != 200:
                raise FeishuError(f"读记录失败：HTTP {resp.status_code}")
            body = resp.json()
            if body.get("code") != 0:
                raise FeishuError(f"读记录失败：{body.get('msg')}")
            data = body.get("data", {})
            for item in data.get("items", []) or []:
                product = _to_product(item.get("fields", {}) or {})
                if product.sku:
                    out.append(product)
            if not data.get("has_more"):
                break
            page_token = data.get("page_token")
            if not page_token:
                break
        return out
    finally:
        if owns_client:
            client.close()


def _to_product(fields: dict[str, Any]) -> Product:
    """把飞书一行字段转成 :class:`Product`。"""
    attachments = fields.get("照片") or []
    tokens = tuple(
        str(att.get("file_token", ""))
        for att in attachments
        if isinstance(att, dict) and att.get("file_token")
    )
    status_raw = fields.get("状态") or []
    status: tuple[str, ...] = (
        (status_raw,) if isinstance(status_raw, str) else tuple(str(s) for s in status_raw)
    )

    return Product(
        sku=str(fields.get("sku", "")).strip(),
        name=str(fields.get("商品名", "")).strip(),
        category=str(fields.get("品类", "")).strip(),
        status=status,
        image_tokens=tokens,
    )


def download_image(
    file_token: str,
    out: Path,
    *,
    table_id: str = DEFAULT_TABLE_ID,
    client: Any | None = None,
) -> Path:
    """**只读**下载一张附件图片（主图）。

    走 ``drive/v1/medias/{file_token}/download`` —— 读接口。

    :param file_token: 附件 token
    :param out: 落盘路径
    :raises FeishuError: 下载失败
    """
    import httpx

    secrets = _load_secrets_file()
    table_id = (
        os.environ.get(ENV_TABLE_ID, "").strip()
        or secrets.get(ENV_TABLE_ID, "")
        or table_id.strip()
    )
    if not table_id:
        raise FeishuError(
            f"缺少飞书表 ID：请设置环境变量 {ENV_TABLE_ID}，"
            "或写入 ~/.workbuddy/secrets.env（STD-012），"
            "或在 config.toml 的 [steps.gallery] 里填写。"
            "仓库公开后不写真值（spec §4.1）"
        )

    owns_client = client is None
    if client is None:
        client = httpx.Client(timeout=60)

    try:
        if "Authorization" not in client.headers:
            client.headers["Authorization"] = f"Bearer {_tenant_token(client)}"
        resp = client.get(
            f"{API_BASE}/drive/v1/medias/{file_token}/download",
            params={"extra": f'{{"bitablePerm":{{"tableId":"{table_id}"}}}}'},
            timeout=60,
        )
        if resp.status_code != 200 or not resp.content:
            raise FeishuError(
                f"下载图片失败：HTTP {resp.status_code}（file_token={file_token[:12]}…）"
            )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(resp.content)
        return out
    finally:
        if owns_client:
            client.close()


# ── 图库索引（本地缓存的清单）─────────────────────────────────────────────


def gallery_index_path(root: Path) -> Path:
    """款图缓存的索引文件路径。

    :param root: 缓存根目录（通常是 ``Workspace.cache``）
    """
    return root / "feishu_img" / "index.json"


def save_gallery_index(products: Sequence[Product], root: Path) -> Path:
    """写款图索引。

    索引记 ``款号 → {图片文件名, sha256, 来源}``（ADR-007 决策 4：
    「按款建索引，带 sha256 与来源字段」）。

    **一款多图（多色）**（ADR-038 决策 4）：款图库一款可存多张图 ——
    同一款的不同颜色是**变体不是款差异**。索引结构因此分两种：

    - **单图款照旧** → ``{"sku", "file", "sha256", "source"}``
    - **多图款** → ``{"sku", "files": [...], "sha256": {文件名: 摘要}, "source"}``

    读端（:func:`load_gallery_index`）**两种都认** ⇒ 旧索引不必重刷。
    """
    import hashlib
    import json

    entries: list[dict[str, Any]] = []
    for product in products:
        digests: dict[str, str] = {}
        names: list[str] = []
        for path in product.image_paths:
            digest = ""
            if path.exists():
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            names.append(path.name)
            digests[path.name] = digest

        if not names:
            continue
        if len(names) == 1:
            # 单图款照旧 —— 结构与旧索引完全一致
            entries.append(
                {
                    "sku": product.sku,
                    "file": names[0],
                    "sha256": digests[names[0]],
                    "source": "feishu",
                }
            )
        else:
            entries.append(
                {
                    "sku": product.sku,
                    "files": names,
                    "sha256": digests,
                    "source": "feishu",
                }
            )
    target = gallery_index_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def load_gallery_index(root: Path) -> list[dict[str, Any]]:
    """读款图索引。索引不存在返回空列表。"""
    import json

    target = gallery_index_path(root)
    if not target.exists():
        return []
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [r for r in payload if isinstance(r, dict)] if isinstance(payload, list) else []


def load_gallery_files(root: Path) -> list[tuple[str, tuple[Path, ...]]]:
    """读款图索引 → ``[(款号, 该款的图片路径列表)]``，**一款多图合并**。

    **兼容三种索引形态**（ADR-038 决策 4 的「index 结构兼容」要求）：

    1. **旧扁平格式**：同一款多条 entry，每条一个 ``file``
       （旧 ``save_gallery_index`` 就是每张图写一条）⇒ 按款号归并
    2. **单图新格式**：一条 entry，一个 ``file``
    3. **多图新格式**：一条 entry，``files`` 列表

    ⇒ 三种读出来都一样：**一个款号 → 一张或多张图**。

    :param root: 缓存根目录（通常是 ``Workspace.cache``）
    :return: 款号顺序 = 索引里首次出现的顺序
    """
    entries = load_gallery_index(root)
    img_dir = root / "feishu_img"

    order: list[str] = []
    grouped: dict[str, list[Path]] = {}
    for entry in entries:
        sku = str(entry.get("sku", "")).strip()
        if not sku:
            continue
        names: list[str] = []
        files = entry.get("files")
        if isinstance(files, list):
            names = [str(f) for f in files if str(f).strip()]
        single = entry.get("file")
        if isinstance(single, str) and single.strip():
            names.append(single)
        if not names:
            continue
        if sku not in grouped:
            grouped[sku] = []
            order.append(sku)
        bucket = grouped[sku]
        for name in names:
            path = img_dir / name
            if path.exists() and path not in bucket:
                bucket.append(path)

    # ── 变体图收编（多色款）──────────────────────────────────────────
    # 同一款的不同颜色是**变体不是款差异**（ADR-038 决策 4）——
    # 磁盘上的 ``<sku>_<后缀>.jpg`` 是该款的另一张图。
    #
    # ⚠️ 分隔符用 ``_``（不是空）—— 否则 ``101-25B3`` 会把
    # ``101-25B31.jpg`` 误吞成自己的变体。
    for sku in list(order):
        bucket = grouped[sku]
        for path in sorted(img_dir.glob(f"{sku}_*.jpg")):
            if path not in bucket:
                bucket.append(path)

    return [(sku, tuple(grouped[sku])) for sku in order if grouped[sku]]
