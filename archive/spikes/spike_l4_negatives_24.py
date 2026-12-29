"""2.4 包 D：补 L4 精剪反例（混款 / 重叠拼接）—— 一次性取证脚本（STD-011）。

用法：uv run python archive/spikes/spike_l4_negatives_24.py

在既有 2.3 反例目录 ``data/recut/<sid>/trimmed/_negative/`` 追加两条坏剪（纯 ffmpeg，零豆）：

- ``group20_neg_wrong_style.mp4``（混款）：group 20 正常精剪段（5 段 11.2s，款
  ``937-27N22022``）+ 手动指定**跨款拼接区间** group 11 的 1153.1–1157.6s
  （「因为鱼尾裙其实一个很有女人味的一个款式啊…」——group 11 款 ``101-25A21``）
  ⇒ 同一成片混入两个不同款 ⇒ ``no_wrong_style=false``（gold ``group_id=1020``）。
- ``group23_neg_overlap.mp4``（重叠拼接）：**手动指定重叠窗口**（绕过
  ``split_trim_ranges`` 去重叠）—— 窗口 A 1841.4–1859.9s、窗口 B 1844.4–1866.4s，
  重叠 1844.4–1859.9s（15.5s，整句「压皱的处理…小爱心」播两遍）
  ⇒ ``no_overlap=false``（gold ``group_id=1023``）。

⚠️ 只写 ``trimmed/_negative/``（独立子目录），不动正常成片与 ``trim_report.json``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from liveclip.core.config import Trim15ConcatConfig
from liveclip.core.workspace import Workspace
from liveclip.steps.trim15concat import _cut_and_concat

SESSION = "7719888801599179541"
ROOT = Path("data")

#: group 20 正常精剪段（读 trim_report rows）＋ group 11（款 101-25A21）跨款段
_WRONG_STYLE_OTHER_SEGMENT = (1153.1, 1157.6)

#: group 23 重叠窗口（A 的尾 15.5s 与 B 的头 15.5s 重叠 —— 未去重叠）
_OVERLAP_PARTS = ((1841.4, 1859.9), (1844.4, 1866.4))


def _trim_row(recut: Path, group: int) -> dict[str, Any]:
    payload = json.loads((recut / "trimmed" / "trim_report.json").read_text(encoding="utf-8"))
    for row in payload.get("rows", []):
        if isinstance(row, dict) and row.get("group") == group:
            return row
    raise SystemExit(f"trim_report.json 缺 group {group}")


def main() -> None:
    ws = Workspace(root=ROOT, session_id=SESSION)
    cfg = Trim15ConcatConfig(style="dense")
    source = ws.raw / f"{SESSION}.mp4"
    neg_dir = ws.recut / "trimmed" / "_negative"
    neg_dir.mkdir(parents=True, exist_ok=True)

    # neg_wrong_style: group 20 正常精剪段 + 别款（group 11 / 101-25A21）段
    row20 = _trim_row(ws.recut, 20)
    base_parts = tuple((float(a), float(b)) for a, b in row20["parts"])
    wrong_style_parts = (*base_parts, _WRONG_STYLE_OTHER_SEGMENT)
    row_ws = _cut_and_concat(
        material=source,
        dest=neg_dir / "group20_neg_wrong_style.mp4",
        parts=wrong_style_parts,
        cfg=cfg,
        out_dir=neg_dir,
        style_index=20,
    )
    print("neg_wrong_style:", json.dumps(row_ws, ensure_ascii=False))

    # neg_overlap: group 23 两个重叠窗口直接 concat（不去重叠）
    row_ov = _cut_and_concat(
        material=source,
        dest=neg_dir / "group23_neg_overlap.mp4",
        parts=_OVERLAP_PARTS,
        cfg=cfg,
        out_dir=neg_dir,
        style_index=23,
    )
    print("neg_overlap:", json.dumps(row_ov, ensure_ascii=False))


if __name__ == "__main__":
    main()
