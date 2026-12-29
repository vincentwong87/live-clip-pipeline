"""步骤：A-2b LLM 理解（逐段调，输出 analysis_llm.json）。

**位置**（ADR-025 / ADR-034）：A-2a 转写之后、A-3 切入点之前。

流程：

```
data/work/<unit_id>/segments/transcript.json     ← A-2a 转写（上游）
data/work/<unit_id>/segments/prescreen.json       ← A-1 预筛（上游）
  │ ① 装配逐段输入（转写句 + 粗层卖点词命中）
  │ ② 逐段调 LLM（MiniMax-M4，文本输入）
  │ ③ 解析瘦契约（JSON 容错 + 重试）—— **只产出 dense_ranges**
  ▼
data/work/<unit_id>/segments/analysis_llm.json    ← 本步骤产出
```

**逐段调不整场调**（ADR-034 决策 1）—— 成本可控 + 失败隔离（单段失败不影响其他段）。

**瘦契约（prompt §11 / ADR-034·035 修订）** —— 输出**只有**
``segment_id`` + ``dense_ranges``；原 7 字段里的 verdict / verdict_reason /
speech_good / visual_trigger / sub_segments / style_boundaries **全部删除**
（下游不消费 + 段级无区分度 = 白烧 token）。
⚠️ **帧信号也不再进 prompt**（只服务已删除的 visual_trigger）。

**款号不进 LLM**（ADR-034 决策 4）—— 款号归属走 `match.py` 飞书图库（ADR-007）。
"""

from __future__ import annotations

from liveclip.analyze import AnalyzeClient, AnalyzeError, run_analyze
from liveclip.core.config import AnalyzeConfig
from liveclip.core.errors import HardFailure
from liveclip.core.outcome import StepOutcome
from liveclip.core.report import ReportWriter
from liveclip.core.workspace import Workspace

__all__ = ["ANALYSIS_NAME", "run"]

#: 分析结果文件名（场次内 ``segments/`` 下）
ANALYSIS_NAME = "analysis_llm.json"


def run(
    ws: Workspace,
    cfg: AnalyzeConfig,
    report: ReportWriter,
    *,
    client: AnalyzeClient | None = None,
) -> StepOutcome:
    """跑 A-2b LLM 理解。

    :param ws: 落盘根（场次内聚）
    :param cfg: 本步骤配置（模型 ID / max_tokens / max_retry）
    :param report: 报告写入器
    :param client: LLM 客户端。``None`` ⇒ 用 MiniMax 既有客户端。
        **注入口**——供离线验证（假 client）与自动化测试使用，
        生产路径不传。
    """
    try:
        return run_analyze(ws, cfg, report, client=client)
    except AnalyzeError as exc:
        raise HardFailure(str(exc)) from exc
