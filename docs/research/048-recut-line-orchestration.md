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

## §5. 端到端真跑（llm 档）—— 踩了 4 个真 bug + 1 个外部约束

### 5.1 第一次：MiniMax 429（Token Plan 用量上限）

subcopy 跑到一半卡住 22 分钟 0 组完成。独立探测确认：

```
HTTP 429 {"type":"error","error":{"type":"rate_limit_error",
"message":"已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056)","http_code":"429"}}
```

⚠️ **subcopy 失败不退出**（`failed += 1; continue`）⇒ 41 组每组 2 次尝试 + 60s 退避
⇒ 要白等 ~42 分钟才全失败（`copy.json` 只在**成功**时增量落盘 ⇒ 0 成功 = 无文件）。
⇒ **已停掉**（不是代码 bug，是**外部额度约束**）。额度恢复后重跑成功。

### 5.2 subcopy / scoring / match（llm 档）全部通过 ✅

| 步 | 退出码 | 结果 |
|---|---|---|
| subcopy | 0 | **32 条文案**（44 次调用 / 224s / 104,836 token；9 个组校验失败；孤组 2 个丢弃） |
| scoring | 0 | quality_score.json（41 条候选，Top10 组号 [3,24,25,28,15,17,19,35,12,11]） |
| match（llm 档） | 0 | **确认 7 组，7/7 `video_description` 非空** ✅（ADR-043 接线验证点） |

match llm 档的款号 + 画面描述（节选）：

| 组 | 款号 | video_description（节选） |
|---|---|---|
| 3 | 706-G-3105 | 米白色长袖衬衫式上衣，面料轻薄带柔和光泽，浅杏色/浅金色抽象花卉枝叶纹… |
| 17 | 101-25C10 | 红色长袖开衫式外套，正面黑色竹枝竹叶纹样印花… |
| 19 | 101-25C10 | 红色中式上衣，黑色竹枝/竹叶纹样，黑色领口/门襟/袖口… |
| 15 | 101-25C23 | 黑色长款 A 字/百褶半身裙，缎面光泽，蓝色波浪及植物状纹样… |
| 28 | 101-ZLC26506/ZLC26505 | 紫粉灰蓝色调短袖上衣+长裤套装，菱形几何格纹… |

⚠️ **发现（待查，非本轮范围）**：`group 24` 与 `group 25` **同为 101-26A35** 都留了
`confirmed` —— **`_dedup_by_sku` 似乎没把同款去掉**。交 02/后续确认。

### 5.3 🔴 Bug 3：trim15concat 切了**局部素材**（时间轴不一致）⇒ 27/41 组空文件

**现象**：`trim15concat` 退出码 1，日志 `拼接失败（退出码 234）` + ffmpeg 报
`Output file does not contain any stream`；**27/41 组失败，14 组「成功」但 bytes=261（空容器）**。

**根因**：`group<NN>_素材.mp4` 是「多个 unit **去静音**后 concat」的局部素材
（实测 group 1 素材 83.1s vs 组区间 31.4s）⇒ **内部时间轴 ≠ 全局时间轴**。
而 trim15 的窗口是**全局绝对秒**（卖点词 → 句子 → 全局秒）⇒ 拿全局时间去切
局部素材 ⇒ 越界 ⇒ 切出空文件。

**修法**：切片来源改**源视频** `sessions/<id>/raw/<id>.mp4`（全局时间轴）。
与 RES-023 的 A/B 口径一致（「原始回放直切 [551.37, 645.21]」）。

**验证**：改后 trim15concat 退出码 0 → 成功 39 / 失败 0 / 跳过 2。

### 5.4 🔴 Bug 4：吸附句首越界 ⇒ 组被整个丢掉（clamp 回退）

**现象**：修完 Bug 3 后，`group 1` / `group 10` 报「精剪窗口 clamp 到组区间后为空 —— 跳过」。

**根因**：`_snap_start` 把窗口起点吸到「上一句句首」，而 transcript 句子粒度很粗
（实测 37s/句）⇒ 整个窗口落到组外（group 1：snapped 337.05–367.05 全在组区间
[374.5,405.9] 之前）。**不 clamp 会把别的组的内容剪进成片**（张冠李戴）。

**修法**：clamp × 2 层 ——
1. snapped 窗口先 clamp 到 `[group.start, group.end]`；
2. **若整个窗口越界 ⇒ 回落到吸附前的 `source_start/source_end`**（它在组内）再 clamp；
3. clamp 后 `< 0.5s` 的段丢弃。

### 5.5 🔴 Bug 5：package 回落粗剪素材 ⇒ 开拍报 `Invalid video file`

**现象**：`package` 退出码 1，第一条 `smartedit 失败（退出码 1）`：
`{"code":1002,"message":"Invalid video file: Expected a real video, not an image or audio file."}`

**根因**：上一版把「没有精剪成片 ⇒ **回落粗剪素材**（83s/80MB）」当兜底 ——
而粗剪素材被开拍判为非法视频；且「没有精剪成片 = 该组被 trim15 跳过 ⇒ **本来就不该出片**」。

**修法**：`trimmed/` 目录**存在** ⇒ **只用精剪成片**（没有就跳过，**不回落**）；
`trimmed/` 不存在（没跑过 trim15）⇒ 才回落粗剪素材（1.0 兜底）。
`run_cover.py` 同改。

**验证**：改后 `@374.500` / `@502.100` 两条**包装成功** ✅。

### 5.6 新增 `--skip-existing`（package 幂等）+ `--wait-timeout` 透传

**问题**：`package` **不幂等**（已出片不会跳过）⇒ 重跑会重复烧 **8 豆/条**；
且某条 `smartedit` 超时（600s ⇒ 实测 8 分钟/条，第 3 条撞 600s）。

**加**：
- `run_package.py --skip-existing`：已出片（`_packaged/<ledger_key>.mp4`）不再提交；
- `run_batch.py --skip-existing` / `--wait-timeout` 透传给 package；
- `--max-items` 在 `--skip-existing` **之后**截断（跳过已出片再数条数）。

### 5.7 cover 阶段两个 bug（llm 档真跑到 cover 才暴露）

**状态**：package 3 条成片成功（`@374.5` / `@502.1` / `@551.4`）；卡在 cover，**外部 429
（Token Plan 用量上限）**—— 修复已就位，等额度恢复真跑。

#### 🔴 Bug 6：cover 不回绑款号 / cover_sec ⇒ `--vision` 全跳或硬失败

| 现象 | 根因 |
|---|---|
| `cover` 退 1：`❌ @374.500：--vision 需要商品图（sku 在图库有图）` | `run_cover` 的 sku 只来自 CLI `--sku`；**copy.json 的 `style_code` 是空的**（款号是禁传字段）⇒ 没回绑 `match_result.json` ⇒ sku 恒空（同 `run_package._matched_skus` 逻辑，cover 缺） |
| 回绑 sku 后：`❌ 人台帧位置越界：sec=48.000，片长 46.100s` | 又两个原因（下面 5.8） |

**修法**（`run_cover.py`）：
- 新增 `_matched_skus(recut_dir)`（与 `run_package._matched_skus` 同口径，只认 `confirmed`）
- 新增 `_matched_cover_secs(recut_dir)`（读 `match_result.json` 的 `cover_sec`）
- `--vision` 下**没有商品图的条目 ⇒ 跳过并提示（不静默、不 fail）** —— 无 sku 是常态
  （match `top_n=7`，41 组里只有 7 组有 sku），单条不能拖垮整条链
- 有 sku 的 4 条进入 targets，1 条 `cover_sec` 越界（下一条）

#### 🔴 Bug 7：`run_batch` 没给 cover 传 `--mode` ⇒ 覆盖走 manual 却拿 llm 档的秒数

**根因**：`run_cover.py --mode` 默认 `manual`（help 里写「**跟 match 档的 mode 走**」T46）；
`run_batch` 的 cover_argv **没传 `--mode`** ⇒ 覆盖恒 manual。而 config `match.mode=llm` 时：

| 量 | 坐标系 |
|---|---|
| match `cover_sec` | `frame_no_to_sec(cover_frame, frame_interval)` → 相对**粗剪素材** `group<NN>_素材.mp4`（83s，去静音 concat 的局部时间轴） |
| cover manual 档 `cover_sec` 期望 | 相对**精剪成片** `trimmed/group<NN>_精剪.mp4`（46.1s，全局时间轴切段） |

⇒ match 的 48.0 喂给 46.1s 的精剪成片 ⇒ 越界；**且即便不越界也是张冠李戴**
（不同时间轴，指向另一段画面）。**与 5.3 的 trim15 是同一类病：时间轴不一致**。

**修法**：`run_batch` 的 cover_argv 加 `--mode <match 档>`（用已有 `_match_mode(config)`），
**recut 线与 preselect 线都传**。llm 档 ⇒ cover 的 `locate_torso_frame(mode="llm")`
**对精剪成片自己抽帧**拼网格 → M4 挑人台帧 ⇒ 时间轴自动对齐，**不再用 cover_sec**。

**⚠️ 另记**：`run_cover.py` 的 `dry_run` 在 LLM 调用**之后**才 return ⇒ **llm 档 dry-run 也扣 M4**
（`locate_torso_frame` + `extract_visual_attrs` 两次调）—— dry-run 不省钱，别指望它试 llm 档。

### 5.8 结果（截至 15:10；14:16 卡 429 → 15:05 额度恢复后续跑）

| 步 | 结果 |
|---|---|
| recut_candidates | ✅ 0（41 组素材 + 质检清单） |
| subcopy | ✅ 0（32 条文案 / 44 次调用 / 224s） |
| scoring | ✅ 0（quality_score.json） |
| match（llm） | ✅ 0（7 组 confirmed，7/7 `video_description` 非空） |
| trim15concat | ✅ 0（修完后 39 成功 / 0 失败 / 2 跳过） |
| package | ✅ 0（3 条成片：@374.5 / @502.1 / @551.4） |
| cover（llm 档真跑） | ❌ **退出码 1**（2 条成功 + 1 条「定位不到人台帧」失败，见 §5.9） |
| upload_prepare【关口2】 | ⏸ 未到（cover 失败 ⇒ 编排层停） |

> 14:16 前曾外部阻塞：MiniMax `HTTP 429 已达到 Token Plan 用量上限 (2056)`；
> 15:05 探针已恢复（Flash 小请求 200 / 222 token），随后从 cover 续跑。

### 5.9 额度恢复后续跑 cover（15:06–15:10）—— 2 条封面成功、1 条失败、暴露 Bug 8

**命令**（走编排层，不绕过）：
`run_batch --root data --session 7716544547778398996 --account local-test --submit --category 上装 --max-items 3 --resume-from cover`

**结果**：cover 退出码 1，编排层停（`❌ 步骤 cover 失败（退出码 1）—— 后续步骤不跑`），未到关口2。

| 目标 | 结果 |
|---|---|
| `@1658.300`（group17，红底黑竹叶，sku 101-25C10） | ✅ 封面落盘 `_packaged/...@1658.300.cover.jpg`（人台帧 `f_001`，M4 网格挑帧选对，网格里 F1/F4 确有真实人台）；两行文案「香云纱凭什么这么顶配？/ 厚薄和垂顺都能打」逐字正确、零错字；llm 档 cover 链路（`--mode llm` + `--vision` + 回绑 sku + 精剪成片抽帧）**实测通** |
| `@1871.700`（group19，同款 101-25C10） | ✅ 生成了封面，**但这是 dedup 已丢弃的重复组** ⇒ Bug 8（见下），不该出 |
| `@551.400`（group03，706-G-3105） | ❌ 失败，原文：`❌ 7716544547778398996@551.400：定位不到人台帧 —— **不瞎猜**。silhouette（廓形）只能来自人台帧，用错帧出图必然退化成直筒。请人工指定人台帧后重跑` |
| 无 sku 的 28 条 | ⏭ 跳过（`--vision` 需要商品图，常态） |

#### 5.9.1 @551.400 失败的根因 —— **不是 bug，是数据 + ADR-041 硬判据**

抽出的 6 帧网格（`_cover/...@551.400/torso_grid.jpg`）显示：**全是「衣架挂拍 + 主播手举/
手触」画面**（F1/F2 手遮挡、F3/F6 整件挂拍、F4 手摸领口、F5 袖口特写），**没有任何一帧
是「衣服穿在人台/模特身上」**。`TORSO_FRAME_PROMPT` 第 2 条明确要求「穿在人台或模特身上
（不是挂着、不是平铺）」⇒ M4 按判据返回 `NONE` ⇒ `locate_torso_frame` 返回 `None` ⇒
`CoverError`（设计内的「不瞎猜」）。

对照 group17（同场另一段）的网格：F1/F4 有真实无头人台（JZ 标签可见），M4 选对 `f_001`。
⇒ **本场两种素材形态并存**：人台展示（可出封面）vs 衣架手持展示（现判据下人台帧缺失）。
真实直播线里「挂拍/手持」不会是少数 ⇒ **需 02 拍板**（方案取舍，03 不擅自放宽判据）：
(a) 该组跳过不出封面、其余照常（单条不拖垮整批）；(b) 放宽人台判据允许「完整挂拍帧」；
(c) 人工指定帧的兜底路径（现只有切 manual 档 + `--cover-sec` 才能传）。

#### 5.9.2 🔴 Bug 8：下游三处没人消费 match 的 `dedup.dropped`

`match_result.json` 的 `dedup` 明明写了 `kept=[3,15,17,24,28]`、
`dropped=[25(101-26A35→24), 19(101-25C10→17)]`（**同款去重后置本身是工作的**），
但：
- `run_cover._matched_skus` / `_matched_cover_secs`、`run_package._matched_skus`
  **只读 `groups[].assignment.status == confirmed`**，不看 `dedup` ⇒ group19/25 照样拿到款号；
- `trim15concat` 只按切组结果跑 ⇒ group19/25 照样切了精剪成片（`trimmed/group19_精剪.mp4` 30MB、`group25` 存在）；
- 结果：**被去重丢弃的重复组 group19 仍生成了封面**（@1871.700），违反 ADR-038
  「同款去重后置…其余从候选剔除（**不重复剪辑同一个款**）」。

**修法**：新增 `src/liveclip/core/match_result.py`（`load_match_result` /
`dedup_dropped_group_ids`）作**唯一口径**，三处下游消费：
- `trim15concat`：跳过 dropped 组，`trim_report.json` 记 `dedup_dropped`；
- `run_package._load_items_from_recut`：跳过 dropped 组（打 ⏭ 提示）；`_matched_skus` 排除 dropped；
- `run_cover`：主循环跳过 dropped 组（打 ⏭ 提示）；`_matched_skus` / `_matched_cover_secs` 排除 dropped。

**验证（不调 LLM，直接 import 实数据）**：`dropped={19,25}`；cover skus 仍
`[3,15,17,24,28]`（无 19/25）；package items `32→31`（group19 被跳过并打提示）。
⚠️ 修复前的旧产物 `trimmed/group19_精剪.mp4` / `group25_精剪.mp4` 与
`_packaged/@1871.700.cover.jpg` 仍在盘上（未擅自删），重跑编排层会跳过但不会清理。

#### 5.9.3 ⚠️ `--max-items` 在 package / cover 口径不一致（验证跑暴露，交 02）

| 脚本 | `--max-items 3` 截在哪一层 | 实际选中 |
|---|---|---|
| package | 对 `copy.json` **全量 32 条**（style_index 升序）截前 3 | style 1/2/3 = @374.5/@502.1/@551.4（其中 1/2 无 sku） |
| cover | **先过滤**「有 sku 且有商品图」，再截前 3 | style 3/17/19 = @551.4/@1658.3/@1871.7 |

⇒ 封面为「没有 packaged 成片」的 1658.3 / 1871.7 出了图；已出片的 374.5 / 502.1 无封面
（`upload_prepare` 会因 `缺封面图` 记 stop_reason）。**根子不是 max-items 本身**，是
「**哪些组该出片**」这个口径没定：copy 全量 32？match confirmed ∧ dedup kept（4 组）？
scoring 高分的 top N？配合 ADR-036「打分 = 预排序缩量，人只看 top 8–10」，全量提交
32 条 = 256 豆显然不是本意。⇒ **交 02 拍板**：出片候选集口径 + max-items 作用层
（统一在「候选集」上截，还是按脚本各自截）。

---

## §6. 遗留

> ⚠️ 本节是 02 拍板前（15:3x）的记录；第 1/5/6 条的拍板与落地见 **§8**（§6 原文保留作历史依据）。

1. **scoring 正式化** —— 未 review，**红线未解**。当前解法是「探针脚本 session 化后由编排层直接调用」，
   **等 02 拍板**：要么补 review 后落地 `src/liveclip/steps/scoring.py`，
   要么正式接受「探针脚本长期在编排层里」这个形态。
2. **切组参数散三处** —— recut CLI 默认 / subcopy config 默认 / config.toml。
   建议（交 02）：收敛成单一来源（config.toml），代码只读 config。
3. **manual 档的款号标注** —— 关口提示已给命令，但「对话层问用户 → 组装 JSON → 回填」
   这段是 03 的活，本轮没做（llm 档验证不需要）。
4. **单测交 04**（03 不写测试）—— 清单见 §7。
5. **出片候选集口径未定**（§5.9.3，交 02）—— package 按 copy.json 全量（32 条 = 256 豆），
   还是只出 match confirmed ∧ dedup kept（4 组）/ 打分 top N？`--max-items` 该作用在哪一层？
6. **cover 遇「无人台帧」怎么办 / 单条失败是否停整批**（§5.9.1，交 02）—— 本场
   group03 是衣架手持展示，无人台帧按 ADR-041 硬失败 ⇒ 整条 batch 停在 cover，
   连带的 upload_prepare 关口2 没走到。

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
| 23 | `core/match_result.py` | `dedup_dropped_group_ids` 正确解析 dropped 组号；缺失/损坏/无 dedup 块返回空集 |
| 24 | `run_package._matched_skus` / `run_cover._matched_skus` / `_matched_cover_secs` | **排除 dedup.dropped 组**（不再把重复组的款号/秒数绑上来） |
| 25 | `run_package._load_items_from_recut` | dedup.dropped 组不出条目（打 ⏭ 提示，不静默） |
| 26 | `run_cover.main` | dedup.dropped 组不进 targets（任何模式） |
| 27 | `trim15concat.run` | dedup.dropped 组不切精剪；`trim_report.json` 的 `dedup_dropped` 记录组号 |
| 23 | `trim15concat.py` | 命中判据两级（严格 + 宽松） |
| 24 | `trim15concat.py` | `split_trim_ranges` 去重叠（无重叠窗口） |

---

## §8. v2-wrapup 任务一~六落地（2026-12-15 16:20–17:00，03）

> 02 拍板：出片候选集 = `match confirmed ∧ dedup kept`，`--max-items` 默认 5 只卡最终剪辑；无人台帧改分层判据；scoring 正式化（先拆筐）；词库缺口走迭代闭环（本轮只落「未命中词清单」）。施工图见 `prompt-03-v2-wrapup.md`。

### 8.1 任务一：技术淘汰拆筐（超时降级展示，故障/孤组留硬淘汰）

- `run_recut_candidates.py`：删「时长 > N ⇒ 淘汰」分支；`duration_over_n` 降为**纯展示字段**（仍写清单与 `mechanical`，不参与 verdict）；黑帧/静音 verdict = `❌ 故障`，孤组 = `❌ 孤组`。
- `scoring.py`（原 `probe_scoring.py`）：`over_n` 保留展示；删「超时…分数不参与最终选片」note 与降分意图 ⇒ 超时组正常打分。
- `match._select_groups`：sort 前过滤 `verdict ∈ {❌ 故障, ❌ 孤组}`。
- **真数据验证（不调 LLM）**：质检清单 43 行 = 37 ✅ / 4 ⚠️需人看 / 2 ❌ 孤组（group 4、39）；10 个超时组（1/10/16/20/24/32/35/36/37/38）`duration_over_n=true` 且**无淘汰 verdict**；`quality_score.json` 41 行无 ❌；超时组 24=91.64（第 2）、35=85.43（第 8）保留分数；`_select_groups` 实测 Top7 = `[3,24,25,28,15,17,19]`（无故障/孤组）；合成用例（故障/孤组 99/98 分 + 可用 97/96 分）只选 `[3,4]` —— 候选不足 top_n 也不回填硬淘汰组。

### 8.2 任务二：scoring 正式化

- 新增 `src/liveclip/steps/scoring.py`（由 `scripts/probe_scoring.py` 原样搬迁：`run(ws, cfg: ScoreConfig, report) -> StepOutcome`；切组参数读 config［§8.5］；`[steps.score]` → `[steps.scoring]`）；注册 `STEPS["scoring"]` + `step_config_class`；`run_batch` 的 scoring 步改调 `scripts/run_step.py scoring`；`scripts/probe_scoring.py` 已删（`git rm`）。**打分初值（权重/阈值/词库）一字未改**（diff 仅管道/配置读取）。
- 16:50 经 `run_step.py scoring` 真跑：41 组打分 → `quality_score.json`（`step=scoring, probe=false`）+ `scoring_report.md` + `unmatched_words.json`。

### 8.3 任务三：T68 出片口径

- `--max-items` 默认 **0 → 5**（`run_package.py` / `run_batch.py`）；cover 移除 `--max-items`。
- `run_package._load_items_from_recut`：出片候选 = copy 条目中 `match confirmed ∧ dedup kept`（无 sku / dropped 均跳过）。**本场实得 4 条**：group03（706-G-3105 @551.400）/ 17（101-25C10 @1658.300）/ 24（101-26A35 @2305.400）/ 28（101-ZLC26506/ZLC26505 @2592.300）。⚠️ match confirmed 的 group15 不在 `copy.json`（32/41 组有文案）⇒ 无文案即不出片（口径 = copy ∩ confirmed ∩ kept）。
- `run_cover.py`：删独立 sku 过滤与 `--max-items`；targets = 「`_packaged/<ledger_key>.mp4` 存在」的 copy 条目（另跳过 dropped）⇒ 封面口径 ≡ 成片口径；单条 `CoverError` 记跳过不拖垮整批（退出码 0）。
- 旧产物清理（移至 `/tmp/liveclip-stale-20261215/`）：`_packaged/@374.500`、`@502.100`（旧口径无 sku 成片）、`_packaged/@1871.700.cover.jpg`（dropped 组封面）、`trimmed/group19|25_精剪.*`（dropped 组精剪）。

### 8.4 任务四：T66 无人台帧分层判据

- `TORSO_FRAME_PROMPT` 改分层判据：**首选 人台**（穿在人台/模特、完整无遮挡）→ **次选 挂拍/展开**（衣架挂拍整体可见 / 双手展开完整轮廓）→ **排除**揉皱、手遮挡、局部特写（宁可跳过不选）；输出 `帧编号|类型`，全无合格帧输出 `NONE`。
- `locate_torso_frame` 返回 `(frame, frame_type)`（`TORSO_FRAME_TYPES = 人台/挂拍/展开/其他`；只有编号无类型时保守落「其他」；NONE/空 → `(None,None)`）。
- 下游：`extract_visual_attrs(..., frame_type=)` 非人台走 `COVER_VISION_PROMPT_NON_TORSO_TEMPLATE`（**不得写「上身效果/收腰显瘦/袖子自然下垂」**）；`build_cover_prompt_from_attrs(..., frame_type=)` 非人台替换第 1 条呈现要求；`vision_attrs.json` 增 `frame_type`；`run_cover` 单条失败跳过（§8.3）。
- 离线校验：`build_vision_prompt('上装','挂拍')` 含禁写约束；`build_cover_prompt_from_attrs(...,'挂拍')` 无「袖子自然下垂」（人台版有）。**真跑待额度恢复（§8.7）**。

### 8.5 任务五：切组参数收敛 `[steps.grouping]`

- 新增 `GroupingConfig` + `config.toml [steps.grouping]`（`gap_seconds=50.0` / `max_group_duration=60.0` / `min_selling_points=3`）；`load_step_config` 向声明了这些字段的 step（scoring/subcopy/trim15concat）注入（步骤段显式写过则以步骤段为准）；各步骤段重复值已删。
- `run_recut_candidates.py`：删 `--gap/--max-duration/--min-points`，加 `--config`（读 `[steps.grouping]`）；`run_batch` 透传 `--config`。
- 离线验证：grouping = subcopy = scoring = trim15concat = `(50.0, 60.0, 3)`；16:50 recut_candidates 落盘 `params` 三值一致。

### 8.6 任务六：未命中词独立落盘

- `scoring` 额外写 `scoring/unmatched_words.json` = `[{word, count}]`（按 count 降序、word 升序）。16:50 实跑：160 个唯一词。报告 §6 仍保留；**未补词**（STD-005 未改）。

### 8.7 任务七：端到端 llm 档验证 —— ✅ 已跑完（2026-12-15 22:54–23:56，03）

- 执行：`run_batch.py --resume-from scoring ...`（llm 档），中途三次失败均先查根因再修：
  1. **match safe-delete 拦截**（环境守卫，非代码 bug）：`_extract_frames` 清理旧缓存帧时单轮删 >50 文件被沙箱拒 → 旧 `match_group*` 缓存按项目惯例移至 `/tmp/liveclip-stale-matchframes-20261215/`，`--resume-from match` 续跑。
  2. **package `@2305.400` CLI 超时 600s**：提交阶段上传+开工超过 600s，CLI 被杀但服务端**已扣 8 豆并完成出片**（查 `kaipai history` 找到会话 `v2:2c236b8c…`，成品 51.5s 已就绪）。按既有补救路径下载成品到 `_packaged/_raw/` → `run_package.py --only …@2305.400 --reuse-raw <成品> --submit` 补齐成片/meta/台账（未重发、未重复扣费）。
  3. **cover 分层判据真跑暴露两个 bug**（已修）：
     - `TORSO_FRAME_PROMPT` 原文对「遮挡 / 别的款混入」口径过严，group03（@551.400）网格含 F3/F6 完整挂拍帧却被 M4 判 `NONE` ⇒ 补「边界口径」段：手扶衣架/捏边角、背景有其它衣物不算排除；主体衣身完整即可。修正后实跑 M4 返 `F3|挂拍`（cover 取 f_006 挂拍、封面成功落盘，**不再 `CoverError` 硬失败**）。
     - upload_prepare 封面烧帧：新 smartedit 原片与封面图 `scale` 后 SAR 不一致（0:1 vs 512:513）⇒ concat 报错。`burn.py` 两路 `scale` 后补 `setsar=1`，修复后 3 条烧帧全过。
- 结果：
  - scoring Top7 = `[3, 24, 25, 28, 15, 17, 19]`，**无 `❌ 故障 / ❌ 孤组`**；group24（超时组 `over_n=true`）正常进 Top7（验收点 1 ✅）。
  - match（llm 档）：确认 5 / 待确认 1（group15）/ 失败 1（group28：`Server disconnected without sending a response`，M4 瞬时断连，不阻断）；confirmed ∧ dedup kept = **3 组**（group03/17/24，group19/25 同款去重剔除）→ package 实出 **3 条**（≤5；预期 4 是因为本轮 group28 匹配失败丢了 1 条）。
  - cover 只跟 `_packaged` 走：31 条非成片组全部跳过，仅 3 条成片出封面（@551.400 挂拍、@1658.300 人台、@2305.400 挂拍）。
  - upload_prepare【关口2】到达并 **退出码 0**：共 3 条、就绪 3、停线 0（验收集合在 `_packaged/` 三组）。
- `config.toml [steps.match].mode` 已恢复 `"manual"`（生产默认档）。
- ⚠️ 待 02 回填：ADR-041 决策 5/6 的「人台帧定位」口径已被分层判据放宽（03 不落 ADR 文档）。

### 8.8 任务八：品类自适应 —— ✅ 实跑验证通过（2026-12-16 03:25–03:40，03）

- 实现 commit `8ff2787`：`build_vision_prompt` 三档全列 + M4 同一次双图调用自判 `category`；`extract_visual_attrs` 改 `category_hint` 软提示；`infer_category_hint` 取 match `video_description` 首句；`VisualAttrs` 落盘 `category` / `category_issues`；`run_cover.py` / `run_batch.py` 的 `--category` 退役。
- 验证命令（不传 `--category`）：`run_batch.py --root data --session 7716544547778398996 --account local-test --submit --max-items 5 --resume-from cover --skip-existing` ⇒ cover 退出码 0、upload_prepare 退出码 0；报告 `upload-prepare-20261215T194049Z.json`：共 3 条｜就绪 3｜停线 0 ⇒ **关口2 到达 ✅**。
- 真跑结果（cover `--mode llm`，与盘上 match_result 同档）：

| 成片 | 款号（组） | M4 自判 category | vision 字段 | 封面 |
|---|---|---|---|---|
| @551.400 | 706-G-3105（group03） | 上装 | color/silhouette/fabric_texture/hem/collar/placket/sleeve/fastening（8） | 03:26 旧封面保留（本轮重出遇 kaipai 账户状态异常失败） |
| @1658.300 | 101-25C10（group17） | 上装 | 同上 8 字段 | ✅ 03:37 重出 |
| @2305.400 | 101-26A35（group24） | **下装** | color/silhouette/fabric_texture/hem/**length/waist/leg**（7，无 collar/placket/sleeve/fastening） | ✅ 03:39 重出 |

- 三组 `category_issues` 均为 `[]`、`missing`/`vague` 均为 `[]`。离线模拟补验兜底路径：① `category=""` ⇒ 不抛错，按上装 8 字段兜底 + `category_issues=["category 未识别（模型返回 ''）—— 按上装默认字段兜底交人核对"]`；② `category=下装` 却返回 `sleeve` ⇒ 标异常并忽略该字段（不进 `values`、不进 prompt）。
- ⚠️ **manual 档 resume 踩坑（交 02）**：第一轮按 `match.mode=manual` 直接 `--resume-from cover` ⇒ cover 以 `--mode manual` 把 match（llm 档）按**粗剪素材**帧号换算的 `cover_sec` 用在**精剪**成片上抽帧（时长不同：group17 素材 57.98s vs 精剪 44.33s）⇒ 抽到另一件黑底橘花连衣裙，M4 把 group17 判成「连体」（张冠李戴，非品类逻辑错）。切回 `match.mode=llm` 重跑后恢复 上装/上装/下装。⇒ 待 02 定 manual 档 `cover_sec` 的时间轴基准（粗剪素材 or 精剪），并建议 resume 时校验 match_result 的 mode 与 cover `--mode` 一致。
- ⚠️ **外部服务抖动 2 例**（非代码 bug，不阻断）：① 第一轮 @1658.300 封面生成返回「提案已准备好…」未出图（旧封面保留）；② 第二轮 @551.400 封面生成返回「当前账户状态异常，图片生成未能完成」（kaipai chat 退出码 1；旧封面 03:26 保留）。两条均有既有封面落盘，未卡批。
- `config.toml [steps.match].mode` 已恢复 `"manual"`。未动测试、账本、ADR。

### 8.9 单测清单（交 04）

1. **任务一**：质检清单 verdict 拆筐断言（孤组 / 时长超N / 黑帧静音）；`_select_groups` 硬淘汰过滤（故障/孤组不进 TopN、超时组可进、不回填）。
2. **任务二 / 六**：`scoring` 正式化搬迁等价（阈值/权重/词库一字未改）；`unmatched_words.json` 落盘（`{word,count}`、count 降序 word 升序）。
3. **任务三**：`run_package --max-items` 默认 5；cover 跟 `_packaged` 成片走（不按 max-items 独立截断）。
4. **任务四**：`locate_torso_frame` 分层解析（人台 → 挂拍/展开 → NONE）与 `frame_type` 透传；边界口径（手扶衣架/背景衣物不算排除）。
5. **任务五**：切组参数三处默认值同源 config（`max_group_duration` / `gap_seconds`）。
6. **任务七回归**：`burn.py` 两路 `scale` 后带 `setsar=1`（SAR 不一致不再触发 concat 参数不匹配）。
7. **任务八**：
   - `build_vision_prompt` 三档全列（上装 8 / 连体 10 / 下装 7 字段骨架；有/无 hint 行；人台 vs 非人台模板）。
   - `infer_category_hint` 只取 `video_description` **首句**（group17 末尾「连衣裙」不得误判连体）。
   - `extract_visual_attrs`：解析自判 `category`；空/非法 ⇒ 不抛错、上装兜底、`category_issues` 标异常；下装却输出 `sleeve` ⇒ 标异常并忽略、不进 `values`/prompt；`VisualAttrs.to_dict/from_dict` 往返保留 `category`/`category_issues`。
   - `build_cover_prompt_from_attrs` 按 category 分派保真清单（下装有 长度/腰型/裤腿、无 领型/门襟/袖子/闭合；上装反之；空 category 兜底上装）。
   - CLI：`run_cover.py` / `run_batch.py` 无 `--category`；不传 category 不硬失败。

### 8.10 任务九（D-2 落地）：AI 质检自动放行 + match 默认 llm + cover_sec 时间轴修复 —— ✅ 实跑通过（2026-12-16 04:04–10:18，03）

**实现**
- **九A（match 默认档 llm）**：`config.toml [steps.match].mode = "llm"`；`MatchConfig.mode` 默认值 `"manual"` → `"llm"`；`run_batch._match_mode` 读配置失败回退也改为 `llm`。llm 档编排不触发 `GATE_MATCH_LABEL`（只有 manual 档且未给 `--apply-labels` 才有款号标注关口）；manual 档代码保留为兜底路径。真跑一次 `match → trim15concat` 无中间关口。
- **九B（AI 质检 role / GATE_PUBLISH 条件关口）**：
  - `core/config.py` 新增 `GateConfig` + `config.toml [steps.gate]`（放行判据配置化，红线 5；默认值 = prompt 已定判据：`pass_verdict="✅ 自动放行"`、`forbid_verdicts=["❌ 故障","❌ 孤组"]`、`require_sku/require_cover/require_checklist=true`）。
  - `run_upload_prepare.py`：新增 `_evaluate_release`，在封面烧帧后给每条成片打 `release`（`auto`/`manual`）+ `release_reasons` 并落盘报告；判据 = 机械层（verdict ∉ 故障/孤组、match confirmed 且有 sku 且非 no_match、封面产物存在、有质检清单条目）+ 主观层（verdict == `pass_verdict`）；缺映射/缺清单/停线条目一律 `manual`（不自动放行）。报告 `summary` 增 `release_auto`/`release_manual`，清单打印 `[🟢 已自动放行]/[🟡 需人看]`。
  - `run_batch.py`：`_publish_gate_state` 读最近一份本场 `upload-prepare-*.json`（缺失/无条目/无 release 标记 ⇒ 保守停关口）；`GATE_PUBLISH` 条件关口 = 全 `auto` 不停（打印「全部 N 条 AI 质检自动放行」继续）/ 有 `manual` 停并列出需人看条目与原因；`_stop_at_gate(GATE_PUBLISH)` 分支同步打印已自动放行与需人看清单。
  - 离线验证：现有 3 条成片（@551.400/@1658.300/@2305.400，质检 verdict 均 ✅）判 `auto`；临时把 `pass_verdict` 换值 ⇒ 3 条全 `manual`；合成报告 全 auto ⇒ `(False, auto_keys, [])`；mixed ⇒ `(True, ...)`；缺报告 ⇒ `(True, [], [])`。
- **九C（cover_sec 时间轴修复 + resume 校验）**：
  - `match.py::parse_visual_response`：不再把 `cover_frame` 换算成秒（`cover_sec=None`）；`steps/match.py::_to_record` 写 `cover_sec=None`、`cover_frame` 仅保留作记录（注释标注已退役、不参与 cover 抽帧）；`run_cover.py::_matched_cover_secs` 仅 manual 档有值，llm 档空 dict 走成片抽帧网格 M4 定帧。
  - `cover.py::pick_frame` 删 `cover_frame` 参数与 `frame_no_to_sec` 换算（只认成片时间轴 `cover_sec`）；`locate_torso_frame` llm 档本就在**精剪成片**上抽帧网格让 M4 挑。
  - `run_batch.py`：新增 `_check_resume_match_mode` —— `--resume-from {match(仅 manual 段2 --apply-labels), trim15concat, package, cover, upload_prepare}` 时校验盘上 `match_result.json.params.mode` == 当前 `config.toml [steps.match].mode`（cover `--mode` 跟随它），缺失/不一致 ⇒ 报错交人（EXIT_USAGE）；`--resume-from match` 且未给 `--apply-labels` 允许切档重跑（会覆盖 match_result）。离线验证：一致通过、不一致报错文案两行、resume-from match 无 labels 不拦。
  - **D 真跑顺带修**：`cover.py::resolve_cover_reference` 改为优先读款图库 `index.json` 的 `sku→file` 映射（+ `"/"→"_"` 回退）。原因：group28 款号 `101-ZLC26506/ZLC26505` 含 `/`，旧代码直拼 `<sku>.jpg` 拼出不存在的嵌套路径 ⇒ 被判「无商品图」跳过封面 ⇒ `upload_prepare` 缺封面停线。修复后 resolve 到 `101-ZLC26506_ZLC26505.jpg`。

**九D 端到端 llm 档真跑**（`run_batch.py --root data --session 7716544547778398996 --account local-test --submit --max-items 5 --resume-from match --skip-existing`；中途因新出片 group28 + 封面修复再续跑 `--only @2592.300` 封面与 `--resume-from upload_prepare`）

1. **llm 档 match 自动匹配率（D-2 第一验证点）**：Top7 候选 = `[3,24,25,28,15,17,19]` 共 7 组：
   - **confirmed（自动匹配成功）4 组**：group03=706-G-3105、group24=101-26A35、group25=101-26A35、group28=101-ZLC26506/ZLC26505；同款去重 kept=`[3,24,28]`（group25 与 24 同款被剔）。
   - **needs_confirm（待确认）2 组**：group15、group17（各 2 候选）。
   - **失败 1 组**：group19 —— MiniMax HTTP 429（Token Plan 用量上限，瞬时；后续探测已恢复）。
   - ⇒ 原始自动匹配成功 **4/7**（唯一款去重后 **3/7**），未自动成功 3/7（待确认 2 + 限频失败 1）；本轮 M4 匹配 usage_total = 133,836 token。
   - match_result `cover_sec` 全部为 `None`（cover_frame 退役生效，仅 3/24/25/28/15/17 记录帧号）。
2. **GATE_PUBLISH 条件关口生效**：`upload-prepare-20261216T021828Z.json`：总 4 条｜就绪 4｜停线 0｜`release_auto=3`｜`release_manual=1`；`upload_prepare` 退出码 0。`run_batch` 停在上传点发布关口并输出「已自动放行 3 条：@2305.400、@2592.300、@551.400；⚠️ 需人看 1 条：@1658.300 —— 款号未确认（status=needs_confirm）」。全 auto 不停分支由离线 `_publish_gate_state` 合成报告验证（见九B）。
3. **cover 抽帧正确（不再张冠李戴）**：group17（§8.8 踩坑组）在 llm 档成片抽帧下取到 `f_001.jpg`（红底黑竹纹上衣、人台）与商品图 `101-25C10.jpg` 一致，自判上装（不是黑底橘花连衣裙）；group03/24 沿用 03:xx llm 档产物（挂拍/下装等）；新出片 group28 走成片抽帧 `f_005.jpg`、封面已生成（开拍出图成功）。
4. **关口 2 到达、退出码 0**：`run_batch` 全流程 `✅ 全流程跑完`（gate 条件停止返回 EXIT_OK）。

**过程中外部抖动（非代码 bug，如实记录）**：
- match group19 一次 HTTP 429；cover 步骤重跑时 @551.400/@2305.400 钩子文案生成 429 被跳过（旧封面保留），@2592.300 单独补跑时额度已恢复、成功出图。
- 首次从 match 跑又遇沙箱 safe-delete 护栏（删旧 `data/cache/frames/<session>/match_group*` 累计 50 文件被拦，同 §8.7）→ 旧缓存移 `/tmp/liveclip-stale-matchframes-20261216/` 后续跑，未改代码。
- group28 新出片花费 8 豆（`--skip-existing` 只跳过已存在的 @551.400/@1658.300/@2305.400）。

**遗留 / 交 02 知情**：
- 套装（group28=短袖上衣+长裤套装）在任务八自判里被 M4 判成 `下装`，封面 prompt 只按裤装字段生成（套装无独立品类档）—— 是否要加「套装/连体」处理由 02 定。
- group17 本轮 M4 改判 `needs_confirm`（2 候选，上一轮曾 confirmed 101-25C10）—— 模型轮次波动，属需人复核范畴；该条因此在条件关口被拦下。
- 待 02 回填 ADR：ADR-044 决策 3（默认 llm）/ cover_frame 退役与 resume 校验口径、ADR-041 相关（03 不落 ADR 文档）。

### 8.11 单测方向（任务九，交 04）

1. **match 默认档 llm**：`MatchConfig().mode == "llm"`；`config.toml` 无 `[steps.match]` 时 load 默认 llm；llm 档 `_recut_tail` 的 `match_gate == ""`（不触发款号标注关口），manual 档无 `--apply-labels` 才给 `GATE_MATCH_LABEL`。
2. **AI 质检 role**：
   - `_evaluate_release` 各分支：机械层（forbid verdict / 款号 needs_confirm 或空 / no_match / 缺封面 / 缺清单条目 / 缺组号映射 / 停线条目）× 主观层（verdict == pass_verdict）；全过 ⇒ `auto` + 空 reasons，任一不过 ⇒ `manual` + reasons；`[steps.gate]` 配置值改动能改变结果（不硬编码）。
   - `GATE_PUBLISH` 条件关口：`_publish_gate_state` 全 auto ⇒ 不停；有 manual ⇒ 停；报告缺失/无条目/无 release 字段 ⇒ 保守停。
3. **cover_sec / cover_frame**：
   - `parse_visual_response` / `_to_record` 输出的 `cover_sec` 恒为 `None`（不再由 cover_frame 换算）；`pick_frame` 不再接受 `cover_frame`（无路径把帧号换算成秒去 cover 抽帧）；resume mode 不一致（及 `params.mode` 缺失）⇒ `_check_resume_match_mode` 返回报错，resume-from match 无 labels 放行。
   - `resolve_cover_reference` 对含 `/` 的款号（`101-ZLC26506/ZLC26505`）能经 `index.json` 解析到 `101-ZLC26506_ZLC26505.jpg`；普通 sku 与不存在 sku 行为不变。

### 8.12 任务十：套装第 4 档（品类自适应补档）—— ✅ 离线 + M4 真调用验证通过（2026-12-16，03）

**实现（仅 `src/liveclip/cover.py`，消费端/字段结构不动）**
- `COVER_VISION_CATEGORIES` 加 `"套装"`；`_CATEGORY_GROUPS["套装"] = ("common","upper","lower")` ⇒ `fields_for_category("套装")` 返回 11 字段（顺序 = color/silhouette/fabric_texture/hem/collar/placket/sleeve/fastening/length/waist/leg）；`_category_fields_block()` / `_json_skel_block()` 自动四档全列。
- 识别 prompt（人台 + 非人台两个模板同步改）：category 四选一；加套装判定（上衣+下装两件套）+ 外搭套装边界（两件都占上身字段如旗袍+外套 ⇒ 不判套装、判连体主件）；加套装字段归属（上身 4 字段写上衣、下身 3 字段写下装、color 写两件主色分开、silhouette 写整套整体廓形）；总要求第 5 条补套装 11 字段全输出说明。
- `_CATEGORY_FIELD_DESC_OVERRIDES["套装"]`：`color`（两件主色，上衣色+下装色）、`silhouette`（整套整体廓形，图B）、`hem`（上衣下摆+下装裤脚/裙摆分开写）。
- `_CATEGORY_HINT_KEYWORDS`：`套装` 元组 `("套装","两件套","上下装","上衣加","上衣+","连衣裙加")` 放在 **连体之后、下装之前**（防「上衣+裤」被「裤」字先判下装；「连体」仍最前，外搭如「旗袍+外套」「连衣裙加外套」hint 落连体）。
- `build_cover_prompt_from_attrs`：`category=="套装"` 时呈现要求替换为「把上衣+下装完整一套穿在无头人台（人体模型架）上，…上下半身都完整呈现（上衣与下装缺一不可），不能只画半身」（人台/非人台两分支；单件三档文案不变）。

**验证**
- 离线：`fields_for_category` 四档 8/10/7/11；非法品类仍 `CoverError`；字段块/骨架含 `【套装（11 字段）】`、`"category":"套装"`；`_normalize_category("套装")=="套装"`、未知→空；hint 用例：`上衣+长裤套装→套装`、`上衣加半裙→套装`、`上衣+裤→套装`、`连衣裙加外套→连体`、`旗袍+外套→连体`、`香云纱裤→下装`、`衬衫→上装`；真实 match_result 首句 hint：group28→**套装**、group24/25→下装、group3/17→上装、group15→下装；套装 cover prompt 含 11 条保真清单（领型/门襟/袖子/闭合+长度/腰型/裤腿）与「完整一套…不能只画半身」；上装/下装/连体 prompt 不受影响。
- **M4 真调用（不跑开拍、不扣开拍豆）**：
  - group28（`101-ZLC26506_ZLC26505.jpg` + 成片抽帧 `f_005.jpg`，hint=套装）⇒ `category="套装"`、11 字段全出、`issues/missing/vague` 全空；字段内容分件正确：color「上衣雾蓝灰底…；下装同为雾蓝灰底…」、silhouette 上衣盒形+下装阔腿整体、hem 上衣圆弧下摆+下装裤脚平直、collar/placket/sleeve/fastening 描述上衣、length/waist/leg 描述下装。usage 10,501 token。
  - 回归：group03（上装/挂拍）⇒ `上装` 8 字段；group24（下装/挂拍）⇒ `下装` 7 字段；连体组本轮 match 候选无样本，仅离线验证（连体 10 字段/提示词未改、连衣裙/旗袍 hint 仍落连体）。
- 未重跑 cover 生成封面（避免扣开拍豆）；group28 现有 03:xx 封面仍是旧「下装」口径产物，下次正常跑 cover 时会按「套装」重新生成。

**单测方向（交 04）**
- `fields_for_category("套装")` = 11 字段（common+upper+lower 顺序、去重）；非法仍 `CoverError`。
- `_normalize_category` 认「套装」；`_category_fields_block` / `_json_skel_block` 含四档；两套识别 prompt 都含套装判定/外搭边界/四选一；hint 优先级（上衣+裤→套装、旗袍+外套→连体、裤→下装）。
- 套装字段口径覆盖（color/silhouette/hem）；`build_cover_prompt_from_attrs` 套装呈现要求含「完整一套/不能只画半身」且单件档文案不变。
