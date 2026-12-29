"""步骤注册表 —— **全项目唯一注册点**（ADR-006 决策 1）。

```python
StepFn = Callable[["Workspace", "StepConfig", "ReportWriter"], "StepOutcome"]

STEPS: dict[str, StepFn] = {
    "download": download.run,
    "scan": scan.run,
    "segment": segment.run,
    "cut": cut.run,
    "prescreen": prescreen.run,
    "asr": asr.run,
    "analyze": analyze.run,
}
```

**硬规定**（ADR-006）：
- 签名**只有三项**（Workspace / StepConfig / ReportWriter）
- **step 之间只传路径，不传业务数据** —— 防止长出"万能 StepContext"
- 编排由**人**用 shell ``&&`` 串，``config.toml`` 只放参数不放顺序

**新增一个步骤 = 2 处必改 + 2 处新增**（ADR-006）：
1. 新建 ``steps/<name>.py``
2. 本文件加一行注册
3. ``config.toml`` 加 ``[steps.<name>]``（可选）
4. 新建 ``tests/test_<name>.py``

**为什么用显式 dict 而不是装饰器**（ADR-006 否决理由）：
未 import 的步骤会**静默缺失**；显式 dict 可 grep、mypy 能查全。

**注意**：注册表里的 ``StepFn`` 保留 Union 形态做类型擦除，
但每个 ``run()`` 声明自己的**具体** config 类型（STD-004 §2）。
"""

from __future__ import annotations

from collections.abc import Callable

from liveclip.core.config import (
    AnalyzeConfig,
    AsrConfig,
    CleanupConfig,
    CutConfig,
    DenseMergeConfig,
    DownloadConfig,
    EntrypointConfig,
    GalleryConfig,
    KuaishouSegmentConfig,
    LedgerConfig,
    MatchConfig,
    OpeningCutConfig,
    PrescreenConfig,
    ProductResolveConfig,
    ScoreConfig,
    SegmentConfig,
    SubclipConfig,
    SubCopyConfig,
    Trim15ConcatConfig,
)
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace

__all__ = ["STEPS", "StepFn", "step_config_class"]

#: 步骤签名 —— 三项，固定不变
StepFn = Callable[[Workspace, object, ReportWriter], StepOutcome]


def _download_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import download

    return download.run(ws, cfg, report)  # type: ignore[arg-type]


def _segment_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import segment

    return segment.run(ws, cfg, report)  # type: ignore[arg-type]


def _cut_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import cut

    return cut.run(ws, cfg, report)  # type: ignore[arg-type]


def _gallery_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import gallery

    return gallery.run(ws, cfg, report)  # type: ignore[arg-type]


def _match_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import match

    return match.run(ws, cfg, report)  # type: ignore[arg-type]


def _ledger_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import ledger

    return ledger.run(ws, cfg, report)  # type: ignore[arg-type]


def _prescreen_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import prescreen

    return prescreen.run(ws, cfg, report)  # type: ignore[arg-type]


def _asr_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import asr

    return asr.run(ws, cfg, report)  # type: ignore[arg-type]


def _analyze_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import analyze

    return analyze.run(ws, cfg, report)  # type: ignore[arg-type]


def _entrypoint_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import entrypoint

    return entrypoint.run(ws, cfg, report)  # type: ignore[arg-type]


def _subclip_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import subclip

    return subclip.run(ws, cfg, report)  # type: ignore[arg-type]


def _cleanup_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import cleanup

    return cleanup.run(ws, cfg, report)  # type: ignore[arg-type]


def _subcopy_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import subcopy

    return subcopy.run(ws, cfg, report)  # type: ignore[arg-type]


def _trim15concat_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import trim15concat

    return trim15concat.run(ws, cfg, report)  # type: ignore[arg-type]


def _scoring_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import scoring

    return scoring.run(ws, cfg, report)  # type: ignore[arg-type]


def _opening_cut_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import opening_cut

    return opening_cut.run(ws, cfg, report)  # type: ignore[arg-type]


def _product_resolve_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import product_resolve

    return product_resolve.run(ws, cfg, report)  # type: ignore[arg-type]


def _kuaishou_segment_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import kuaishou_segment

    return kuaishou_segment.run(ws, cfg, report)  # type: ignore[arg-type]


def _dense_merge_run(ws: Workspace, cfg: object, report: ReportWriter) -> StepOutcome:
    from liveclip.steps import dense_merge

    return dense_merge.run(ws, cfg, report)  # type: ignore[arg-type]


#: 步骤注册表 —— 唯一注册点
STEPS: dict[str, StepFn] = {
    "download": _download_run,
    "segment": _segment_run,
    "cut": _cut_run,
    "gallery": _gallery_run,
    "match": _match_run,
    "ledger": _ledger_run,
    "prescreen": _prescreen_run,
    "asr": _asr_run,
    "analyze": _analyze_run,
    "entrypoint": _entrypoint_run,
    "subclip": _subclip_run,
    "cleanup": _cleanup_run,
    "subcopy": _subcopy_run,
    "trim15concat": _trim15concat_run,
    "scoring": _scoring_run,
    "opening_cut": _opening_cut_run,
    "product_resolve": _product_resolve_run,
    "kuaishou_segment": _kuaishou_segment_run,
    "dense_merge": _dense_merge_run,
}


def step_config_class(step_name: str) -> type[object]:
    """取某步骤对应的 config dataclass 类型。

    :raises KeyError: 步骤未注册
    """
    mapping: dict[str, type[object]] = {
        "download": DownloadConfig,
        "segment": SegmentConfig,
        "cut": CutConfig,
        "gallery": GalleryConfig,
        "match": MatchConfig,
        "ledger": LedgerConfig,
        "prescreen": PrescreenConfig,
        "asr": AsrConfig,
        "analyze": AnalyzeConfig,
        "entrypoint": EntrypointConfig,
        "subclip": SubclipConfig,
        "cleanup": CleanupConfig,
        "subcopy": SubCopyConfig,
        "trim15concat": Trim15ConcatConfig,
        "scoring": ScoreConfig,
        "opening_cut": OpeningCutConfig,
        "product_resolve": ProductResolveConfig,
        "kuaishou_segment": KuaishouSegmentConfig,
        "dense_merge": DenseMergeConfig,
    }
    if step_name not in mapping:
        raise KeyError(f"未知步骤：{step_name}（已注册：{', '.join(sorted(STEPS))}）")
    return mapping[step_name]
