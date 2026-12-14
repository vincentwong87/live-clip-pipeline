# 交接提示词 —— match 款号两段式交互标注 + concat 帧率修复（第五轮，两个改动打包）

> **交接目标**：两个独立改动打包——① **match 款号 manual 档两段式交互标注**（段1 抽候选帧出清单、段2 `--apply-labels` 补标，含 `cover_sec` 封面帧秒数填回）；② **concat.py 帧率规范化**（续切直出素材统一 30fps CFR，消除 VFR 非标准帧率导致 smartedit 报 `indeterminate`）。
> **依据**：ADR-038 决策 6（款号两模式 manual/llm）+ 端到端出片首跑实锤（2026-12-14，group42 成片首跑，暴露 concat 帧率 bug）。
> **基线**：上轮（RES-038，commit `f52a0fe`）已实现 manual 两段式交互标注（段1 出清单、段2 `--apply-labels` 补标）。本轮在它之上**修 concat 帧率**，不推翻段1/段2 的款号逻辑。llm 档的款号逻辑一行不碰。
> **⚠️ 封面相关改动已拆出**：封面帧物理量兜底退役、封面画面商品图参考、封面文案钩子、保真清单——**全部在 `prompt-03-cover.md`，本 prompt 不再含封面改动**。本 prompt 只保留「match 段2 填回 `cover_sec` 字段」这个与 match 侧的契约（cover 侧读它）。
> **当前分支**：`release/V2.0`。**只在本分支 feature 上 commit，不碰 main、不 merge、不 tag。**

---

## 0. 先读这几份（换模型后必须重新对齐上下文）

你（03）是从 MiniMax 模型换到积分制模型接手的，**看不到之前的对话**，先按顺序读对齐：

1. `docs/adr/038-llm-visual-one-shot.md` —— 权威决策。决策 1~5 是 llm 档现状（不碰），决策 6 是本次要改的（manual 交互标注）。
2. `docs/research/036-s32-visual-oneshot-implementation.md` —— llm 档三合一的实现报告 + 四组对照实验。
3. `docs/research/037-s33-match-mode-manual-llm.md` —— **上一轮（你的基线）** manual/llm 两模式的实现报告。你本轮改的就是它的 manual 档。
4. `data/recut/s25/match/match_result.json` —— 已验收的结果样例（字段结构参照它）。

**为什么换模型不影响之前的成果（关键，别误判）**：

- 代码里 `call_llm` 调的模型是**运行时配置**，写死在 `config.toml` 的 `[steps.match] model = "MiniMax-M4"`，凭据读 `~/.workbuddy/models.json`。
- 你（03）**会话用哪个模型**，只决定「你写代码时烧谁的 token」，跟代码运行时调哪个模型**完全无关**。
- ⇒ 换模型**不改变任何代码行为**，之前的验收结果（42→101-25B31、22/18→同款 101-25C10、manual 档去重 kept=[22] dropped=[18]）**依然有效，不需要重测款号精度**。

---

## 1. manual 档的精确语义（本轮唯一要改的）

**先认清定位，别搞反主次**：2.0 核心是「通过各种方法提升成片质量」，**LLM match（llm 档三合一）是相对核心功能、核心资产**。`manual` 档不是来「替换 llm」的，它的定位是——**开发期省额度的日常默认档**：llm match 跑通后，日常切 manual（零 LLM）推进其他环节（出片/封面/精剪等），只在调试 match 本身时切回 llm。

**manual 档 = 两段式交互标注，不是「读配置文件」**：

| 段 | 谁做 | 做什么 |
|---|---|---|
| **段1** | match 脚本（manual 档） | 选片 Top N 组 → 每组抽 **N 张候选帧** → 全落 `manual_pending` + 落**待标注清单** → 结束 |
| **段2** | 对话层（AI） | 读清单 → 展示候选帧问用户 → 用户口头答**款号 + 封面帧（挑一张）** → AI 调**补标入口**填回 → 去重落盘 |

**关键：款号的提供从「用户手写文件」改成「AI 对话采集后落盘」。用户永远不碰任何文件。**

### 1.1 manual 档两段式（相对上轮 RES-037 的变化）

**删掉（上轮做错的）**：
- ❌ `_load_manual_sku`（读用户手写 `manual_sku.json`）
- ❌ `manual_sku.json` 文件本身
- ❌ `_to_manual_record` 里「从扁平映射转 assignment」的那套（段2 补标入口直接产 confirmed assignment，不再需要扁平 → 对象的转换层）

**新增（本轮要实现）**：

1. **段1 —— 出待标注清单**（`run_step.py match --mode manual`，无补标参数）：
   - 复用 `_select_groups` 选 Top N 组（**不变**）；
   - 为每组**等间隔抽 N 张候选帧**（均匀采样、**不做质量判断**，**零 LLM、零 M4**，本地 ffmpeg；N 建议 6 张、覆盖全片、可配置）；
   - 全组落 `assignment.status = "manual_pending"`（款号空），写 `match_result.json`；
   - 另落一份**待标注清单** `match/manual_pending.json`，内容 = `[{group_id, final_score, frames: [候选帧路径...]}]`（供对话层 AI 读出来问人）；
   - 结束，status 标「待人工标注」。

2. **段2 —— 补标入口**（供对话层 AI 在问完用户后调用）：
   - 命令行接口（契约必须清晰，对话层 AI 靠它填回）：`run_step.py match --mode manual --apply-labels '<json>'`，`<json>` = `{"group42": "101-25B31", "group18": "101-25C10"}`（键兼容 `"group42"` 或 `"42"` 两种写法，**沿用 `_load_manual_sku` 的键解析逻辑，但改成读参数不读文件**）；
   - 收到 `--apply-labels` 后：把对应组的 `assignment` 改成 `{"status": "confirmed", "sku": <款号>}`（未在参数里的组保持 `manual_pending`）→ 复用 `_dedup_by_sku` → `_write_result` 落盘；
   - **不落中间文件**（款号直接从参数进 assignment，不写 `manual_sku.json`）。
   - **本轮新增：封面帧一并填回**（见 §1.3）——款号 + 封面帧（人挑的候选帧）同一条命令填回，不拆成两次。

**为什么改**（ADR-038 决策 6 理由）：用户 2026-12-14 指出——「llm 返回 sku 你采纳」和「我直接给你 sku」是同一件事，都是「给这个 group 一个款号」，不该搞成「llm 走一条路、人写一个配置文件走另一条路」两条异构链路。交互式 = 人在「送开拍前本就要看这 5 条」的节点上，顺手口头报款号，AI 落盘。**异构只应发生在「谁填 sku」这一个点（LLM 猜 vs 人答），且这个点天然分叉；拿到 sku 之后的下游（去重/落盘/封面）必须同构**——上轮已经同构了（都落 `match_result.assignment.sku`），本轮只是把「人给款号」的方式从「写文件」换成「对话答」。

### 1.3 段2 填回封面帧秒数（`cover_sec`，契约保留，封面实现见 cover prompt）

match 段2 的 `--apply-labels` 值扩展为「字符串（只款号）或对象（款号+封面帧秒数）」。对象形如 `{"group42": {"sku": "101-25B31", "cover_sec": 25.0}}`。**人挑的是候选帧序号（第几张），对话层 AI 把「第几张」反查成秒数后再填 `cover_sec`** —— 段2 落盘时 `match_result.json` 组记录填 `cover_sec`（秒）；llm 档则填 `cover_frame`（帧号），两字段不冲突。

**⚠️ 封面帧的「谁选、物理量兜底退役、pick_frame 改造」全部在 `prompt-03-cover.md`** —— 本 prompt 只负责产出 `cover_sec` / `cover_frame` 字段，cover 侧读它。

### 1.2 llm 档（本轮**完全不碰**）

- 决策 1~5（LLM 自选帧、1s 抽帧、证据链、16格/页+460px、三合一）**原样保留**；
- 「无匹配 → 加密重跑」上轮已砍掉（失败直接交人工），本轮不重复改；
- llm 档唯一欠着的是**真跑复验**（上轮额度 429 没做成），那等明天额度恢复再跑，**不是本轮代码改动**。

---

## 2. 改动范围（文件级，按顺序）

### 2.1 `src/liveclip/steps/match.py` —— `_run_manual` 重写成两段式

- `_run_manual` 拆成两条路径（按有无 `--apply-labels` 参数分）：
  - **无参数** → 段1：选组 → 抽候选帧 → 全 `manual_pending` 落盘 + 落 `manual_pending.json` 清单 → 结束；
  - **有参数** → 段2：解析 `--apply-labels` 的款号映射 → 覆盖对应组 assignment 为 confirmed → `_dedup_by_sku` → `_write_result` 落盘。
- 删 `_load_manual_sku`（文件读取）；其「键兼容 `group42`/`42`」的解析逻辑改到 `--apply-labels` 参数解析里复用。
- 删 `_to_manual_record` 里「扁平映射 → assignment」的转换（段2 直接产 confirmed assignment；段1 直接产 manual_pending assignment）。
- 候选帧抽取：新增一个轻量函数（如 `_sample_candidate_frames`），本地 ffmpeg 等间隔抽 N 帧、**不做质量判断**，**不调 LLM**。

### 2.2 命令入口 —— 加 `--apply-labels` 参数

- 找到 `run_step.py`（或 match 步骤的命令行入口），给 match 步骤加 `--apply-labels`（字符串，JSON）。
- 契约：`--mode manual` + `--apply-labels '{"group42":"101-25B31"}'` = 段2 补标；`--mode manual`（不带 `--apply-labels`）= 段1 出清单。
- 参数穿过 `run()` / `_run_manual` 的签名（`labels: dict[int,str] | None`）。

### 2.3 落盘字段

- `match_result.json` 的 `params` 里补一个 `labels_source` 字段（`"interactive"` 段2 / `"pending"` 段1），便于事后核对。
- 段1 的组 record：`assignment = {"status":"manual_pending","sku":""}`，`cover_frame=None`、`cover_sec=None`（封面帧待人工指认，见 §1.3），`usage=None`。
- 段2 补标后：`assignment = {"status":"confirmed","sku":...}`，其余字段同段1。
- 待标注清单 `match/manual_pending.json` 结构：`[{"group_id":42,"final_score":0.87,"frames":["<路径1>","<路径2>",...]}]`。

### 2.4 `src/liveclip/concat.py` —— 帧率规范化（修复 smartedit `indeterminate`）

**根因**（端到端首跑实锤）：`concat_videos` 的 `reencode` 分支 `-vf` 只有 `scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1`，**没有 `fps=` 规范化**。直播流是 VFR（可变帧率），续切片段被原样保留成 29.09fps 非标准帧率。开拍 smartedit 只认标准帧率（1.0 成功素材是 30fps），提交 VFR 素材直接报 `TASK_STATE_FAILED` /「处理失败 / indeterminate」。

**验证**：本地 `fps=30` 转码后 probe=30.0fps，重新提交 smartedit **一次通过** ⇒ 帧率假设成立。

**改法**：`reencode=True` 分支的 `-vf` 改成 `fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1`（`fps=30` 放最前，先规范化帧率再 scale）。**一行改动**。`reencode=False`（`-c copy` 流复制）分支**不改**——流复制本来就不该动帧率，且出片默认走 reencode。

**注意**：`fps=30` 对已经是 30fps CFR 的素材是 no-op，对 VFR 素材会轻微补帧（29→30），无副作用。若未来直播源帧率不是 30（如 25/60），再考虑按源帧率取整，本轮先固定 30。

---

## 3. 红线（改的时候别碰）

1. **`src/liveclip/match.py` 里的核心函数一行不删**：`match_frames`、`parse_visual_response`、`parse_match_response`、`build_candidate_pages`、`build_frame_grid`、`_as_bool`、`frame_no_to_sec`、证据链 prompt、16 格/页 + 460px 常量。这些是 llm 档真跑验收过的，改坏会回退款号精度。
2. **不碰测试**：单测是 04 的活。你只写实现，不写/不改 `tests/`。若改实现导致既有测试红，**不要自己改断言**，整理成 proposal 交回来。
3. **不碰 llm 档的任何代码**（`_run_llm` / `_match_one` / `_extract_frames` 的 llm 路径）。本轮只改 manual 档。
4. **数据外传红线不变**：款号是**禁传字段**，只本地读写，绝不出现在任何发给模型的文本里（`--apply-labels` 的款号不进任何 LLM prompt）。
5. **`concat.py` 只改 `-vf` 一处**：加 `fps=30`。`concat_videos` 的其它参数（preset/crf/copy 分支）、`_probe_duration`、`_ffmpeg_binary` 全部不碰。
6. **`cover.py` 本轮不碰**：封面相关改动（`pick_frame` 物理量兜底退役、商品图参考、文案钩子、保真清单）全部在 `prompt-03-cover.md`，本 prompt 不动 `cover.py`。

---

## 4. 验收标准（改完自查）

1. **manual 段1（零 LLM，现在就能跑）**：跑 `match --mode manual`（不带 `--apply-labels`）→ 确认：`match/manual_pending.json` 生成、每组有 N 张候选帧路径（`frames` 列表）、`match_result.json` 全 `manual_pending`、`cover_frame`/`cover_sec` 全 null、**零 LLM 调用**（日志无 M4 请求）。
2. **manual 段2（补标，现在就能跑）**：接着跑 `match --mode manual --apply-labels '{"42":"101-25B31","18":"101-25C10"}'` → 确认：42/18 组 assignment 变 confirmed、去重 kept=[22] dropped=[18] 正确、`params.labels_source="interactive"`、**不落 `manual_sku.json`**（磁盘上无此文件）。
3. **段2 填回 cover_sec（match 侧，零 LLM，现在就能跑）**：`--apply-labels` 值用对象 `{"42":{"sku":"101-25B31","cover_sec":25.0}}` → 确认组记录 `cover_sec=25.0` 落盘。（`pick_frame` 抽帧、物理量兜底退役的验证在 `prompt-03-cover.md`，本 prompt 不验）
4. **非法 mode 报错停**：`mode=off`（或任意非法值）`raise HardFailure`，不静默短路（上轮已做，回归确认即可）。
5. **llm 档回归（等明天额度恢复再跑，不阻塞本轮交付）**：临时切 `mode=llm` 重跑，确认款号仍对（42→101-25B31、22/18→同款 101-25C10），且无匹配不再触发加密重跑。
6. **concat 帧率（零 LLM，现在就能验）**：续切重产一条素材（或直接 `concat_videos` 拼两段 VFR 片段）→ probe 确认 `fps=30.0`（标准 CFR，不再是 29.09 之类）；再提交 smartedit 确认不再报 `indeterminate`。已有转码版 `group42_素材_cfr30.mp4` 可作对照。

---

## 5. 交付

- 实现落在 `src/liveclip/steps/match.py`（候选帧 N 张 + `cover_sec` 落盘）+ `src/liveclip/concat.py`（帧率）+ 命令入口（`run_step.py` 或等效处）。`core/config.py` / `config.toml` **本轮不动**（mode 默认 manual 上轮已改；封面黑名单配置在 `prompt-03-cover.md`）。
- **不落 usage 到 `match_result.json` 之外的新文件**（上一轮踩过「只落 params 不落 usage」的坑）。
- commit 到 `release/V2.0`（feature 侧），message 语义化（如 `feat(match): 段1 候选帧改 N 张 + 段2 填回 cover_sec；fix(concat): 加 fps=30 规范化帧率`）。
- 完成后把「改动清单 + 验收结果 + 遗留问题」整理成报告交回来。
