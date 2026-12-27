# ADR-020 — 目录分层与 data 生命周期

**状态**：accepted
**日期**：2026-12-10
**关联**：[ADR-003](003-tenant-reservation.md)（路径派生挂载点）；[ADR-006](006-step-abstraction.md)（步骤抽象）；[ADR-018](018-pipeline-orchestration.md)（编排）；[STD-004](../standards/004-step-contract-semantics.md)（步骤契约语义）
**影响范围**：`src/liveclip/` 目录结构、`data/` 生命周期、`scripts/` 归类

---

## 背景

随 1.0 功能落地，`src/liveclip/` 里「纯工具」与「业务逻辑」混在同一层：`config.py` / `workspace.py` 这类基础件和 `copy.py` / `preselect.py` 这类业务模块拍平堆放，读目录时无法一眼分清哪层是地基、哪层是业务。同时 `data/` 的「哪些该留、哪些该清」没有明文约定，靠人脑记。

## 决策

### 1. `src/liveclip/` 轻量分层：core/ 工具层 + 业务层拍平 + steps/ 编排层

只拎出 9 个「纯计算 + 本地文件 IO、无业务编排」的基础模块进 `src/liveclip/core/`：

`config` `errors` `outcome` `hashing` `ffmpeg` `probe` `workspace` `report` `meta`

- **core/**：工具层 —— 被所有业务模块依赖的地基，自身不含业务流程。
- **业务层保持拍平不动**：`audit` `burn` `copy` `cover` `cut` `download` `feishu` `frames` `gap` `l1` `ledger` `match` `package` `preselect` `segment` `upload` —— 不做二次分层（V1 单场串行，再拆没有收益）。
- **steps/**：编排层 —— 实现 `run(ws, cfg, report) -> StepOutcome` 契约（ADR-006）。

**否决的替代方案**：按环节（download/segment/cut…）再建一层子包 —— 业务模块之间互有依赖（如 `preselect` 依赖 `ledger`/`segment`），按环节分只会造出循环依赖或重复归类；core/ 已足够表达「地基 vs 业务」的区分。

### 2. data 四类生命周期

`data/` 是唯一数据根（由 `Workspace` 派生）。四类生命周期：

| 类别 | 目录 | 处置 |
|---|---|---|
| **持久** | `data/ledger/` | **不入 git**（本地保留，2026-12-10 用户定，见决策 3） |
| **交付** | `data/sessions/<id>/clips/_packaged/`、`data/reports/` | 本地保留，不入 git |
| **中间** | `data/sessions/<id>/raw/`、`segments/`、`clips/_dense` / `_pending`、`unmatched/` | 默认直删，可 `--archive` 归档（见决策 4） |
| **缓存** | `data/cache/` | 可再生，随时可删 |

> **2.0 变更（2026-12-11）**：场次内聚 —— `data/raw|segments|clips|unmatched` 平铺
> 改为 `data/sessions/<id>/` 下内聚（ADR-018 决策 9 方案 B / plan §6.1）。
> **账本仍全局**（`data/ledger/`，跨场共享）。
> 归档单位 = 一场 = `data/sessions/<id>/` 一个子树 ⇒ 挪一个目录即可（原子）。

> **2.1 变更（2026-12-27，用户拍板整改）**：补全目录表 + 固化「按步骤产物清单」+ spike 生命周期。
>
> 四类生命周期目录表，补 2.0/2.1 新增目录的归类：
>
> | 类别 | 目录 | 处置 |
> |---|---|---|
> | 持久 | `data/ledger/`、`data/assets/ledger.jsonl` | 本地保留，不入 git |
> | 交付 | `data/sessions/<id>/clips/_packaged/`（含 `<key>.cover.jpg` 封面内联）、`data/reports/` | 保留（成片 8 豆/条、封面 15 豆/条，不可退） |
> | 中间 | `data/sessions/<id>/raw|segments|unmatched|audio/`、`data/recut/<id>/`、`data/assets/candidates/` | 默认直删（`--archive` 才归档），重跑便宜 |
> | 缓存 | `data/cache/` | 可再生，随时删 |
>
> **收编进 Workspace（2026-12-27）**：`assets/`、`archive/` 已收编进 `Workspace`（全局部分 property `assets` / `archive`），路径派生权威从「脚本硬编码」回到「Workspace 单点」；`archive_session.py` 白名单改用 Workspace 派生并补上 `audio/`。
>
> **`data/spike/` 显式排除**：开发期实验数据（dense 实验 / e2e 冒烟沙箱 / bug 验证），**不属于生产链路「原始/过程/结果」任何一类**。结论已进 `docs/research/` / `docs/adr/`，数据闭环即删，不归档、不保留。实验若需长期留档，进 `data/benchmark/`（ADR-051），不进 spike。
>
> **按步骤产物清单**（查找索引。否决「按步骤编号重构目录」—— 收益仅美观，代价 = 重写 `workspace.py` + 全量路径 + 测试回归 + 存量迁移，不划算）：
>
> | 步骤 | 产物 | 落点 |
> |---|---|---|
> | download | `<id>.mp4` + timeline.json | `sessions/<id>/raw/` |
> | asr | transcript.json | `sessions/<id>/segments/` |
> | analyze | analysis_llm.json | 同上 |
> | segment | plan.json | 同上 |
> | subclip | subclips.json + 子片段 | 同上 |
> | recut_candidates | `groupNN_素材.mp4` | `recut/<id>/` |
> | subcopy | copy.json + orphan_groups.json | `sessions/<id>/segments/` |
> | scoring | quality_score.json | `recut/<id>/scoring/` |
> | match | match_result.json | `recut/<id>/match/` |
> | trim15concat | `groupNN_精剪.mp4` | `recut/<id>/trimmed/` |
> | package | 成片 | `sessions/<id>/clips/_packaged/` |
> | cover | 封面 | `sessions/<id>/clips/_packaged/<key>.cover.jpg`（内联，无独立 `_cover/`） |
> | upload_prepare | upload-prepare-*.json | `reports/` |
> | publish | 发布记录 | `ledger/` |

### 3. ledger **不入库**（2026-12-10 用户定，原为「入 git」）

**原决策**（2026-12-10 早）：`.gitignore` 用 `data/*` + `!data/ledger/`，账本是幂等闸门，丢了它查重与审计失去校准数据，代价高于体量（K 级 JSON）⇒ 作为「数据不备份」红线的**唯一例外**入库。

**现决策**（用户 2026-12-10 定「public 前清理」）：**账本也入库的规则取消**，`data/` 整体不入 git（含 `data/ledger/`）。**理由**：账本含真实业务数据 —— 真实 TikTok `platform_video_id`、真实款号、真实发布记录 ⇒ 仓库 public 后这些会公开。**幂等闸门与隐私的取舍上，用户选隐私**。

**代价与缓解**：

| 代价 | 说明 | 缓解 |
|---|---|---|
| 幂等闸门随机器丢失 | 换机/重装后 `data/ledger/upload.json` 为空 ⇒ 已发过的款可能被当新稿重发 | 本地保留 + 归档（`scripts/archive_session.py` 保留 `data/ledger/`）；真要跨机用，走人工导出导入（**待定，2.0 再议**） |
| 查重校准数据丢失 | `edited.json` 是「已剪过哪些款」的判据 | 同上；`deleted.jsonl` 同理 |
| 文档口径需同步 | 本 ADR 与 README 的「唯一例外」表述同时失效 | 已同步（见本决策 + README「数据」表） |

### 4. 中间态默认直删；`--archive` 才归档（2026-12-27 用户改口径）

`scripts/archive_session.py`：把一场直播的中间态删掉（或 `--archive` 归档），保留 `_packaged` + `ledger` + `reports`。

- **原决策**（2026-12-10）：默认 **move**（可回查、可反悔），`--purge` 才是直接删。依据：磁盘不紧张时，删中间态唯一收益是省空间，代价是「回看原片/帧」不可逆 —— 不对称，默认归档更稳。
- **现决策**（2026-12-27 用户改）：默认直删，`--archive` 才归档。依据：除「开拍」三环节（成片 8 豆/条、封面 15 豆/条、发布不可逆）外，其余中间态均可便宜重跑（ffmpeg 本地计算 / Flash 模型几十 K token）；归档「可回查」的收益不足以覆盖「目录膨胀、易误判」成本；需长期留档的评测数据由 `data/benchmark/` 承接（ADR-051），不进 `archive/`。

### 5. run_step.py **保留**为简单步骤薄壳执行器（不废弃）

> **这是对原方案（曾提议废弃 run_step）的修正。**

`run_batch.py` 用 subprocess 调 `run_step.py` 跑 download / segment / cut（ADR-018 决策 1 的链路前三步）。它承担的是「download/segment/cut 三个简单步骤的参数解析 + 退出码映射」，复杂步骤另有独立 `run_*.py`。**现定位：download/segment/cut 简单步骤薄壳，复杂步骤用独立 run_\*.py**。废弃它 = run_batch 的前三步要重写一遍薄壳逻辑，零收益。

### 6. archive/poc/ 整体删

37 个 PoC 残留文件，结论早已进 `docs/adr/` 与 `docs/research/`（007/009 等）。原 `.gitignore` 里对 `archive/poc/models/` 等的排除规则随目录一并失效，可留可清。删除前把 3 处 ADR 对 `archive/poc/` 文件路径的引用改为「结论见本 ADR 正文」，实测数字不动。

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| **core/ 分层引入一次全库 import 改动** | 9 个模块的 `from liveclip.X` → `from liveclip.core.X` | 一次性 grep 全改，测试回归兜底 |
| **归档目录随时间膨胀** | `data/archive/`（仅 `--archive` 时产生）只进不出 | 人工删整目录；默认直删故不常产生 |
| **`.gitignore` 的 `data/*` 例外写法** | ~~若将来有其它 data 子目录要入库需再加例外~~ **已失效**（2026-12-10 起 `data/` 整体不例外，无任何 data 子目录入库） | 新增入库项须再走 ADR，并同时评估是否含真实业务数据 |

## 最可能错的地方

- **core/ 越界**：把业务模块（如 `frames.py` 有抽帧业务语义）也塞进 core/ —— core/ 判据是「无业务编排的纯工具」，业务层保持拍平。
- **归档/删除时误动 `_packaged`**：`archive_session.py` 的中间态清单是白名单式硬编码（raw/_dense/_pending/unmatched/audio），不扫目录、不碰 `_packaged`，避免「顺手动交付物」。
