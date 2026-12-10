# ADR-006 — 步骤抽象：具名纯函数 + 单一显式注册表；人做编排器

**状态**：accepted
**日期**：2026-12-06
**关联**：plan §3 技术架构；[ADR-008](008-data-contract.md)（数据契约）；[STD-002](../standards/cross-cutting-and-testing.md)（横切与测试分层）；[STD-004](../standards/004-step-contract-semantics.md)（三个参数的具体语义）
**影响范围**：全部模块签名、目录结构、CLI 形态

> 原 ADR-006 含 5 个主题，已拆分：数据契约 → [ADR-008](008-data-contract.md)；横切四文件与测试分层 → [STD-002](../standards/cross-cutting-and-testing.md)；三个参数的具体语义 → [STD-004](../standards/004-step-contract-semantics.md)。本文件只留步骤抽象、编排，以及**契约形态的选型论证**。

---

## 背景

用户要求：

> 「代码级别的，设计模式相关，我也需要关注。如果只是一堆代码的 hard code 堆砌，没有意义。我希望是**可扩展，步骤随时可调整，想积木一样可以随时替换**的。」

同时用户已明确批评过 AI 过度前置 / 过度工作，且说过「不要总调度 Agent」。

## 决策

### 1. 步骤 = 具名纯函数，签名固定三项；单一显式 dict 注册表

```python
StepFn = Callable[["Workspace", "StepConfig", "ReportWriter"], "StepOutcome"]

# src/liveclip/steps/__init__.py —— 全项目唯一注册点
STEPS: dict[str, StepFn] = {
    "download": download.run,
    "scan": scan.run,
    "match": match.run,
    "segment": segment.run,
    "cut": cut.run,
}
```

**否决的替代方案**：

| 方案 | 否决理由 |
|---|---|
| **ABC / `BaseStep` 基类** | 步骤无共享状态，基类只会长出"模板方法"式的隐式耦合 —— 正是用户讨厌的堆砌 |
| **装饰器注册** | 未 import 的步骤会**静默缺失**；显式 dict 可 grep、mypy 能查全 |
| **entry points** | 那是给"第三方分发插件"用的，单仓库零收益，且 mypy 看不见 |
| **Protocol + DI 容器** | 签名固定成三项就够；容器是为"多实现并存 + 生命周期"准备的，本项目两者都不需要 |

**硬规定**：签名**只有三项**（Workspace / StepConfig / ReportWriter）。**step 之间只传路径，不传业务数据** —— 防止长出"万能 `StepContext`"（塞满路径/配置/报告的袋子，耦合比现在更隐蔽）。三个参数各自的具体语义见 [STD-004](../standards/004-step-contract-semantics.md)。

**契约形态的备选与否决理由**（与上面"步骤抽象"的备选同属一个决策族 —— 都是"代码怎么组织"）：

| 方案 | 否决理由 |
|---|---|
| **全局 `Config` 大 dataclass 传给所有步骤** | 字段互相污染；新增步骤要改全局类 |
| **`StepOutcome` 用异常表达失败** | 警告与"部分成功"无法用异常表达；退出码映射会散落到 CLI 层 |
| **`StepOutcome` 增加 `partial` 第四态** | 退出码语义分叉（STD-002 禁止）；"部分成功"本质是"有警告的 ok" |
| **`Workspace` 派生到文件名（`ws.raw_mp4(replay_id)`）** | 文件名规则属业务语义；违反 ADR-003"无行为" |
| **`StepOutcome` 带 `data: dict` 传业务数据** | 直接违反"只传路径"；诱导内存传数据绕过文件契约 |
| **等 V1a 写完再定契约** | 现有 CLI 调用点各不相同，越晚定改动面越大 |

### 2. 编排：人就是编排器，不写编排层

顺序不进 config、不进代码：`uv run liveclip <step> --replay <id>`，步骤间用 shell `&&` 串。

**依据**（三条硬约束，不是偏好）：

1. **审核是人工步骤，可隔数天** —— "一条命令跑全流程"在语义上不成立；
2. **下载要复用本机 cookie**（ADR-004），**上传必须 HITL** —— 两头都有人工关口；
3. 用户明确「不要总调度 Agent」。

| 需求 | 怎么支持 |
|---|---|
| **跳过某步** | 不跑它。下游启动时**检查上游产物**，缺了就报「缺少 `segments/<id>/plan.json`，请先跑 segment」。**这比 `--skip` 诚实** |
| **临时插一步**（先人工看一遍） | 人在两步之间看目录；或加一个 20 行只读 step（`steps/peek.py`）+ 注册表一行。**框架不需要"支持插入"** |
| **改顺序** | 改 shell 命令顺序 |

**`config.toml` 只放参数，不放顺序。**

> **⚠️ 2026-12-09 修正（ADR-018 决策 1）**：本决策「不写编排层」被部分推翻。1.0 串流程新增**薄批处理脚本 `run_batch.py`**，但只做「subprocess 顺序调用 + 人工关口断点」，**不解析业务数据、不重试、不决策**。本决策反对的「复杂编排框架 / `Pipeline` 类 / `run_all`（带业务逻辑）」**仍然不做**。详见 [ADR-018](018-pipeline-orchestration.md)。

### 3. 注册表在 Step 1 就该有（不同意"推迟到第 3 个步骤"）

有建议"分两次：Step 1 只做 config/workspace/errors/CLI 骨架，`steps/` 注册表等第 3 个步骤真出现时再抽"，理由是"现在只有 scan/cut 两个候选"。

**这个计数错了** —— Step 1 计划里已有 **5 个步骤**（download / scan / match / segment / cut）。注册表在 Step 1 就该有，否则 5 个步骤的调用方式各写一遍正是要避免的堆砌。

**但 config / workspace / errors / CLI 骨架这四件必须现在做**（晚改代价大：一旦每个模块签名都带路径参数，晚加 = 全量改签名）。

## 新增一个步骤要改哪几个文件（例：`trim_silence`）

1. 新建 `src/liveclip/steps/trim_silence.py`（`def run(ws, cfg, report) -> StepOutcome`）
2. `steps/__init__.py` 加一行 `"trim_silence": trim_silence.run`
3. `config.toml` 加 `[steps.trim_silence]`（参数，可选）
4. 新建 `tests/test_trim_silence.py`

→ **2 处必改 + 2 处新增，零改动其他步骤与 CLI 骨架**。这就是"积木"的真实插拔成本。

## 明确不做（YAGNI）

插件系统 / entry points / 动态 import；DI 容器、事件总线、中间件链；声明式 DAG 或工作流引擎（Prefect / LangGraph / Airflow）；`BaseStep` 继承层级；CLI 框架（typer / click）；pydantic / attrs；**`Pipeline` 类与 `run_all`**（HITL + 人工审核让它无法成立）；多租户权限（ADR-003 已否决）。

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| **统一签名会诱导"万能 StepContext"** | 变成塞满路径/配置/报告的袋子，耦合比现在更隐蔽 | **硬规定签名只有三项，step 之间只传路径不传业务数据** |
| **"文件即接口"把编排责任推给人的记忆** | 步骤到 10+ 时"该先跑哪个"会变负担 | 上游产物检查 + 明确报错；仍嫌烦就加 5 行 `justfile`，**不是框架** |
| **`config.toml` 可能变成第二处硬编码堆砌** | 什么都往里塞 | 判据"改它等于改产品定义吗"；只读一次的常量留在代码并注明依据 |
| **抽象收益在早期不明显** | Step 1 有 5 个步骤，注册表收益在 Step 1 即可见 | — |

## 最可能错的地方

**如果 Step 1 实际只跑通 2–3 个步骤就停了（比如下载能跑但匹配质量不行），那么 `steps/` 注册表就是提前抽象。**

但仍该做：签名统一（`run(ws, cfg, report) -> StepOutcome`）的收益**不依赖步骤数量**，它让"新增第 4 个步骤"的成本固定为 2 处必改 + 2 处新增。**真正的过度设计是 DI 容器 / 事件总线 / 插件系统，那些已经明确否决。**

## 不在本 ADR 范围内

- **多租户预留**：ADR-003（`workspace.py` 的租户语义）。
- **数据契约与"待确认"类型**：ADR-008。
- **三个参数（`Workspace` / `StepConfig` / `StepOutcome` / `ReportWriter`）的具体语义**：STD-004。
- **横切四文件与测试分层**：STD-002。
- **下载路线**：ADR-004（其"不可进 CI"直接决定测试分层）。
