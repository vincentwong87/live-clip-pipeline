# ADR-056 — benchmark 代码/数据分离（代码公开、gold 数据私有）

**状态**：proposed
**日期**：2026-12-28
**关联**：[ADR-051](051-benchmark-evaluation-system.md)（benchmark 体系）｜ [ADR-055](055-benchmark-input-snapshot-self-contained.md)（快照自包含）｜ [STD-013](../standards/013-gold-labeling-sop.md)（标注手册）

## 背景

benchmark 的资产分两类，可见性诉求相反：

- **评测代码**（`src/liveclip/benchmark/` + `scripts/benchmark.py` + 辅助脚本）：工程产物，可公开、可复用。
- **gold 数据与标注结果**（`data/benchmark/` 的 gold/manifest/baseline/snapshot）：含真实直播 ASR 口播原文、产品画面描述、商业话术与卖点词库、以及 L4 成片（真人肖像）。这些**不应公开**。

现状 `data/*` 被 gitignore（「数据不备份」红线），gold 数据纯本地、不进任何 git——「不公开」天然满足，但「版本化 / 可追溯 / 可备份」没满足：gold 改一次没有 commit 记录，误删即不可逆（人标成本）。

## 决策

### 1. 代码公开、数据私有，双仓分离

- **代码**：随 live-clip 主仓库（可公开）；将来可拆独立 public 仓，不在本 ADR 范围。
- **数据**：gold + manifest + baseline + snapshot json（<500K）进**独立 private git 仓库**。

### 2. 数据版本化载体 = private git（不是「不进 git」）

gold 是「黄金标准」，需要 commit 可追溯、diff 门禁可比、误删可恢复。数据极小（<500K），private git 是满足「版本化 + 不丢失 + 不公开」三者兼得的最佳载体。

### 3. `data/benchmark/` 作为嵌套独立仓库

`data/benchmark/` 下 `git init` 成独立仓库（自带 `.git`），gold 数据在该仓内版本化。主仓库 `data/*` 继续 ignore，**gold 数据绝不混进 public 仓**。`data/benchmark/` 的 remote 指向 private GitHub 仓库（或暂不设 remote，仅本地版本化）。

### 4. L4 成片 mp4 不进任何 git

成片 mp4（真人肖像 + 大体积）留在本地，`*.mp4` 全局 ignore；丢失可由 `scripts/` 重新生成。快照 json 足够支撑 L1/L2/L3 评测复现。**L4 的「看片判对错」复核依赖本地快照 mp4**（ADR-055 决策 4 默认快照到 `snapshot/<sid>/trimmed/`，被 `*.mp4` ignore 挡在 private 仓外），因此 **L4 复核只能在标注当刻的本地机完成，跨机/换人复核 L4 不可行**——这是「数据不公开」隐私决策的固有代价，不是待修缺陷。

## 备选与否决理由

| 方案 | 否决理由 |
|---|---|
| gold 数据解除 ignore 进 public git | 数据（口播/画面/话术/肖像）被公开，违背核心诉求 |
| 数据完全不进 git、只留本地 | 不满足版本化/可追溯/备份；误删不可逆 |
| 数据加密后进 public git | 增加加解密链路，且「加密≠可撤销公开」，风险不可控 |
| 数据放私有网盘/对象存储 | 缺 commit 级 diff 与门禁对账语义 |

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| 双仓操作成本 | 数据与代码分离，clone/更新要两步 | 数据仓操作频次低（标注完才 commit），可接受 |
| 嵌套 .git 认知负担 | `data/benchmark/.git` 与主仓并存 | `data/*` ignore 使主仓不可见，边界清晰 |

## 验证方式

- `data/benchmark/` 内 `git log` 有 gold 的 commit 历史；主仓库 `git status` 不出现 `data/benchmark/` 任何内容。
- 主仓库 `git ls-files data/` 为空（数据零追踪进 public 仓）。

## 不在本 ADR 范围内

- 拆 benchmark 代码为独立 public 仓（3.0 或后续）。
- 多标注人协作、CI 自动跑门禁（3.0 再议）。
- 数据仓的 remote 落地（建 private GitHub 仓库需人工操作，此处只定架构）。
