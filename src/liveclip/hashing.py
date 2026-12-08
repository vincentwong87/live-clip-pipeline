"""文件内容 hash。

**单一实现**：审核结论幂等键（audit.py）、上传幂等键（upload.py）、
删除回填对账（ledger.py）三处都用它 —— 分散实现会漂移。

纯计算模块：不 import 其他 liveclip 模块。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

__all__ = ["file_sha256"]


def file_sha256(path: Path, *, chunk_size: int = 1 << 20) -> str:
    """计算文件 sha256。

    幂等键用（成片 hash + 账号），所以 hash 必须稳定且与文件路径无关。
    """
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()
