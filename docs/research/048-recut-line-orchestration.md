# RES-048 — 2.0 recut 选片线进编排层（ADR-044 落地）

**日期**：2026-12-15
**执行**：03（编码实现）
**关联**：[ADR-044](../adr/044-main-pipeline-recut-line.md)（方案定案）、[ADR-038](../adr/038-llm-visual-one-shot.md)（match 三合一）、[ADR-036](../adr/036-scoring-ranking-instead-of-gate.md)（八维打分）、[ADR-028](../adr/028-collection-assembly-semantics.md)（Top3×15s 拼接）、[ADR-041](../adr/041-cover-dual-image-vision-attrs.md)（封面视觉链路）、[ADR-043](../adr/043-visual-description-authority.md)（画面描述权威来源）、[RES-046](046-e2e-rerun-memguard.md)（端到端真跑前半段）、[RES-023](023-trim15-ab-comparison.md)（trim15 A/B）

---

## §1. 任务一：三个查证结论

### 1.1 切组是否同源 —— ✅ 同源，组号必然一致

`run_recut_candidates.py` 与 `src/liveclip/steps/subcopy.py` **都调用同样的三个生产函数**：

```
parse_dense_units → group_dense_units_into_adjacent_groups → split_orphan_groups
```

**参数也一致**（实测对照）：

| 参数 | recut_candidates CLI 默认 | subcopy config 默认 | config.toml 实值 |
|---|---|---|---|
| `gap_seconds` | 50.0 | 50.0 | 50.0 |
| `max_group_duration` | 60.0 | 60.0 | 60.0 |
| `min_selling_points` | 3 | 3 | 3 |

**输入文件也相同**：`analysis_llm.json` + `plan.json` + `transcript.json`（三份都在 `data/sessions/<session>/segments/`）。

⇒ **组号必然一致**，match 的 `group_id` 对齐无风险。

⚠️ **但发现一个隐性依赖**：切组参数散在**三处**（recut CLI 默认 / subcopy config 默认 / config.toml），
**任一处改动都会导致组号错位**（张冠李戴）。已在 `Trim15ConcatConfig` 与
`[steps.trim15concat]` 里显式写「必须与 subcopy 一致」，并在 config.toml 里注明
「改一处必须改三处」。

### 1.2 subcopy 输入矛盾 —— ✅ 以代码为准，`copy.py` 头部表格是错的

| 位置 | 说的 | 实际 |
|---|---|---|
| `subcopy.py` 头部注释 | 读 `analysis_llm.json` | ✅ **对**（代码实际读 `analysis_llm.json` + `transcript.json` + `plan.json`） |
| `copy.py` 头部表格 | 「2.0 读 `subclips.json`（**不再读 `analysis_llm.json`**）」 | ❌ **错** —— 2.0 仍读 `analysis_llm.json` |

⇒ **已修 `copy.py` 头部表格**。该表格另有**两处过时**一并修正：
「gap ≤ 30s 聚类」→「gap ≤ 50s」（实际 50）、素材来源「开拍 chat 的段级 summary」→
「A-2a 逐句转写 `text_corrected`」。

### 1.3 scoring 分数是否已 review —— ❌ **未 review ⇒ 红线触发，停止正式化**

**证据链（三份独立来源，全部指向「未 review」）**：

1. RES-030 / 031 / 032 / 033 **每一篇**的「留给后续」表都列着同一条：
   「打分函数正式化（`scoring.py`）→ **待分数 review 通过后另行指令**」
2. RES-033 §5 红线自查第 3 条：
   「**打分仍探针、不进生产代码** ✅ 评分函数仍在 `scripts/probe_scoring.py`，未进 `src/liveclip/`」
3. 台账里**没有**「已拍：分数 review 通过、可以正式化」的条目
   （T37 / T40 / T41 拍的是**方向**与**阈值校准**，**不是**正式化授权）

**且 ADR-036 自己写着**：「阈值均为**初值**，第一轮数据回来按『分数 vs 人工观感』
一致性校准」—— **这个「与人工观感对照」没有完成记录**。

**⇒ 红线判定成立**：`scoring.py` **不正式化**，`probe_scoring.py` **不进 `src/liveclip/`**。

**但这不阻塞主链路**（match 硬依赖 `quality_score.json`）⇒ **采取的解法**：

> **`probe_scoring.py` session 化后，作为编排层的一个步骤直接调用
> （脚本仍留在 `scripts/`，不进 `src/liveclip/`）** —— 既守住红线
> （「不进生产代码」），又让 match 拿到 `quality_score.json`。

代价：`quality_score.json` 由探针产出，不是正式 step。**这个取舍已记进台账 T60，等 02 确认**
（若 02 要求「必须正式化才进主链路」，则先 review 分数再落地 `scoring.py`）。

**打分函数本身的初值（阈值/权重/词库）一个字没改**（红线）。

---

## §2. 任务二：两个脚本 session 化（scoring 不正式化）

### 2.1 `run_recut_candidates.py`

| 项 | 改前 | 改后 |
|---|---|---|
| 输入 | 硬编码 `docs/research/evidence/028-s25-full-recut` | `--session` ⇒ `<root>/sessions/<session>/segments/` |
| 源视频 | 硬编码 `data/archive/.../xxx.mp4` | `<root>/sessions/<session>/raw/<session>.mp4` |
| 输出 | 硬编码 `data/recut/s25` | `<root>/recut/<session>/` |
| 参数 | — | 新增 `--root` / `--session` |

**保留探针期兜底**：不给 `--session` 时仍走硬编码默认路径（探针复现用），并打警告。

### 2.2 `probe_scoring.py`

同样 session 化（`--root` / `--session`），路径推导：
`--checklist` ⇒ `<root>/recut/<session>/quality_checklist.json`、
`--evidence` ⇒ `<root>/sessions/<session>/segments`、
`--out` ⇒ `<root>/recut/<session>/scoring`。

**另修一个路径错位**：probe 读 `out_dir/group<NN>_meta.json`
（= `recut/<session>/scoring/group01_meta.json`），但 recut_candidates 的 meta 落在
**recut 根**（`recut/<session>/group01_meta.json`）⇒ 改为「先找 out_dir，找不到再找 recut 根」。
（不是硬依赖 —— checklist 里已带 `input_duration` / `saved_seconds`。）

---

## §3. 任务三：run_batch 后半段改造

### 3.1 新增 `--line` 参数（**两条线并存**）

| `--line` | 后半段步骤序 |
|---|---|
| **`recut`**（默认） | recut_candidates → subcopy → scoring → match → trim15+concat → package --recut-session → cover --category --vision → upload_prepare【关口2】 |
| `preselect` | chat_analysis → merge → resegment → preselect【关口1】→ copy → package → cleanup → cover → upload_prepare【关口2】 |

**前半段（download → segment → cut → prescreen → asr → analyze → entrypoint → subclip）两条线共用**。

ADR-044 决策 6「preselect 线保留不删」⇒ **代码里完整保留**，
`--line preselect` 可随时切回（实测 dry-run 17 步 + 2 关口，与改造前一致）。

### 3.2 match 两档编排（ADR-044 决策 4）

```
llm 档   → match 一次跑完，无额外关口
manual 档 → match 段1 出待标注清单 → 【人工关口：款号标注】停下
             → 人标款号 → --resume-from match --apply-labels '<JSON>' → 段2 续跑
```

**「是否停在 match 关口」由「档位 + 有没有给 `--apply-labels`」共同决定** ——
给了 `--apply-labels` 说明人已标完 ⇒ 直接跑段2，不该再停一次。

新增关口名 `GATE_MATCH_LABEL = "款号标注"`，提示内容指向
`<root>/recut/<session>/match/manual_pending.json`，并给出续跑命令。

### 3.3 新增参数

| 参数 | 作用 |
|---|---|
| `--line {recut,preselect}` | 后半段走哪条线（默认 recut） |
| `--category {上装,连体,下装}` | 透传给 cover（ADR-044 决策 5：品类来源 = 人传） |
| `--apply-labels JSON` | match 段2 补标（manual 档续跑用） |
| `--max-items N` | **成本闸门**（见 §3.5） |

### 3.4 🔴 实现中发现的 ADR-044 步骤序缺口：package / cover 没接精剪成片

**ADR-044 决策 1 的步骤序把 `trim15 + concat` 排在 `package` 之前**，
但查代码发现：

| 消费方 | 原先读什么 | 问题 |
|---|---|---|
| `run_package.py` | `<recut>/group<NN>_素材.mp4`（**粗剪**素材） | ❌ **没读精剪成片** ⇒ trim15 的产出白做了 |
| `run_cover.py` | `<recut>/group<NN>_素材.mp4`（**粗剪**素材） | ❌ 封面从粗剪素材抽帧，不是最终成片 |

⇒ **已修**：两者都改为**优先读 `trimmed/group<NN>_精剪.mp4`（精剪成片），
缺失才回落粗剪素材**（回落不编造，打印说明）。

**这是 ADR 写时没查到的实现缺口** —— 若不修，trim15 这一步等于没接进链路。

### 3.5 `--max-items` 成本闸门（实现时新增，非 ADR 授权）

**问题**：`package --submit` 是 **8 豆/条**，本场 **43 组** ⇒ 全提交 = **344 豆**；
cover 每次调用也扣豆。

**解法**：`run_package.py` / `run_cover.py` 新增 `--max-items N`（默认 0 = 不限，
生产默认不变），`run_batch --max-items N` 统一透传给两者。

**只截断出片条数，不改任何打分/选片逻辑**（红线）。

### 3.6 新增 step：`trim15concat`

新增 `src/liveclip/steps/trim15concat.py`（注册进 `STEPS`）——
「组内 Top3 卖点 × 15s 精剪 + concat」的编排入口。

**关键设计**：
- 切组用**与 subcopy / recut_candidates 同源同参**的生产函数 ⇒ 组号一致
- 命中判据**分两级**（严格子串 / 宽松按中文助词切分）—— 卖点词是转述不是摘抄
  （RES-023 实测：`四锦角踝的面料` vs 原话「四锦角踝的**一个**面料」），
  严格不命中会退化成「随便取」⇒ 精剪等于没做
- **自带去重叠**（`split_trim_ranges`）—— RES-023 实测组 2 的 Top3 三卖点全命中
  同一子片段，窗口两两重叠，直接 concat 会让同一段播两遍

新增 `Trim15ConcatConfig` + `config.toml` 的 `[steps.trim15concat]` 段。

---

## §4. dry-run 步骤序（实测）

### 4.1 recut 线（默认）—— 16 步 + 1 个关口（llm 档）

```
download → segment → cut → prescreen → asr → analyze → entrypoint → subclip
→ recut_candidates → subcopy → scoring → match → trim15concat
→ package --recut-session → cover --category --vision → upload_prepare
⏸【人工关口：上传点发布】
```

### 4.2 recut 线（manual 档）—— 16 步 + **2 个**关口

```
… → match
⏸【人工关口：款号标注】   ← manual 档新增
→ trim15concat → package → cover → upload_prepare
⏸【人工关口：上传点发布】
```

### 4.3 manual 档 + `--apply-labels` —— 16 步 + 1 个关口

match 步命令带 `--apply-labels '{"group01":"101-25B31"}'`，**不再停款号标注关口**。

### 4.4 preselect 线（1.0 兜底）—— 17 步 + 2 个关口

与改造前**完全一致**（ADR-044 决策 6「保留不删」）。

---

## §5. 端到端真跑（llm 档）

见 §6。

---

## §6. 遗留

1. **scoring 正式化** —— 未 review，**红线未解**。当前解法是「探针脚本 session 化后由编排层直接调用」，
   **等 02 拍板**：要么补 review 后落地 `src/liveclip/steps/scoring.py`，
   要么正式接受「探针脚本长期在编排层里」这个形态。
2. **切组参数散三处** —— recut CLI 默认 / subcopy config 默认 / config.toml。
   建议（交 02）：收敛成单一来源（config.toml），代码只读 config。
3. **manual 档的款号标注** —— 关口提示已给命令，但「对话层问用户 → 组装 JSON → 回填」
   这段是 03 的活，本轮没做（llm 档验证不需要）。
4. **单测交 04**（03 不写测试）—— 清单见 §7。

---

## §7. 单测清单（交 04）

| # | 对象 | 断言 |
|---|---|---|
| 1 | `run_recut_candidates.py` | `--session` 推导的 4 条路径正确 |
| 2 | `run_recut_candidates.py` | 不给 `--session` 时走探针兜底 + 打警告 |
| 3 | `probe_scoring.py` | `--session` 推导的 3 条路径正确 |
| 4 | `probe_scoring.py` | meta 查找：out_dir 优先、recut 根兜底 |
| 5 | `run_batch.py` | `--line recut` 的步骤名序列 = ADR-044 决策 1 的顺序 |
| 6 | `run_batch.py` | `--line preselect` 的步骤名序列 = 改造前序列 |
| 7 | `run_batch.py` | 两条线的**前半段完全相同** |
| 8 | `run_batch.py` | llm 档 ⇒ match 后无关口 |
| 9 | `run_batch.py` | manual 档 + 无 apply-labels ⇒ match 后停「款号标注」 |
| 10 | `run_batch.py` | manual 档 + 有 apply-labels ⇒ 不停款号关口，命令带 `--apply-labels` |
| 11 | `run_batch.py` | `--apply-labels` 只透传给 match（不传给别的步） |
| 12 | `run_batch.py` | `--category` 只透传给 cover |
| 13 | `run_batch.py` | `--max-items` 同时透传给 package 与 cover |
| 14 | `run_batch.py` | 不给 `--category` 时 cover 命令里没有 `--category`（由 run_cover 硬失败） |
| 15 | `run_batch.py` | `--resume-from` 的可选名包含 5 个新步名 |
| 16 | `run_package.py` | `--max-items` 截断 items（且先打成本提示） |
| 17 | `run_package.py` | `--max-items 0` ⇒ 不截断 |
| 18 | `run_cover.py` | `--max-items` 截断 targets |
| 19 | `run_package.py` | 精剪成片存在 ⇒ 用 `trimmed/group<NN>_精剪.mp4` |
| 20 | `run_package.py` | 精剪成片缺失 ⇒ 回落 `group<NN>_素材.mp4` |
| 21 | `run_cover.py` | 同 19/20（切片路径优先级） |
| 22 | `trim15concat.py` | 切组参数与 subcopy 一致（组号对齐） |
| 23 | `trim15concat.py` | 命中判据两级（严格 + 宽松） |
| 24 | `trim15concat.py` | `split_trim_ranges` 去重叠（无重叠窗口） |
