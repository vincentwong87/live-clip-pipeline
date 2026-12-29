# 052 — 2.3 验收验证：评测隔离 / 门禁 warning / 回退演练 / 可复现

- **日期**：2026-12-28
- **基线**：`release/v2.4` @ `ccd770c`（含 2.3 全部产出）；`data/benchmark/v1/baseline/metrics.json`（sha256 `c3c5f3bb…6b1d`）
- **执行方**：05（自动化测试）—— 只跑验证 + 留档，**不改生产代码、不碰 gold**
- **对应验收项**：spec 005 §6 `S-2.3-2`（评测隔离）/ `S-2.3-6`（门禁 warning）/ `S-4`（回退演练）/ `S-2.3-5`（可复现）
- **原始取证**：`docs/research/evidence/052-v23-acceptance/`（本机目录；**`docs/research/evidence/` 在 `.gitignore` 内不进库**，关键数字全量摘录在本文）
- **评测命令**（统一）：`uv run --offline python scripts/benchmark.py run --version v1 --baseline data/benchmark/v1/baseline`

## 结论总表

| 验收项 | 结论 | 一句话证据 |
|---|---|---|
| S-2.3-2 评测隔离 | ✅ **达成** | 评测前后生产目录 2411 个文件指纹全一致（`tree_digest` `e91a05bd…cc7` 前后相同）；`runs/` 前后均不存在；评测只新增 `reports/` 两份报告 |
| S-2.3-6 门禁 warning | ✅ **达成**（机制验证，见 §二「降级说明」） | 受控改动 → diff 报告给出「退化指标：unmatched_count」+ 总评 `退化`，**命令退出码仍为 0**；恢复后复验 `通过`、基线 sha 不变 |
| S-4 回退演练 | ✅ **达成** | `apply.py revert` 追加一条 `revert` 台账记录（143→144 行，前 143 行逐字节不变，本体 STD-005 sha 不变，重复调用幂等）；`git revert` 在临时 worktree 干净回退 HEAD（`ca15631`，树与父提交零差异） |
| S-2.3-5 可复现 | ✅ **达成** | 连跑两次 `metrics`、`style`、逐场明细、结论**逐字段一致**（`metrics` sha 摘要两侧均为 `1aa12d8c5512c44d`），且均等于基线 |

---

## 一、S-2.3-2 评测隔离（不写账本 / 不发布 / 不调开拍）

### 做法

1. **评测前**对「生产目录」逐文件取指纹（脚本 `evidence/052-v23-acceptance/hash_production.py`）：
   - 范围：`data/ledger/`、`data/assets/`、`data/reports/`、`data/live_list.json`、两场 `data/sessions/<sid>/` 与 `data/recut/<sid>/`（全量 2411 个文件：1137 个非媒体文件取内容 sha256，1274 个媒体文件取 `size + mtime_ns`），以及 `runs/` 状态；
   - **排除** `data/benchmark/`：评测自己的版本目录（gold / snapshot / baseline / reports），写报告是预期产出；
   - 账本 / apply 相关文件实际命中：`data/assets/ledger.jsonl`（另 `data/ledger/upload.json`、`data/ledger/edited.json`、`data/assets/candidates/771988…/candidates.json` 在扫描范围内；两场 `recut/` 下无 `ledger*.json` / `apply*` 文件）。
2. 跑评测一次：`uv run --offline python scripts/benchmark.py run --version v1 --baseline data/benchmark/v1/baseline`
   - 退出码 0；结论「通过（三层均通过）」—— selection / lexicon / copy 均为「与基线一致（无变化）」；
   - 新报告：`data/benchmark/v1/reports/v1_20261228-182909.{md,json}`。
3. **评测后**重跑同一指纹脚本，逐项比较。

### 结果（前 / 后）

| 项 | 评测前 | 评测后 |
|---|---|---|
| 文件总数（非媒体 / 媒体） | 2411（1137 / 1274） | 2411（1137 / 1274） |
| `tree_digest` | `e91a05bdbdc61c42f01cacbb2d379fc5c21fbdc333329632a42ff092e8338cc7` | **同左（逐文件相同）** |
| `runs/` | `exists: false` | `exists: false` |
| 账本文件（评测前 sha256 前 16 位） | `data/assets/ledger.jsonl` `c2e78a181f56af61` / `data/ledger/upload.json` `8f5772276dfe9cfa` / `data/ledger/edited.json` `3955285d2c73d4b6` | 同左 |

> ⚠️ 评测窗口之后执行了 §三 的 `apply.py revert` 演练，该台账被合法**追加**了一行（详见 §三）；§一 的「零变更」结论指评测命令本身的窗口（前 / 后两次清单完全一致）。
> 评测不调 LLM（`[benchmark.llm_eval] enabled=false` → `llm_eval.status=disabled`）、不调开拍、不开网络；`code_version` 取自只读 `git` 查询。

---

## 二、S-2.3-6 门禁 warning 真改验证（改参数 → diff 报告 → 留档，不阻断）

### 降级说明（如实记录：为什么不是「真改生产参数后重跑」）

先按「真改参数 + 重跑受影响步骤」做了一轮**零豆探针**：备份生产 `data/recut/7719888801599179541/scoring/` 与整个 `snapshot/` 后，未改任何参数直接重跑
`run_step.py scoring --root data --config config.toml --session 7719888801599179541 --style dense`。结果：

| 对比 | 快照冻结的 `quality_score.json`（基线输入） | 当前重跑（未改参数） |
|---|---|---|
| 行数 | 23 组 | 20 组（缺 4 / 11 / 19 组） |
| 未命中词 | 52 个 | 49 个 |
| 同组分数 | — | `final_score` 等逐项不同 |

⇒ **v1 快照冻结于 12-21，此后生产上游产物（sessions/segments 等）已变化**；在当前基线上「重跑生产步骤 → 刷新快照 → diff」会把**历史漂移**混进变化点，无法干净归因到本次参数改动。探针跑完已立即从备份恢复生产 scoring 目录（`quality_score.json` sha 恢复为 `9abb605c31a7…`，与快照一致），未留下任何改动。

⇒ 按 prompt 允许的零豆替代口径，本轮在**冻结快照输入**上做一笔**受控注入**（等价于「改词库导致某词由命中变未命中」后的产物变化），验证门禁 diff 机制本身：

### 受控改动

- 改动对象：`data/benchmark/v1/snapshot/7719888801599179541/scoring/unmatched_words.json`（**未碰 gold**）
- 注入内容：追加 `{"word": "盘扣", "count": 1}`（「盘扣」是 STD-005 强卖点词、原不在未命中清单里 —— 模拟词库误删该词后它变成未命中词）
- sha256：改前 `f425b74e77a8a6f005feac4a20cc63f0da92341c20569e010925e841b7725946` → 改后 `4fd37ec94a0de80d66e07c88fcf3b3f67517b3d3ce0fafdce14462c156221210`
- 基线 `metrics.json` sha256 改前 / 改后均为 `c3c5f3bb…6b1d`（**未动**）

### 门禁结果

执行 `benchmark.py run --version v1 --baseline data/benchmark/v1/baseline`：

- **退出码 = 0**（结论为「退化」也不阻断，符合 ADR-054 决策 4 warning 形态）
- 报告：`data/benchmark/v1/reports/v1_20261228-183107.{md,json}`（自动留档在 `reports/`）
- 总评：**退化**（至少一层判定退化）
  - selection：通过（样本 64，与基线一致）
  - lexicon：**退化**（样本 212，退化指标：`unmatched_count`）
  - copy：通过（样本 22，与基线一致）
- diff 变化点摘录：

| 层 | 指标 | 基线 | 当前 | Δ | 方向 | 判定 |
|---|---|---|---|---|---|---|
| lexicon | `unmatched_count` | 212 | 213 | +1 | 越低越好 | **退化** |
| lexicon | `unmatched_occurrences` | 213 | 214 | +1 | 观察项 | 观察 |

### 验完恢复

- 用备份还原快照文件：`unmatched_words.json` sha 回到 `f425b74e77a8…`；
- 复跑 `run --baseline …`：退出码 0，结论「通过（三层均通过）」，报告 `v1_20261228-183113.{md,json}`；
- 生产 scoring 目录 sha 与快照一致（`quality_score.json` `9abb605c31a7…` / `unmatched_words.json` `f425b74e77a8…` / `group_transcripts.json` `d8e2efb5f706…`）；
- `config.toml`（sha `2bcf9135faf0d812…`）、STD-005（sha `730cb4e670d0…`）未被改动。

> 📌 **给后续/02 的观察**：S-2.3-6 若要做「真改生产参数」的端到端验证，需要 `benchmark.py snapshot` 与生产产物同代重建基线（或在新版本 v2 上验证），否则不能保证 diff 只反映当次改动。本轮已把该漂移实证留档。

---

## 三、S-4 回退演练（apply revert 台账 + git revert）

### 3.1 资产台账 revert（`scripts/apply.py revert`）

- 选中的「最近一次已生效资产变更」：台账第 46 行 `selling_class:035ea565`「骆驼元素」卖点分类改分类（`edit`，2026-12-19T21:17:49+08:00，`changed_file=docs/standards/005-fabric-glossary.md`）
- 执行：`uv run --offline python scripts/apply.py revert selling_class:035ea565` → **退出码 0**
- 输出：「将记台账（revert）：骆驼元素（selling_class:035ea565）—— 不改本体」→「✅ 台账已记 revert。本体回退请用 git revert」
- 追加的台账记录（第 144 行）：

```json
{"ts": "2026-12-28T18:29:34+08:00", "asset_type": "selling_class", "fingerprint": "selling_class:035ea565", "action": "revert", "word": "骆驼元素", "semantic": "撤销变更：「骆驼元素」卖点分类 — → 强·文化故事（经 edit 改后生效）", "evidence": "revert 于 2026-12-28T18:29:34+08:00", "confirmed_by": "cli", "changed_file": "docs/standards/005-fabric-glossary.md"}
```

- 校验：`data/assets/ledger.jsonl` 143 → 144 行，**前 143 行逐字节一致**（纯 append）；STD-005 sha 前后同为 `730cb4e670d0f266…`（本体未动）；再执行一次输出「已回退，无需重复：骆驼元素（selling_class:035ea565）（未改本体、未记账）」且行数不变（幂等）。

### 3.2 git 层面回退演练（临时 worktree，不留痕）

- 在 `/tmp` 建 detached worktree（`git worktree add --detach`，指向 `HEAD` = `ccd770c`），不碰工作区、不建分支、不 push。
- **尝试 1（回退非 HEAD 提交）**：`git revert --no-edit 0d652ba` → **冲突** `CONFLICT (content): Merge conflict in CHANGELOG.md`（因后续 `ccd770c` 也改了 CHANGELOG 同一区域）→ `git revert --abort` 恢复干净。
- **尝试 2（回退 HEAD）**：`git revert --no-edit HEAD` → 干净生成 `ca15631 Revert "docs(01): 2.4 spec 草案 v0.1 …"`（4 files changed, 151 deletions）；校验 `git diff --stat ccd770c^ HEAD` **0 行**（树与目标父提交完全一致）。
- 演练结束后 `git worktree remove --force`，主仓库无分支 / 提交残留。

**结论**：`apply.py revert` 只做审计留痕（不改本体，本体回退走 `git revert`）；台账可追溯、append-only、重复回退幂等；`git revert` 对 HEAD 干净可回退，对已被后续提交改过同一区域的旧提交会冲突，需人工解冲突或先回退后续提交（与常规 git 使用一致）。

---

## 四、S-2.3-5 可复现（确定性指标连跑两次一致）

- 连续执行两次 `run --version v1 --baseline data/benchmark/v1/baseline`（只读对比，不落基线）：
  - run 1：退出码 0，报告 `v1_20261228-182918.json`（`generated_at 2026-12-28T18:29:18+08:00`）
  - run 2：退出码 0，报告 `v1_20261228-182919.json`（`generated_at 2026-12-28T18:29:19+08:00`）
- 比较结果：
  - `metrics` 全量相等：**True**（sha256 摘要两侧均 `1aa12d8c5512c44d…`）
  - `style` 相等：**True**（均为 `None` —— v1 manifest 未记 style；跨风格「不可判」逻辑由单测覆盖）
  - 逐场明细 `sessions` 相等：True；结论 `conclusions` 相等：True
  - run 1 的 `metrics` 与 `data/benchmark/v1/baseline/metrics.json` 的 `metrics` 相等：**True**
  - 两次报告唯一差异 = `generated_at`（1 秒时间戳），非指标字段
- 两次均 `结论：通过（三层均通过）`（`selection` 样本 64 / `lexicon` 样本 212 / `copy` 样本 22，均「与基线一致（无变化）」）。

---

## 五、证据文件清单（本机 `docs/research/evidence/052-v23-acceptance/`，gitignore 不入库）

| 文件 | 内容 |
|---|---|
| `hash_production.py` | 生产目录指纹脚本（可重跑复现 §一） |
| `isolation_before.json` / `isolation_after.json` / `isolation_compare.txt` / `isolation_run.txt` | §一 前/后全量清单、比较结论、评测 stdout |
| `gate_warning/gate_change.json` / `gate_warning_run.txt` / `v1_20261228-183107.{md,json}` / `gate_restore_verify.txt` / `scoring_rerun_drift_stdout.txt` | §二 受控改动记录、退化 diff 报告、恢复复验、漂移探针 |
| `revert/ledger_before.jsonl` / `ledger_revert_record.jsonl` / `revert_run.txt` / `ledger_append_only.txt` / `gitrevert_*.txt` / `gitrevert_summary.json` | §三 台账前后与追加记录、幂等输出、git revert 冲突案例与干净回退日志 |
| `repro_run1.txt` / `repro_run2.txt` / `repro_run1_report.json` / `repro_run2_report.json` / `repro_compare.txt` | §四 两次运行输出、完整报告与比较结果 |
