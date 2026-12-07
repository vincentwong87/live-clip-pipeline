# 文档索引

> **每个事实只有一个权威位置。** 别处只能链接，不能复述。
> 写作规范见 skill `spec-adr-authoring`。

## 三层分工

| 层 | 目录 | 只回答 | 生命周期 |
|---|---|---|---|
| **规范** | `docs/standards/` | 我们怎么做事（长期约定） | 长期有效，不会被 supersede |
| **调研** | `docs/research/` | 我们查到了什么（证据） | 可复用，结论会过期需标注 |
| **决策** | `docs/adr/` | 当时面临选择，选了 A 弃了 B，为什么 | 会被 supersede，旧文不删 |

判定：**"改这个值等于改产品定义吗？"** 是 → 规范或 config；**"有备选方案对比吗？"** 是 → ADR；**"是外部事实/证据吗？"** 是 → 调研。

## standards（常驻规范）

| # | 标题 | 一句话 |
|---|---|---|
| [STD-001](standards/dependency-admission.md) | 依赖准入标准 | 每个依赖须回答"被哪个环节用、去掉会怎样"；答不出 → 不引 |
| [STD-002](standards/cross-cutting-and-testing.md) | 横切约定与测试分层 | 横切四文件（config/workspace/errors/report）；退出码 0/1/2 统一；测试三层，CI 不下载任何东西；**测试断言不许 AI 改** |

## research（调研事实）

| # | 标题 | 一句话 |
|---|---|---|
| [RES-001](research/001-vision-embedding-selection.md) | 视觉 embedding 选型 | FashionSigLIP vs SigLIP vs 分类模型；跨域 R@10 46.6% vs 35.7% |
| [RES-002](research/002-tiktok-replay-mechanism.md) | TikTok 回放获取机制 | browser-use 取证；入口确定但形态不确定；cookie 导出会越来越堵；风控证据强度分布 |

## adr（决策记录）

| # | 标题 | 状态 | 一句话结论 |
|---|---|---|---|
| ~~001~~ | 依赖准入标准 | → 迁至 [STD-001](standards/dependency-admission.md) | 编号退休 |
| [002](adr/002-scoring-gate.md) | 选片打分闸门 | ✅ accepted | L1/L2 两层；**闸门在 Step 2 入口，Step 1 不丢片**；`floor ∧ quota` 双闸门 |
| [003](adr/003-tenant-reservation.md) | 多租户预留 | ✅ accepted | V1 零权限；只留 3 个挂载点（`Workspace(root, tenant_id)` / 账本 `workspace_id` / 凭据 profile） |
| [004](adr/004-replay-download-route.md) | 回放下载路线 | ✅ accepted | Playwright 只提取 URL，httpx/ffmpeg 下载；专用持久化 profile；**实施前须做 12 项手工验证** |
| [005](adr/005-vision-matching.md) | 视觉 embedding 匹配 | ⛔ **superseded by 007** | 降为 `match.mode=embedding` 兜底。**飞书图库上不可用**（正确答案排 158 名） |
| [006](adr/006-step-abstraction.md) | 步骤抽象与编排 | ✅ accepted | 步骤 = `run(ws, cfg, report)`；单一 `STEPS` dict 注册表；人做编排器 |
| [007](adr/007-llm-sku-matching.md) | LLM SKU 匹配 | ✅ accepted | MiniMax-M4 n×m 批量判定；**后处理不阻塞主流程**；`match.mode` 三态开关 |
| [008](adr/008-data-contract.md) | 数据契约 | ✅ accepted | 文件即接口；`Confirmed \| NeedsConfirm` 代数类型取代 `str\|None + bool` |
| [009](adr/009-frame-preselection.md) | 帧预筛 | ✅ accepted | 清晰度 + 稳定性 + 时间分散；**坏帧不是准确率下降，是调用直接失败** |

## 特性文档

| 文件 | 内容 |
|---|---|
| [specs/001-live-clip-pipeline/spec.md](../specs/001-live-clip-pipeline/spec.md) | 需求（what / why），验收标准 |
| [specs/001-live-clip-pipeline/plan.md](../specs/001-live-clip-pipeline/plan.md) | 架构与实施（how），六节骨架 |
| [CHANGELOG.md](../CHANGELOG.md) | 改了什么（一行一条） |

## 待你拍板

| # | 位置 | 问题 |
|---|---|---|
| **P-7a** | `tests/test_upload.py` | P-7（上传幂等改「强提醒 + 用户选择」）已批准，但两条断言固化了旧的硬拒绝行为。**测试断言不许 AI 改，需你授权** |

## 已关闭（2026-12-07）

| # | 结论 |
|---|---|
| **P-6 / C3** | 低分款混合剪辑**不做**，低分款进 `deferred/`（ADR-002 已同步） |
| **P-8** | Step 1 **不装** embedding 依赖；仅当 T17 决定做候选粗筛时重评 |
| **P-7** | 上传幂等改「强提醒 + 用户选择（跳过 / 仍然上传）」 |
| **P-4 / P-5 / P-9** | **搁置** —— 自动化测试交付暂停，既有断言不动 |

## ADR 生命周期

```
proposed → accepted → deprecated（决策不再需要）
                    → superseded by ADR-NNN（被新决策取代）
          → rejected（号码退休，文件保留）
```

**硬规则**：一份 ADR 只讲一个决策；编号永不复用；状态变更只改状态行；旧 ADR 不删（是历史）；用链接不复制。
