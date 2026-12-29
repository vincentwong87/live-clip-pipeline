# ADR-060：数据目录按生命周期分层，来源降级为 unit_id 前缀，benchmark 代码迁出主仓

**状态**：proposed
**日期**：2026-12-29

## 背景

3.0 引入快手素材后，`data/` 顶层的组织问题暴露出来：顶层同时混了「按单位聚合」（`sessions/`、`recut/`）和「按性质聚合」（`benchmark/`、`ledger/`、`reports/`、`cache/`、`assets/`）两套维度。再平铺一个 `kuaishou/` 会加剧混乱。

同时 `benchmark` 相关的代码（标注 / 评测）散在 `src/liveclip/benchmark/`，而其数据（gold / 报告）在独立的 `data/benchmark/` 私有仓，代码与数据分处两仓，与「标注的数据、代码、结果内聚管理」的诉求相悖。

## 决策

### 1. 顶层按「数据生命周期」分层，来源不占目录层

```
data/
├── raw/<unit_id>/        # ① 原始素材（不可变，只增不删）
├── work/<unit_id>/       # ② 过程数据（可重算，可安全清理）
├── output/<unit_id>/     # ③ 成片（交付物，要备份）
├── benchmark/            # ④ 标注/评测（独立私有仓：代码 + gold + 报告）
├── ledger/               # 账本（机器 truth，append-only）
├── mapping/              # 商品映射（人工主数据，不入主仓）
├── reports/              # 报告（人读）
├── cache/                # 缓存（可清）
└── assets/               # 可复用资产（表达/款图/封面候选）
```

顶层语义单一：**raw 存、work 算、output 交、benchmark 评、ledger 记、mapping 映、reports 看、cache 清、assets 复用。**

`<unit_id>` 的目录展开因来源而异（见决策 2）：TikTok 单层 `raw/tt_<replayId>/`；快手两层 `raw/ks_<itemId>/<videoId>/`（商品→回放）。来源仍不占「顶层」目录层，但快手的「一对多」在 unit_id 内部用第二段 + 目录第二层表达。

### 2. 来源降级为 `unit_id` 前缀 + meta 字段

「来源（platform）」不再是一层目录，而是 `unit_id` 的前缀：

- 快手讲解回放 → `unit_id = ks_<itemId>_<videoId>`（两段：商品主键 + 回放子项）
- TikTok 回放 → `unit_id = tt_<replay_id>`（单段：场次主键）
- `meta.json` 记 `platform` + `source_id`（=videoId）+ `item_id`（快手）

`unit_id` 里的第二段（快手 `_<videoId>`）与目录第二层（`ks_<itemId>/<videoId>`）是「商品:回放一对多」的表达，不是「来源」目录层。来源仍只是前缀，不在顶层占目录。当前来源只有 2 个，前缀够用；将来来源变多再议加目录层（YAGNI）。

### 3. 现状 → 新结构映射

| 现状 | 新位置 |
|---|---|
| `sessions/<sid>/raw/` | `raw/tt_<sid>/` |
| `sessions/<sid>/segments/` | `work/tt_<sid>/segments/` |
| `sessions/<sid>/audio/` | `work/tt_<sid>/audio/` |
| `sessions/<sid>/unmatched/` | `work/tt_<sid>/unmatched/` |
| `sessions/<sid>/clips/_packaged/` | `output/tt_<sid>/` |
| `sessions/<sid>/clips/{_pending,_rejected}/` | `work/tt_<sid>/clips/` |
| `recut/<sid>/` | `work/tt_<sid>/recut/` |
| 快手（新增，无历史迁移） | `raw/ks_<itemId>/<videoId>/` `work/ks_<itemId>/<videoId>/` `output/ks_<itemId>/<videoId>/` |
| `ledger/` `reports/` `cache/` `assets/` | 不变 |
| `benchmark/` | 不变（独立仓，补入代码） |
| `spike/` `live_list.json` | 03 归位（实验区 / 输入源清单，见 prompt） |

### 4. benchmark 代码迁出主仓，src 只留生产链路的质检/门禁

- **迁出**（到 `data/benchmark/` 独立私有仓）：`src/liveclip/benchmark/{__init__, eval, label, manifest, report, snapshot}.py`，连同 `core/config.py` 里的 `BenchmarkLlmEvalConfig` + `load_benchmark_llm_config`（全仓仅 benchmark 使用）。
- **留在 src**（生产链路的质检/门禁，与离线评测职责不同）：
  - `audit.py` —— 成片机械校验（spec 环节 4）
  - `core/config.py::GateConfig` —— 「上传点发布」条件关口放行判据
  - `steps/scoring.py` 的质检清单（`quality_checklist` / `verdict` / `HardFailure`）
  - `glossary.py` 的封面质检消费

## 理由

1. **生命周期差异化管理是硬需求**：raw 永久留（删了不可再生）、work 可清理（都能重算，省磁盘）、output 要备份（交付物）、benchmark 要版本化（独立仓）。性质不同，管理策略必须分开——这正是分层的实质收益，不只是「目录整齐」。
2. **来源是属性不是层级**：命名空间隔离（防跨平台 ID 撞车）用前缀即可，不需要一整层目录；Workspace 也不必感知 source 维度，改动更少。
3. **benchmark 是纯下游旁观者**：查证后确认 benchmark 对主仓的代码依赖仅 `BenchmarkLlmEvalConfig` 一处（且只有 benchmark 用），主仓其他模块**不 import benchmark**（零反向耦合）⇒ 迁出干净、零破坏。
4. **质检/门禁 ≠ 评测**：`audit.py` / `GateConfig` / 质检清单是发布前拦截（生产链路内），benchmark 是事后用 gold 复盘（离线旁观），职责不同，不可同仓混管。

## 后果

- **正**：目录语义单一；生命周期可差异化管理（raw/work/output/benchmark 各走各的清理/备份/版本化策略）；benchmark 代码+数据+gold+报告内聚一仓，自洽。
- **负 / 风险**：
  - **原子归档被打破**：归档/删除一个 unit 从「挪 `sessions/<sid>` 一个目录」变成「挪 `raw/` `work/` `output/` 三个同 id 目录」。缓解：归档脚本按 `<unit_id>` 三处一起挪，仍是一行命令。
  - **TikTok 链路一起迁**：不做「TikTok 旧结构 + 快手新结构」双轨（那才是不三不四），一次迁干净，需 04/05 回归。
  - **改动面**：主体是 `core/workspace.py`（拆 `raw_root`/`work_root`/`output_root` + property 派生），外加 benchmark/eval/label 里 `root/"recut"` 硬编码 + 数据迁移脚本 + 回归验证。

## 关联

- 上游：ADR-058（输入单位 video + 目录），ADR-059（三平台发布）
- 下游待补：取证结论（快手抓取方案 / 挂车入口）→ ADR-061+
- 落地任务：`prompts/prompt-03-30-data-layout.md`
