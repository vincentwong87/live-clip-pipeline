# RES-055 — 2.4 验收验证：词库补齐 diff / 反例 e2e / 可复现 + 评测隔离

- **日期**：2026-12-29
- **分支**：`release/v2.4` @ `c6bf9db`（2.4 四包 + 收口修复 + 词库补全）
- **基线**：`data/benchmark/v1/baseline/metrics.json`（sha256 `c3c5f3bb…6b1d`，评测前后未变）
- **执行方**：05（自动化测试）—— 只跑验证 + 留档，**不改生产代码、不碰 gold**
- **对应验收项**：spec 006 §6 `S-2.4-2`（词库补齐 diff）/ `S-2.4-4`（反例 e2e）/ `S-2.4-5`（可复现 + 评测隔离）。`S-2.4-1`（RES-054）、`S-2.4-3`（人标未达延 3.1）、`S-2.4-6`（时间盒）不在本任务范围
- **原始取证**：`docs/research/evidence/055-v24-acceptance/`（本机目录；`docs/research/evidence/` 被 `.gitignore` 挡住不入库，关键数字全量摘录在本文）
- **评测命令**（统一）：`uv run --offline python scripts/benchmark.py run --version v1 --baseline data/benchmark/v1/baseline`

## 结论总表

| 验收项 | 结论 | 一句话证据 |
|---|---|---|
| S-2.4-2 词库补齐 diff | ✅ **达成** | diff 报告词库层 `unmatched_count` **212 → 163**（Δ −49，判定「改善」），两场 52→44 / 160→119；文案层「错字」issue 3 == 3、L2 gold `typo_hits` 3 == 3（不退化），另离线纠错回归核对 0 误伤 |
| S-2.4-4 反例 e2e | ✅ **达成**（D1 gold 自洽口径） | L2 反例 1021 不进正常统计（`gold_l2_groups` 22 / `items_total` 66 / 卖点不成立 8 / 不可用 2 均与基线持平），单列 `negative_*` = 1/1/1.0；L4 反例 4 条（含 1020 混款、1023 重叠）单列 `negative_*` = 4/4/1.0，正片统计仍 3 条 |
| S-2.4-5 可复现 + 隔离 | ✅ **达成** | 连跑两次 `metrics` / `style` / `sessions` / `conclusions` / `diff` **逐字段一致**（metrics sha256 两侧同为 `b92cee36…27a3`，仅 `generated_at` 不同）；评测前后生产目录 2424 个文件指纹一致（`tree_digest` `750a1762…6233`），`runs/` 前后均不存在，账本 sha 未变 |

---

## 一、S-2.4-2 词库补齐 diff（未命中 ↓、0 错字不退化）

### 1.1 先解一个口径结：改词库后直接跑 benchmark 读的是旧数

`eval` 词库层读的是**冻结快照** `snapshot/<sid>/scoring/unmatched_words.json`（ADR-055 快照自包含），并不重新拿当前 STD-005 做匹配 ⇒ 词库补齐（`4c803a4` +9 ASR 映射 / +29 术语、`f62fd1e` 正绢·法绣、`c6bf9db` 缠枝花）之后直接跑，词库层**仍读旧数 212**（实测报告 `v1_20261229-005617`：lexicon「与基线一致（无变化）」，208→212 未动）。

按 ADR-055「快照过时=有意为之、重建走 snapshot 重跑」，新增一次性脚本 `archive/spikes/spike_lexicon_refresh_24.py`：对快照冻结的 212 个候选词按 **scoring 的同一套匹配逻辑**（先 `correct_text` 纠错、再 `match_selling_points` 子串匹配当前 STD-005）做**离线重匹配**，仍不命中的保留（`count` 原样）、新命中的移出，写回两场快照的 `scoring/unmatched_words.json`（原件先备份到 `data/spike/dense/v24-acceptance-20261229/snapshot_unmatched_backup/`）。逐场条数与 03 的复算口径一致：

| 场次 | 改前（快照原件） | 改后 | 新命中 |
|---|---|---|---|
| 7716544547778398996 | 160 | 119 | 41 |
| 7719888801599179541 | 52 | 44 | 8 |
| **合计** | **212** | **163** | **49** |

> ⚠️ 透明说明：本次只刷了 eval 词库层**读的那一个文件**（`snapshot/<sid>/scoring/unmatched_words.json`，sha `73bb54ca…`→`02363e00…`、`f425b74e…`→`4326bf39…`），没动 gold / baseline / 快照其他文件（`quality_score.json` 行级 `unmatched_words` 是 scoring 当刻留痕，保留）。数据仓 `data/benchmark/` 是独立 git 仓，本次刷新**未提交**（仍在工作区，等 02 统一处理数据仓 commit）。

### 1.2 diff 报告结果（`v1_20261229-005623`）

| 层 | 指标 | 基线 | 当前 | Δ | 判定 |
|---|---|---|---|---|---|
| 词库 L3 | 未命中词数 `unmatched_count` | 212 | **163** | −49 | **改善** |
| 词库 L3 | 未命中出现次数 `unmatched_occurrences` | 213 | 163 | −50 | 观察 |
| 词库 L3 | 其余（gold_l3_total / accept / reject / reject_rate / asr_wrong） | — | 与基线相同 | 0 | 持平 |
| 文案 L2 | 错字 issue（`issue_counts["错字"]`） | 3 | 3 | 0 | 持平 |
| 文案 L2 | `typo_hits` | 3 | 3 | 0 | 持平 |
| 文案 L2 | 可用 / 需改 / 不可用 | 36 / 28 / 2 | 36 / 28 / 2 | 0 | 持平 |

- 总评 **通过**（三层均通过）；diff 47 行里没有任何「退化」行。
- 逐项自动断言 `docs/research/evidence/055-v24-acceptance/assert_acceptance.py`：**12/12 PASS**（含下文反例项）。

### 1.3 「0 错字不退化」的离线回归核对（补强）

benchmark 文案层只读 gold 标注、不读 copy 正文（2.4 plan §2.4 已记的结构性缺口），所以单看 `typo_hits 3==3` 测不到「新映射会不会误伤正常文本」。加做一次离线核对 `archive/spikes/spike_lexicon_typo_guard_24.py`（改前词表 = `git show 4c803a4^:…/005-fabric-glossary.md`，改后 = 工作区 STD-005）：

- 词表变化：术语 222→253（+31，无删除），错词映射 49→61（**新增 12 个，无删除、无改写**）——新增：`505米→姆米`、`三枝花→缠枝花`、`中段→重缎`、`四巾角落→四经绞罗`、`正券→正绢`、`法秀→法绣`、`法袖→法绣`、`皮质料→皮子料`、`立材→立裁`、`罗店→螺钿`、`脚罗→绞罗`、`高织棉→高支棉`。
- 语料：v1 快照 copy.json（22 组）＋生产最新 copy.json（22 组），各 223 个对外文本字段（title / description / hashtags / specific_tag / basis.claim）逐字段跑 `correct_text`：
  - 旧纠错退回 **0** 处；新映射相对旧表的改动 **9** 处（两份语料同数），全部为已知错词→正词（g1 正券→正绢 ×3 字段、g2 法袖→法绣 ×3 字段、g14 三枝花→缠枝花 ×2 字段、g16 claim 高织棉→高支棉），**误伤 0**；
  - 纠错后残留新增错词 **0**；脚本判定 **OK**。

---

## 二、S-2.4-4 反例 e2e（L2/L4 反例不进正常统计、gold 自洽）

数据源：gold（只读）＋ 报告 `v1_20261229-005623` 的 `copy` / `finishing` 指标。

### 2.1 L2 反例（编造卖点）

| 检查 | 实际 | 结论 |
|---|---|---|
| gold L2 总行数 / 反例行 | 23 / 1（`group_id=1021`，`selling_usable=不可用`、issues=`["卖点不成立"]`） | ✅ |
| `gold_l2_groups` | 22（= 正片组数 22，1021 未计入） | ✅ 不进正常统计 |
| `items_total` | 66（= 22×3；若含 1021 会是 69） | ✅ |
| `issue_counts["卖点不成立"]` / `items_unusable` | 8 / 2（若含 1021 会是 9 / 3） | ✅ |
| copy 层 `negative_count` / `negative_correct` / `negative_correct_rate` | 1 / 1 / **1.0** | ✅ 进 `negative_*` 且 gold 自洽 |

### 2.2 L4 反例（混款 / 重叠拼接）

| 检查 | 实际 | 结论 |
|---|---|---|
| gold L4 反例（`group_id>=1000`） | 4 条：1007、1008、**1020（混款：`no_wrong_style=false`）**、**1023（重叠：`no_overlap=false`）** | ✅ 补到位 |
| 正片统计 | `positive_count` 3、`positive_correct` 2、`positive_correct_rate` 0.6667（反例未混入） | ✅ 不进正常统计 |
| finishing 层 `negative_count` / `negative_correct` / `negative_correct_rate` | 4 / 4 / **1.0** | ✅ 进 `negative_*` 且 gold 自洽 |

> ⚠️ 口径边界（与 2.4 plan §2.2 一致）：`negative_correct_rate = 1.0` 是 **D1「gold 自洽」** 口径（反例在 gold 里标「错」→ 恒 1.0），**不是 D2 真探针**（改坏 trim 参数后评测能否揪出坏剪），D2 延 3.0/3.1，本任务未碰评测骨架。

---

## 三、S-2.4-5 可复现 + 评测隔离

### 3.1 可复现（连跑两次逐字段一致）

| 项 | run1（`v1_20261229-005700`） | run2（`v1_20261229-005701`） |
|---|---|---|
| 结论 | 通过（selection / lexicon / copy 三层均通过；lexicon 改善 `unmatched_count`） | 同左 |
| `metrics` | 一致 | 一致（sha256 `b92cee36f24123b117fb19bd4a3f15ae276b039a93da7219a692f60fac4c27a3`） |
| `style` | `None`（manifest 未记 style） | 同左 |
| `sessions` / `conclusions` / `diff` | 一致 | 一致 |
| 顶层差异 | 仅 `generated_at`（`00:57:00` vs `00:57:01`） | — |

两次 `metrics` 也与验收轮报告 `005623` 完全相同；`code_version=c6bf9db`、`config_sha256=2bcf9135faf0`；`baseline/metrics.json` sha 评测前后均为 `c3c5f3bb…6b1d`（未落基线、只读对比）。

> 观察（非阻断，不在本任务改代码）：报告文件名精确到**秒**（`v1_YYYYMMDD-HHMMSS`），同一秒内连跑两次会互相覆盖（本轮首对连跑就撞在 `005651` 上，随后错开秒重跑并分别留档取证）。改 `report.py` 属 03 范围，如需可另开小项。

### 3.2 评测隔离（生产目录零变更）

做法同 RES-052：复用 `hash_production.py`，评测**前**（刷新快照前）与跑完 5 次评测**后**各取一次生产目录指纹（排除 `data/benchmark/` 报告/gold 目录——评测写报告属预期产出）。

| 项 | 前 | 后 |
|---|---|---|
| 文件总数（非媒体 / 媒体） | 2424（1140 / 1284） | 2424（1140 / 1284） |
| `tree_digest` | `750a17626dc4b14e2ced7fc9839a1ab4435e3d16c4c3588f35d2413b9c2a6233` | **同左（逐文件一致，新增 0 / 删除 0 / 变更 0）** |
| `runs/` | `exists: false` | `exists: false` |
| 账本 `data/assets/ledger.jsonl` sha | `2772a2c6…0bba1` | 同左 |
| 账本/apply 相关文件命中 | 仅 `data/assets/ledger.jsonl` | 同左 |

> gold 未被触碰：`data/benchmark/v1/gold/` 下各文件 mtime 均早于本会话开工时刻（L2/L4 为 03 22:44 留痕、`L2_c.json` 为 00:04 留痕，均非本次产生），本次只写了快照 `unmatched_words.json` 与 `reports/` 报告。全程未调 LLM（`llm_eval.status=disabled`）、未调开拍、未发布。

---

## 四、证据清单（本机 `docs/research/evidence/055-v24-acceptance/`，gitignore 不入库）

| 文件 | 内容 |
|---|---|
| `hash_production.py` | 生产目录指纹脚本（复用 052 版） |
| `isolation_before.json` / `isolation_after.json` / `isolation_compare.txt` | 隔离验证前后清单与比较结论 |
| `pre_refresh_run.txt` | 刷新快照前 benchmark 运行输出（仍 212 持平，证明口径结） |
| `lexicon_refresh_dryrun.txt` / `lexicon_refresh_apply.txt` | 离线重匹配干跑 / 写回输出（212→163，988 52→44 / 654 160→119） |
| `lexicon_diff_run.txt` / `v1_20261229-005623.{md,json}` | S-2.4-2 词库 diff 报告 |
| `snapshot_refresh_log.{txt,json}` | 快照刷新前后 sha、gold 文件 sha/mtime 清单 |
| `typo_guard_stdout.txt`（＋ `data/spike/dense/v24-acceptance-20261229/typo_guard.json`） | 纠错不退化离线核对结果 |
| `assert_acceptance.py` / `assert_acceptance.txt` | 12 项验收断言脚本与输出（12/12 PASS） |
| `repro_run1.txt` / `repro_run2.txt` / `repro_run{1,2}_report.json` / `repro_compare.txt` | 可复现两次运行输出、报告与比较 |

脚本（已入库）：`archive/spikes/spike_lexicon_refresh_24.py`、`archive/spikes/spike_lexicon_typo_guard_24.py`。

## 五、边界与提醒

- 本任务未改 `src/` / `scripts/`；新增脚本按 STD-011 放 `archive/spikes/`；`data/benchmark/` 数据仓的未提交改动（含本次快照刷新）仍留在工作区，由 02 统一提交。
- 2.4 的 `S-2.4-3`（文案可用率 ≥0.80）按 plan §6 人标 0.4091 未达、如实延 3.1，不在本次验收「达成」范围。
- 本次验证结论的适用范围：**v1 gold（2 场、香云纱女装、64 组 / 212 词）**；3.0 快手素材进来须复验。
