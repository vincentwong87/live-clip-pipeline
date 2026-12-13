# 交接提示词 —— match 环节「款号两模式」改造

> **交接目标**：把 `match` 环节的「款号来源」从「LLM 唯一路径」改成两档可切，**取消 `off` 档**。
> **依据**：ADR-038 决策 6（款号两模式 manual/llm）。改代码前先读 `docs/adr/038-llm-visual-one-shot.md` 决策 6。
> **当前分支**：`release/V2.0`，HEAD = `8e7a443`。**只在本分支 feature 上 commit，不碰 main、不 merge、不 tag。**

---

## 0. 先读这几份（换模型后必须重新对齐上下文）

你（03）是从 MiniMax 模型换到积分制模型接手的，**看不到之前的对话**，所以先按顺序读，把「之前做到哪」对齐：

1. `docs/adr/038-llm-visual-one-shot.md` —— 三合一视觉匹配的权威决策（决策 1~5 是现状，决策 6 是本次要实现的）。
2. `docs/research/036-s32-visual-oneshot-implementation.md` —— 上一轮 03 的实现报告 + 四组对照实验 + 真跑验收。
3. `data/recut/s25/match/match_result.json` —— 已验收的结果样例（字段结构参照它）。

**为什么换模型不影响之前的成果（关键，别误判）**：

- 代码里 `call_llm` 调的模型是**运行时配置**，写死在 `config.toml` 的 `[steps.match] model = "MiniMax-M4"`，凭据读 `~/.workbuddy/models.json`。
- 你（03）**会话用哪个模型**，只决定「你写代码时烧谁的 token 额度」，跟代码运行时调哪个模型**完全无关**。
- ⇒ 换模型**不改变任何代码行为**，之前的验收结果（42→101-25B31、22/18→同款 101-25C10）**依然有效，不需要重测款号精度**。你的改动不涉及 `call_llm` 的模型选择逻辑。

---

## 1. 两个 mode 的精确语义（本次唯一要实现的决策）

**先认清定位，别搞反主次**：2.0 的核心是「通过各种方法提升成片质量」，**LLM match（llm 档的三合一识别）是其中相对核心的功能、核心资产**，不是要被取代的东西。`manual` 档不是来「替换 llm」的，它的定位是——**开发期省额度的日常默认档**：一旦 llm match 跑通，日常开发就把 `mode` 切 `manual`（零 LLM、不烧 MiniMax 额度）去推进其他环节（出片/封面/精剪等），**只在需要调试 LLM match 本身时，才等额度恢复切回 `llm`**。

`match.mode` 从 `off/llm` 收敛为两档。**默认 `manual`，取消 `off`。**

| mode | 款号来源 | LLM 调用 | 同款去重 | 封面帧 | 画面语义 |
|---|---|---|---|---|---|
| **manual**（新增，默认） | 人送开拍前标注 | **零** | ✅ 按人工款号 | 物理量兜底 | 无 |
| **llm**（保留） | LLM 识别 | M4 × TopN | ✅ 按 LLM 款号 | LLM 选帧 | 有 |

**为什么取消 `off`**（ADR-038 决策 6）：款号在当前流程里**必填**（同款去重 / 选片新鲜度调权 / 发布回填账本三处都依赖），「款号为空」是非法状态；`off` 想解决的「不烧 LLM」已被 `manual` 档接管（manual = 零 LLM + 款号必填）。所以 `off` 没业务意义，删。

**`embedding` 档**：保留占位（ADR-005 未来兜底路线），继续 `raise HardFailure`（未实现）。

### 1.1 `manual` 档（新增，日常默认档）

- **不调 LLM、不抽帧、不建候选图库、不拼图**——零 token、零 M4。
- 读人工标注文件（送开拍前由人填好）：`data/recut/<session>/match/manual_sku.json`，格式 `{"group42": "101-25B31", "group18": "101-25C10", ...}`（组号 → 款号）。
- 对 `_select_groups` 选出的 Top N 组逐个：
  - 文件里有该组 → 落 `assignment.status = "confirmed"` + 该 sku；
  - 文件里没有 → 落 `assignment.status = "manual_pending"`（款号空，等人工补，**不阻塞**）。
- **同款去重 `_dedup_by_sku` 原样复用**：它只对 `status == "confirmed"` 去重，`manual_pending` 自动被跳过，逻辑不变、无需改。
- **封面帧**：落盘记录里 `cover_frame = null`（其余 cover 字段也留空）。下游 `cover.py:pick_frame` 拿到 `cover_frame=None` 会**自动走物理量兜底**（清晰度+稳定性），**无需改 cover.py**。
- **画面语义**：`video_description` 留空。

### 1.2 `llm` 档（保留，只改一处）

- 决策 1~5（LLM 自选帧、1s 抽帧、证据链、16 格/页+460px、三合一）**全部原样保留，一行不删**。
- **唯一变化**：**「无匹配 → 加密抽帧重跑」这个自动重试砍掉**。改为：无匹配 / 低置信（`NeedsConfirm`）→ **直接落「待确认」交人工**，不再自动加密重跑第二次。
  - 现状代码：`steps/match.py` 第 168~185 行的 `if result.no_match and cfg.retry_on_no_match: ... 加密重跑 ...` 整块删除。
  - 理由：失败反正交人工，重跑还是 LLM 猜、猜错还是错，且多烧一次 M4（7 次变 14 次）。「库内漏匹配 vs 真库外」的区分交人一眼判断，不靠 LLM 自己重跑。
  - `retry_on_no_match` / `retry_frame_interval` 两个配置字段**保留但废弃**（默认 `false`/不动），注释标注「已废弃：llm 失败统一交人工，不再自动重跑」——别删字段，删了会让旧 config.toml 报未知字段（参照 `frames_per_call` 的处理方式）。

---

## 2. 改动范围（文件级，按顺序）

### 2.1 `src/liveclip/core/config.py` —— `MatchConfig`

- `mode: str = "llm"` → `mode: str = "manual"`（默认改 manual）。
- `mode` 的 docstring 从「off / llm / embedding」改成「**manual / llm / embedding**」并写清两档语义（`off` 已取消）。
- `retry_on_no_match: bool = True` → `False`，docstring 标「已废弃」。

### 2.2 `config.toml` —— `[steps.match]`

- `mode = "llm"` → `mode = "manual"`，上方注释重写成两档语义（manual 默认 / llm 可切）。
- `retry_on_no_match = true` → `false`，注释标「已废弃」。

### 2.3 `src/liveclip/steps/match.py` —— `run()`

- **删掉 `mode == "off"` 分支**（第 67~73 行）。
- 加 `mode == "manual"` 分支（放在 `embedding` 分支之后）：
  - 读打分产物 → `_select_groups` 选 Top N（**复用**）；
  - 读 `manual_sku.json`（不存在 → 全部落 `manual_pending`，不报错不阻塞）；
  - 循环组 → 按标注落 `confirmed` / `manual_pending` → 组 record；
  - `_dedup_by_sku` 复用 → `_write_result` 落盘；
  - **全程不碰 `_extract_frames` / `build_candidate_pages` / `_match_one`**。
- **非法 `mode` 值**（含已被取消的 `off`）→ `raise HardFailure` 报错停，**不要静默短路**。
- `llm` 分支：删掉第 168~185 行的「无匹配→加密重跑」块，无匹配直接走现有 `_to_record` 的「待确认」落盘路径。

### 2.4 落盘字段（`_to_record` / `_write_result`）

- `match_result.json` 里 `params` 增加 `mode` 字段（`cfg.mode`），便于事后核对某次跑的是哪一档。
- `manual` 档的 `assignment.status` 用 `"confirmed"` / `"manual_pending"` 两种；`cover_frame`/`cover_sec`/`cover_desc`/`selected_frames`/`video_description` 全部空。

---

## 3. 红线（改的时候别碰）

1. **`src/liveclip/match.py` 里的核心函数一行不删**：`match_frames`、`parse_visual_response`、`parse_match_response`、`build_candidate_pages`、`build_frame_grid`、`_as_bool`、`frame_no_to_sec`、证据链 prompt、16 格/页 + 460px 常量。这些是上一轮真跑验收过的，改坏会回退款号精度。
2. **不碰测试**：单测是 04 的活。你只写实现，不写/不改 `tests/`。若改实现导致既有测试红，**不要自己改断言**，整理成 proposal 交回来。
3. **不碰 `cover.py`**：`pick_frame` 已支持「`cover_frame=None` 走物理量兜底」，manual 档靠它，无需改。
4. **数据外传红线不变**：`manual_sku.json` 里是款号（禁传字段），**只本地读写，绝不出现在任何发给模型的文本里**。

---

## 4. 验收标准（改完自查）

**验收两段，注意节奏**：llm 档是相对核心、改的是「砍重跑」这一处，要确认核心识别逻辑没被破坏（要烧 M4，等明天额度恢复再跑）；manual 档是新增、零 LLM，现在就能验。

1. **manual 档（新增，零 LLM，现在就能跑）**：手工造一个 `manual_sku.json`（含 2 组标注 + 留 1 组不标），跑 `match`，确认：标注组落 `confirmed`、未标注组落 `manual_pending`、同款去重只对 confirmed 生效、`cover_frame` 全 null、**零 LLM 调用**（看日志无 M4 请求、不烧任何额度）。
2. **非法 mode 报错停**：`mode=off`（或任意非法值）确认 `raise HardFailure`，不再静默短路。
3. **llm 档（等明天额度恢复再跑）**：把 `mode` 临时切回 `llm`，用现有素材重跑，确认款号结果与之前验收一致（42→101-25B31、22/18→同款 101-25C10），且**无匹配时不再触发加密重跑**（日志里没有第二次 `_extract_frames` 0.5s 调用）。

---

## 5. 交付

- 实现落在 `src/liveclip/`（`steps/match.py`、`core/config.py`）+ `config.toml`。
- **不落 usage 到 `match_result.json` 之外的新文件**（上一轮踩过「只落 params 不落 usage」的坑，注意别重犯）。
- commit 到 `release/V2.0`（feature 侧），message 语义化（如 `feat(match): 款号两模式 manual/llm，取消 off，manual 默认`）。
- 完成后把「改动清单 + 验收结果 + 遗留问题」整理成一份报告交回来。
