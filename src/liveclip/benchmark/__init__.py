"""benchmark 评测体系（2.3 包 A/B/C，ADR-051 决策 1–6）。

**评测是旁观者**：只读生产产物，不写生产目录（不写 ``data/ledger`` / ``data/sessions`` /
``data/recut``），不调开拍（不烧豆）。数据落 ``data/benchmark/``（``data/`` 已整体 gitignore）。

模块：
- :mod:`liveclip.benchmark.manifest` —— append-only 版本化评测集清单
- :mod:`liveclip.benchmark.label` —— gold 四层标注读写 + 交互式标注 + CSV 批量标
- :mod:`liveclip.benchmark.eval` —— 三层确定性指标计算 + LLM 评分接口（默认关）
- :mod:`liveclip.benchmark.report` —— md + json 报告 + 基线 diff
"""

from __future__ import annotations

from liveclip.benchmark.eval import EvalResult, run_eval
from liveclip.benchmark.label import (
    CsvImportResult,
    GoldError,
    LabelStats,
    export_items_csv,
    import_gold_csv,
    label_session,
    load_gold,
    write_gold,
)
from liveclip.benchmark.manifest import (
    Manifest,
    ManifestError,
    add_version,
    load_manifest,
)
from liveclip.benchmark.report import render_report

__all__ = [
    "CsvImportResult",
    "EvalResult",
    "GoldError",
    "LabelStats",
    "Manifest",
    "ManifestError",
    "add_version",
    "export_items_csv",
    "import_gold_csv",
    "label_session",
    "load_gold",
    "load_manifest",
    "render_report",
    "run_eval",
    "write_gold",
]
