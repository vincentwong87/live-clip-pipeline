# Prompt：把 2.0 recut 选片线串进 run_batch 编排层（交 03，执行类，用 Flash 模型）

## 背景（已定案，无需重查）

端到端验证（RES-046）只跑通了前半段（download → preselect）。核 `run_batch.py` 发现后半段（copy → package → cover → upload_prepare）仍是 **1.0 的 preselect 线**，2.0 的 **recut 选片线**整条没进编排层。方案已由 02 定死（见 `docs/adr/044-main-pipeline-recut-line.md`），本 prompt 是**施工图**，你按图执行，不重新决策。

## 任务一：先查证三个事实（不阻塞，但影响实现细节）

动手写代码前，先逐项查证并**把结论写进你的回复**：

1. **切组是否同源**：`run_recut_candidates.py` 和 `src/liveclip/steps/subcopy.py` 是否都调用 `parse_dense_units` + `group_dense_units_into_adjacent_groups` 这两个生产函数？组号 `style_index` 是否必然一致？若各自独立切组，报回来（这会影响 match 的组号对齐）。
2. **subcopy 输入矛盾**：`subcopy.py` 头部注释写「读 analysis_llm.json」，`copy.py` 头部表格写「2.0 读 subclips.json（不再读 analysis_llm.json）」。**以代码实际读取为准**，修正错误注释。
3. **scoring 分数是否已 review**：`probe_scoring.py` 自注「刻意不落 src/，等 review 分数合理再正式化」。查 ADR-036 / RES-036 确认八维打分的分数口径是否已 review 通过。**若未 review，停止并报回来**，不擅自正式化。

## 任务二：session 化 + 正式化两个探针脚本

把下面两个「验证态脚本」改成「session 化 + 正式步骤」，路径统一落到 `data/sessions/<session>/` 与 `data/recut/<session>/`：

| 脚本 | 现状 | 目标 |
|---|---|---|
| `scripts/run_recut_candidates.py` | 硬编码 `evidence/028` + `recut/s25` | 输入改读 `data/sessions/<session>/segments/`（analysis_llm.json + plan.json + transcript.json），输出改落 `data/recut/<session>/`；`--session` 参数化 |
| `scripts/probe_scoring.py` | 探针，硬编码 `data/recut/s25` | 正式化成 `src/liveclip/steps/scoring.py`（注册进 `steps/__init__.py` 的 STEPS），输入 `data/recut/<session>/`，输出 `scoring/quality_score.json` |

**红线**：
- scoring 正式化前，若任务一第 3 点查出「分数未 review」，**停止**，报回来。
- 打分函数本身的**初值（阈值/权重/词库）不改**（probe_scoring 注释原话：初值不自己改）。只做「探针 → 正式步骤」的搬迁 + session 化，不调参。

## 任务三：run_batch 后半段改造 = recut 线

`scripts/run_batch.py` 后半段从 preselect 线换成 recut 线。**目标步骤序**（ADR-044 决策 1，顺序不可改）：

```
analyze
→ subclip（已有，保留）
→ recut_candidates（新增，任务二的产物）
→ subcopy（新增，run_step.py subcopy）
→ scoring（新增，任务二的产物）
→ match（新增，run_step.py match）
→ trim15 + concat（精剪成片，src/liveclip/trim15.py + concat.py，需串成一个可调用入口）
→ package --recut-session（改 argv：补 --recut-session <session>）
→ cover --config --category --vision（改 argv：补这三个参数）
→ upload_prepare【关口2】
```

**要点**：
1. **match 两档编排**（ADR-044 决策 4）：
   - llm 档：match 一次跑完，无额外关口。
   - manual 档：match 段1 出清单后**停在关口1**（复用/新增关口机制），人标款号后 `--resume-from match` + `--apply-labels <JSON>` 续跑段2。
   - 用 run_batch 现有 `gate_after` + `--resume-from` 机制实现，**不新造编排范式**。
2. **category 参数**（决策 5）：run_batch 新增 `--category` 入参（choices：上装/连体/下装），透传给 cover。**不给则 cover 硬失败**（维持 run_cover.py 现有行为）。
3. **match 的 --apply-labels**：run_batch 新增 `--apply-labels` 入参（JSON 字符串），manual 档续跑时透传给 match。
4. **preselect 线保留**（决策 6）：`STEP_CHAT_ANALYSIS / STEP_MERGE / STEP_RESEGMENT / STEP_PRESELECT / STEP_COPY` 这些**不删**，只是 2.0 主链路不再经过它们。删它们单独评估，本轮不碰。

## 任务四：dry-run 先行 + 端到端验证（重点 llm 档）

1. 先 `run_batch --dry-run`，把完整步骤序列打印出来，贴给你（用户）过目确认顺序。
2. 确认后，`match.mode = llm` 真跑端到端，**重点验证**：
   - match 视觉识别款号非空、`video_description` 非空（ADR-043 接线生效）
   - trim15+concat 精剪成片正常
   - package --recut-session 正确回绑款号
   - cover --category 正常出封面
   - 停在 upload_prepare【关口2】，不真发布
3. 长任务一律 **background 跑**（沙箱前台 timeout 上限 10 分钟，别指望超时——这是 RES-046 的教训）。

## 全局红线（违反即返工）

1. **不绕过编排层**：端到端必须走 `run_batch.py`，不许手动逐个调脚本兜底。卡住就把报错原文贴回来。
2. **报错查根因，不重跑糊弄**：任何失败先定位（哪个脚本、退出码、确切信号），不「重跑即好」。
3. **dry-run 先行**：改完先 dry-run 过目，再真跑。
4. **账本不删不改**：`data/ledger/` 是已发事实账，任何测试不碰。
5. **不碰测试**：单测交 04。你只写实现，不写 `tests/`。
6. **恢复默认档**：端到端验证跑完后，`config.toml` 的 `match.mode` 恢复 `manual`（生产默认档）。

## 交付物清单（回来时报告）

- [ ] 任务一三个查证结论
- [ ] 任务二：session 化后的两个脚本（+ scoring 是否正式化）
- [ ] 任务三：run_batch 后半段改造 diff 摘要
- [ ] 任务四：dry-run 步骤序列（贴全文）+ llm 档端到端结果（款号/video_description/成片/封面/停在关口2）
- [ ] 遗留问题（若有）
