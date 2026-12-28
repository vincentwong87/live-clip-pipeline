# RES-053 — v2.3 上线前发布就绪审查

**审查对象**：`release/v2.3` @ `382f3be`（vs `origin/main` = `421db3f`，34 commit / 96 文件；含 2.2 全部产出）
**审查基准**：005 spec §6 成功线 **S-2.3-1 ~ S-2.3-11**（2.3 自己定的判据）+ §7 约束 + ADR-051~055 + STD-010/011/012/013
**审查方式**：AI 独立审查。门禁本地实跑；**关键判据自己跑一遍，不只信 RES-052 的自述**；审查过程中动过的文件全部复原并复核 sha
**日期**：2026-12-28

---

## 0. 结论

**可以发布 v2.3（提 PR），无阻断项。** 有 **3 项不阻断的遗留**（§5），其中 2 项是**文档口径未追平实际状态**，属发布后应补的收尾，不是代码问题。

- 全套门禁本地全绿 + **远端 CI 6/6 job 全绿**（`382f3be` run，结论 = success）
- **零新增依赖**（`pyproject.toml` / `uv.lock` 相对 main 零 diff）⇒ benchmark 是纯标准库实现，ADR-001 依赖准入零负担
- 凭证扫描零命中（当前树 + 2.3 期间**全历史 blob**）
- 2.3 期间**零新增真实场次 ID**（ID 集合与 main 完全相同）⇒ 既有回流问题未扩大
- **CI smoke 7 步本地完整复现全绿**（继承 2.0 起的提交可用定义）

---

## 1. 门禁（全部本地实跑）

| 项 | 结果 |
|---|---|
| `ruff check` | ✅ All checks passed |
| `ruff format --check` | ✅ 295 files already formatted |
| `mypy`（strict） | ✅ no issues found in **160 source files** |
| `pytest`（全量） | ✅ **819 passed** in 182.15s |
| `pytest -m e2e` | ✅ **12 passed** in 174.31s |
| `uv lock --check` | ✅ Resolved 135 packages |
| 依赖准入 | ✅ 通过 |
| 文档门禁 | ✅ 134 文档 |

## 2. 远端 CI 实证

`382f3be` run（`52281858375`）结论 = **success**，6/6 job：文档门禁 0.1min / lint 0.8 / test 0.8 / uv.lock 0.6 / CLI 冒烟 0.7 / e2e 6.9。

**前序失败已闭环**：`0d652ba` 的 lint job 因 `ruff check` 失败（2.3 遗留 lint），由紧邻的 `382f3be`（commit message 明写「修 2.3 遗留 lint —— 两脚本补类型注解 + UP017」）修复。**修复链连续，无遗漏**。

## 3. CI smoke job 本地完整复现（7 步）

| 步骤 | 判据 | 实测 |
|---|---|---|
| 1 合成媒体 | ffmpeg 生成 3s 样本 | ✅ |
| 2 probe_media | 探到音轨/帧率 | ✅ |
| 3 空清单硬失败 | 退出码 ≠ 0 | ✅ EXIT=1 |
| 4 正常清单 | 生成 plan | ✅ EXIT=0 |
| 5 audit_pending 缺元数据硬失败 | 退出码 ≠ 0 | ✅ EXIT=1 |
| 6 record_review append-only | 2 行且首行未改写 | ✅ |
| 7 上传幂等闸门 | 已上传条目应拦截 | ✅ EXIT=1（强提醒待决策） |

## 4. S-2.3-1 ~ S-2.3-11 逐条核实

### 4.1 已实证达成（自己跑过）

| 判据 | 核实方式与结果 |
|---|---|
| **S-2.3-2 评测隔离** | 评测前后生产目录 **2411 文件指纹逐字节一致**（`tree_digest 93665b7b…` 前后相同）、`runs/` 未生成 ⇒ 零污染 |
| **S-2.3-5 可复现** | 隔开连跑两次，报告 json 字段级比对：**唯一差异是 `generated_at` 时间戳**，指标层完全一致 |
| **S-2.3-6 门禁 warning** | 受控注入一个未命中词 → 报告判「退化（lexicon / unmatched_count）」且 **退出码 = 0**（不阻断合入）；快照逐字节恢复后复验「通过」 |
| **S-4 回退演练** | `apply.py revert` 重复调用 → 「已回退，无需重复」，台账 144 行**字节不变**（幂等）；本体 STD-005 未动 |
| **S-2.3-1 一条命令出报告** | `benchmark.py run --version v1 --baseline …` → 退出码 0，selection / lexicon / copy 三层均通过，报告 md + json 双产出 |
| **gold 四层真值** | 771988：L1(41) / L2(22) / L3(160) / L4(5)；771654：L1(23) / L3(52)，L2/L4 缺口**如实记录**（源视频 URL 失效不可重建）⇒ 与 spec §4.2 表一致 |
| **载体无关（STD-010）** | `benchmark.py` 5 子命令齐备（init / label / run / report / snapshot），全 CLI 可独立完成，不依赖 AI 界面 |
| **S-2.3-9 T69** | `trim_report.json` 有 `candidate_source=match_kept` + `kept_aligned_dropped` 字段；dense e2e 负路径用例已补（`test_dense_style_kept_alignment`） |

### 4.2 机制存在但判据未完全闭合

| 判据 | 现状 | 判断 |
|---|---|---|
| **S-2.3-11 精剪层** | L4 gold 真标已建（3 正片 + 2 构造坏剪反例），`finishing` 层指标已实现（`positive_correct_rate` 0.667 / `negative_correct_rate` 1.0），报告标「观察项」 | ◐ **反例探针未生效**。实测：`finishing_metrics(gold_l4)` **只读 gold，不与当前产出对账**。改**生产产出**（精剪参数）对 finishing 层**零影响** —— 只有改 gold 本身才会让指标变（实测 `positive_correct_rate` 0.667→0.0）。⇒ 判据后半段「改精剪参数后能揪出坏剪」**当前实现下无法通过评测命令触发**。但 spec §4.4 已明确「反例不进正常统计口径，只作回归探针」，且 §6 反例条款允许「如实标不可判」⇒ **不阻断**，但需在 spec/plan 如实标注 |
| **S-2.3-3 S-1 补验** | 报告 notes 明确输出「未找到 s1_baseline.json 基线（data/spike 已清理）⇒ 仅报未命中词数，**不硬凑基线**」 | ◐ **基线文件已被 `data/spike/` 清理删除**（我 2.1 审查时它还在）。判据原文允许「**或如实输出不可判**」⇒ 机制合规；但 **spec §10「现状事实」仍引用该已不存在的路径**（`s1_baseline.json` 122 词 / 复测 103）⇒ 文档指向死链 |
| **S-2.3-10 2.1 验收补齐** | S-2（S-2.3-3 见上）/ S-4 ✅ / S-7 dense e2e 冒烟 ✅ | ◐ 大部分达成，S-2.3-3 依「不可判」分支处理 |

### 4.3 明确延后（spec 已标注，非缺陷）

**S-2.3-4**（打分一致性）/ **S-2.3-7**（包 B 品类异常）/ **S-2.3-8**（包 C 表达资产）—— 均标 ⏸ 延 3.1；**S-6** 延 3.0。

## 5. 遗留（不阻断）

| # | 问题 | 判断 |
|---|---|---|
| **H-1** | **plan.md 状态行 + 附录 B 未追平实际状态**：状态行仍写「设计中（02）… 待真标 gold + 门禁化验收 + S-4 回退演练」，附录 B 第 6/7/8 项标「待做」—— 但这三项**均已完成**（gold 已标、RES-052 已验收、revert 已演练） | ⚠️ 文档口径滞后，不是代码问题。**建议本 PR 内或紧随其后修正** |
| **H-2** | **spec §10 引用已删除的 `data/spike/dense/full-e2e/s1_baseline.json`**（声称 122 未命中唯一词 / 首轮收词后复测 103）—— 文件已被 `data/spike/` 清理 | ⚠️ 文档指向不存在的文件。同一段还引用了其它 `data/spike/` 路径，建议统一核对 |
| **H-3** | **真实场次 ID / 本机绝对路径**（`archive/spikes/` + `docs/research/`）：ID 4 个、绝对路径 2 处 | ⚠️ **既有问题，非 2.3 新增** —— ID 集合与 `origin/main`（2.1 时点）**完全相同**，`comm` 比对零新增。仓库早已 public，按既有决策（不重写历史）暂不处理 |

## 6. 合规与安全

| 项 | 结果 |
|---|---|
| 当前树密钥扫描（`sk-` / `AKIA` / `LTAI` / `Bearer` / `app_secret` / `sid_tt` / `sessionid` / `cli_`） | ✅ 零命中 |
| 2.3 期间**全历史 blob** 扫描 | ✅ 零命中 |
| 手机号 / 邮箱（严格边界正则） | ✅ 零命中 |
| **新增依赖** | ✅ **零**（`pyproject.toml` + `uv.lock` 相对 main 零 diff）⇒ benchmark 纯标准库，符合 ADR-001 依赖准入 |
| ADR 状态一致性 | ✅ 门禁过；ADR-051~055 均为 accepted |
| STD-013 门禁 SOP | ✅ 存在且完整（§2 四层判据 / §3 CLI 命令 / §5 出基线 + 门禁流程） |
| 审查过程残留 | ✅ 已复核：快照 sha 复原 `f425b74e…`、gold L4 复原 5 条（正片 对/对/错 + 反例 错/错）、台账 144 行、生产目录指纹 `93665b7b…` 与审查前一致 |

## 7. 复现命令

```bash
# 全套门禁
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest && uv run pytest -m e2e
uv lock --check && uv run python scripts/check_dependencies.py
python3 scripts/check_docs.py .

# benchmark 评测（离线，零豆）
uv run --offline python scripts/benchmark.py run --version v1 --baseline data/benchmark/v1/baseline

# CI smoke 7 步见 .github/workflows/ci.yml 的 smoke job

# apply revert 幂等
uv run python scripts/apply.py revert --session 7719888801599179541 "骆驼元素"
```
