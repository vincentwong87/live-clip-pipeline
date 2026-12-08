# ADR-010 — 步骤契约的三个参数：`Workspace` / `StepConfig` / `StepOutcome` 的具体语义

**状态**：deprecated（→ 迁至 [STD-004](../standards/004-step-contract-semantics.md)，编号退休）
**日期**：2026-12-07
**关联**：[ADR-006](006-step-abstraction.md)（步骤签名与注册表）、[ADR-003](003-tenant-reservation.md)（`Workspace` 挂载点）、[ADR-008](008-data-contract.md)（跨步骤产物格式）、[STD-002](../standards/cross-cutting-and-testing.md)（横切四文件、退出码）
**影响范围**：`src/liveclip/steps/*` 全部签名、`workspace.py` / `config.py` / `errors.py` / `report.py`、CLI 退出码

> **为什么迁走**：本文件定义的是"我们怎么做事"的长期约定（参数语义 + 硬规定），不是"当时面临选择"。契约形态的选型论证（为什么不选全局 Config、异常表达失败、`partial` 第四态等）已并入 [ADR-006](006-step-abstraction.md) 的备选与否决理由。
> **本文保留为历史**：它是"ADR-006 留下契约真空"的留痕 —— 按 [SKILL §2.3](../../docs/README.md) 的补丁链判据，正确处理是让补丁不再以 ADR 形态存在，而不是删掉痕迹。

---

## 背景

[ADR-006](006-step-abstraction.md) 定了步骤签名：

```python
StepFn = Callable[["Workspace", "StepConfig", "ReportWriter"], "StepOutcome"]
```

并规定「签名只有三项，step 之间只传路径不传业务数据」。但**这三个参数本身一个都没有定义**：

- `Workspace`：[ADR-003](003-tenant-reservation.md) 只说"路径由它派生、无行为无校验"，没写派生哪些路径；
- `StepConfig`：[STD-002](../standards/cross-cutting-and-testing.md) 只说"默认值只允许出现在 dataclass 定义处"，没写它与 `config.toml` 的对应关系、粒度多细；
- `StepOutcome`：完全无定义 —— 步骤怎么表达"成功 / 警告 / 硬失败 / 局部失败"。

**这个真空现在必须填**，理由是已有代码在跑：`upload.py`（233 行）与 `audit.py`（349 行）已实现 V1b 环节，`scripts/` 下 6 个 CLI 各自直接把 `Path` 传给模块函数。这 6 个 CLI 的调用方式互不相同，正是 ADR-006 要防的"各写一遍"。若先写完 V1a（下载/切分）再回头补定义，已有的调用点要全量改签名。

同时，spec §3.6 的"部分成功"语义（`upload.py` 已有 `partial_success_is_visible`）要求 `StepOutcome` 能表达"一部分成功、一部分失败"，不能只有成功/失败两态。

## 决策

### 1. `Workspace` —— 只派生路径，属性名与 plan §5.1 目录一一对应

```python
@dataclass(frozen=True, slots=True)
class Workspace:
    root: Path
    tenant_id: str = "default"
    # 派生属性，与 plan §5.1 目录一一对应：
    raw / frames / segments / clips / unmatched / deferred / ledger / reports / cache
```

**只到目录层，不到文件名。** `ws.raw / replay_id` 由步骤自己拼 —— 因为文件名规则（`<replay_id>.mp4`、`f_%04d.jpg`、`<起>-<止>`）属各步骤的业务语义，放进 `Workspace` 会让它变成"路径工具大杂烩"。

**不派生 `models/`** —— plan §5.1 列了它但 Step 1 不用（ADR-005 已被取代、embedding 不装），等真有步骤需要时再加一行属性。

**无行为、无校验、不建目录。** 目录创建由写入方 `mkdir(parents=True, exist_ok=True)` 负责（现有 `UploadLedger.save` 已这样做）。`Workspace` 若顺手建目录，会让"只读步骤"（如 `peek`）产生副作用。

### 2. `StepConfig` —— 每个步骤一个 dataclass，`config.toml` 的 `[steps.<name>]` 一一对应

```python
@dataclass(frozen=True, slots=True)
class DownloadConfig:
    chunk_bytes: int = 8 * 1024 * 1024
    max_attempts: int = 3
    backoff_base: float = 2.0


@dataclass(frozen=True, slots=True)
class MatchConfig:
    mode: Literal["off", "llm", "embedding"] = "llm"
    max_tokens: int = 8000  # ADR-007：≥8000，3000 会推理截断
    frames_per_call: int = 6  # ADR-009
```

`cfg` 参数不是全局大对象，而是**按步骤名取出的那一段**：CLI 按 `<step>` 名从 `config.toml` 取 `[steps.<name>]` → 构造对应 dataclass → 传入。

**硬规定**：

| 规定 | 理由 |
|---|---|
| 一个步骤一个 config dataclass，**不共用** | 共用会让无关字段互相污染；改了 `match.max_tokens` 不该影响 `download` 的解析 |
| **顺序、开关步骤不进 config** | ADR-006 决策 2：`config.toml` 只放参数，不放顺序 |
| 业务判据阈值**必须**进 config（`min_gap_days`、`floor`、`quota` 等） | STD-002 判据："改这个值等于改产品定义吗？" |
| 默认值只写在 dataclass 定义处，`config.toml` 省略即用默认 | STD-002；避免"默认值有两处真相" |

**`StepConfig` 是一个 Union（各步骤 config 的联合类型），步骤函数签名里写自己的具体类型** —— 即 `download.run(ws: Workspace, cfg: DownloadConfig, report: ReportWriter) -> StepOutcome`，不是 `cfg: StepConfig`。注册表里 `StepFn` 保留 Union 形态做类型擦除。

### 3. `StepOutcome` —— 状态三态 + 退出码映射，不在 outcome 里塞业务数据

```python
@dataclass(frozen=True, slots=True)
class StepOutcome:
    status: Literal["ok", "warn", "failed"]
    exit_code: Literal[0, 1]
    artifacts: tuple[Path, ...] = ()  # 本步骤产出的路径
    skipped: tuple[Path, ...] = ()  # 幂等命中跳过的路径
    message: str = ""
```

| 场景 | `status` | `exit_code` |
|---|---|---|
| 全部成功 | `ok` | 0 |
| **幂等命中已跳过** | `ok` | 0 |
| 有警告（如单款时长越界、无主图款） | `warn` | 0 |
| 硬失败（下载 404、款清单为空） | `failed` | 1 |
| 参数错误 | 由 CLI 层拦，不进 step | 2 |

**四条硬规定**：

1. **`StepOutcome` 不含业务数据，只含路径。** ADR-006"只传路径不传业务数据"在返回值上同样成立 —— 下游要业务数据自己去读文件（文件即接口，ADR-008）。
2. **`artifacts` / `skipped` 分开两个字段。** 幂等命中是"没产出但也没失败"，与"产出了"必须可区分（STD-002：幂等命中不是失败）。
3. **"部分成功"不新增状态。** 一批 10 条成功 7 条 → `status="warn"`、`artifacts` 装 7 条路径、`message` 写"3 条失败"，失败明细在 `ReportWriter` 里。理由：新增 `partial` 状态会让退出码映射变成两套（`partial` 该返回 0 还是 1？），而 STD-002 要求退出码语义全局统一。
4. **`message` 只放一句话人类可读摘要**，不塞结构化失败列表 —— 结构化明细归 `ReportWriter`（STD-002：step 内禁止 `print`）。

### 4. `ReportWriter` —— 唯一写报告的通道，`StepOutcome` 与报告职责不重叠

`report` 参数只负责"逐条明细 + 汇总"（已有 `report.py` 197 行实现可直接留用），`StepOutcome` 只负责"这一步整体怎么样"。两者不互相复制：明细在 report，结论在 outcome。

## 否决的替代方案

| 方案 | 否决理由 |
|---|---|
| **全局 `Config` 大 dataclass 传给所有步骤** | 字段互相污染；新增步骤要改全局类 |
| **`StepOutcome` 用异常表达失败** | 警告与"部分成功"无法用异常表达；退出码映射会散落到 CLI 层 |
| **`StepOutcome` 增加 `partial` 第四态** | 退出码语义分叉（STD-002 禁止）；"部分成功"本质是"有警告的 ok" |
| **`Workspace` 派生到文件名（`ws.raw_mp4(replay_id)`）** | 文件名规则属业务语义；违反 ADR-003"无行为" |
| **`StepOutcome` 带 `data: dict` 传业务数据** | 直接违反 ADR-006"只传路径"；诱导内存传数据绕过文件契约 |
| **等 V1a 写完再定契约** | 已有 6 个 CLI 调用点各不相同，越晚定改动面越大 |

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| **现有 6 个 `scripts/*.py` 要按新契约改** | 它们现在直接传 `Path` 给模块函数 | 逐个改；`ffmpeg.py` / `probe.py` / `report.py` 作为原语层**不改** —— 原语层本就该收裸 `Path` |
| **每个步骤多一个 config dataclass** | 5 个步骤 = 5 个小类 | 这是"默认值只在一处"的必要成本；每类仅 3–6 个字段 |
| **`StepConfig` Union 会让注册表类型变宽** | 各步骤 cfg 类型不同 | 各 `run()` 声明具体类型，注册表只做查找；mypy 不查注册表参数一致性 |
| **"部分成功"塞进 `warn` 可能被低估** | 失败 3 条与失败 9 条都报 `warn` | 失败数必须在 `message` 里显式写；报告列全部条目（plan 验收判据 5） |

## 最可能错的地方

**如果 V1a 实际只写 2 个步骤就停（下载能跑、切分质量不行），那么"每步骤一个 config dataclass + 三态 outcome"的粒度就偏细。**

但仍该按此定：粒度问题只在"步骤数远少于预期"时才是问题，而签名一旦统一（ADR-006 决策 3 的理由），新增第 3 个步骤的成本固定为 2 处必改 + 2 处新增。**真正怕的是不定 —— 现在 6 个 CLI 已经各写一遍了。**

## 不在本 ADR 范围内

- **步骤签名与注册表本身**：[ADR-006](006-step-abstraction.md)。
- **落盘产物格式**（`segments/*.json` 的字段、`Confirmed | NeedsConfirm`）：[ADR-008](008-data-contract.md)。
- **退出码 0/1/2 的全局语义**：STD-002（本 ADR 只做映射，不重新定义）。
- **`workspace_id` 在账本记录里的字段**：ADR-003 决策 3（已有）。
- **`upload.py` 账本 JSON 数组 → JSONL 改造**（plan §5.2）与 **P-7 幂等语义改造**（plan §6.6）：属执行细节，不构成架构决策。
