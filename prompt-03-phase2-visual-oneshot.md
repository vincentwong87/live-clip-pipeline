# prompt-03-phase2-visual-oneshot：选片后 LLM 视觉一次调用（款号 + 封面帧 + 画面语义）

> 派发对象：03（编码实现 + 真跑取证）
> 模型：Flash（执行任务）
> 状态：**已定案**（ADR-038 accepted，2026-12-13；六测证据见 RES-035）

---

## 0. 一句话目标

把「选片后」的款匹配从「物理量抽 6 帧、只出款号」改成「**1s 密集抽全片、LLM 自选帧、
一次调用三合一（款号含证据链 + 封面帧 + 画面语义）**」，并支持多色款并排候选、砍掉
「展示起点」。落点是 ADR-038 决策 1~5，**照做，不重新决策**。

---

## 1. 背景：六测锁死的根因（必须看懂再动手）

42 组（款号 101-25B31，红黑双色）连测六次，锁死三个根因，缺一个都会复错：

| # | 变量 | 结果 |
|---|---|---|
| ①~④ | 代码固定抽帧（物理量打分，抽在 18~28s 手持过渡段） | 全失败：误匹配 708-S8873 / 101-ZLC26818 |
| ⑤ | 图A 换成清晰黑图（黄金标准） | ✅ 命中 101-25B31（高置信度） |
| ⑥ | **LLM 从 33 帧自选 35~45s 帧** | ✅ 命中 101-25B31 |

三条根因：

1. **帧选择**：物理量（清晰度+稳定性）不懂「衣服此刻是否正面完整」，会抽到「清晰但没
   拍全商品」的过渡帧。LLM 自选帧能定位到「展示最充分」的帧。→ 决策 1
2. **抽帧密度**：2s 一帧漏掉「盘扣」这类小细节，42 组把盘扣误读成「纵向纽扣」→ 漏匹配；
   1s 一帧让 LLM 识别出盘扣。→ 决策 2
3. **证据链**：AB 对照（抽帧同为 1s），原 prompt 识别出盘扣但仍「矮子里拔将军」选错
   708-S8873；加「图A↔图B 特征逐一对应」证据链后命中 101-25B31。→ 决策 3

**另一条独立根因**：款图库一款一图，42 组展示黑色、图库只有红色，颜色把 LLM 带偏。
补黑图 + 红黑并排后黄金标准命中。→ 决策 4

完整证据链见 `docs/research/035-llm-visual-one-shot-validation.md`。

---

## 2. 已定决策（ADR-038，照做不重议）

| 决策 | 内容 |
|---|---|
| 1 | 帧选择改 **LLM 自选**（取代 ADR-009 决策 1/3 的物理量打分）。ADR-009 的核心判断「帧预筛是必需前置」仍成立，只是实现从本地打分换成 LLM 自选 |
| 2 | 抽帧密度 **1s**（2s 漏小细节） |
| 3 | 款匹配输出**证据链**：图A 特征 ↔ 图B 特征逐一对应，对不上必须降置信度或判无匹配，**禁止脑补特征** |
| 4 | 多色款**同款多色并排**成一个候选单元，一个编号 = 一个款号；prompt 声明「颜色是变体不是款差异」 |
| 5 | 一次调用**三合一**：款号（含证据链）+ 封面帧 + 画面语义；**砍「展示起点」**（42 组 1s/2s 抽帧差 29s，不稳定） |

---

## 3. 实现要求（改动清单 → 文件/函数）

### 3.1 帧选择：物理量抽帧 → 1s 密集抽帧 + LLM 自选（决策 1+2）

- 位置：`src/liveclip/steps/match.py` 的 `_pick_frames`（现第 139 行）
- 现状：`measure_frame_quality` + `select_frames` 抽 `top_n=frames_per_call(默认6)` 帧，
  做物理量预筛（清晰度+稳定性）。
- 改为：对输入视频按 **1s 间隔抽全片所有帧**，**不做物理量打分、不预筛**，全部拼进
  帧拼图交给 LLM，由 LLM 在 prompt 里自选 3~6 帧（`selected_frames` 字段）。
- 删除对 `frames_per_call=6` 物理量预筛的依赖（`FrameSelector`/`select_frames` 不再用于选帧）。
- 注意：抽全片帧数随素材时长线性涨（60s 素材 = 60 帧），拼图 cols/cell 按帧数自适应。

### 3.2 证据链 + 三合一 prompt（决策 3+5）

- 位置：`src/liveclip/match.py` 的 `MATCH_PROMPT`（现第 138 行）
- 改为三合一输出，输出 JSON 至少含：
  - `selected_frames`：LLM 自选的优帧帧号（F1=第0秒…）
  - `视频中商品描述`：画面语义描述
  - `cover_frame` + `cover_desc`：最适合当封面的帧号 + 理由
  - `候选编号` + `置信度` + `理由` + `若无匹配`：款匹配
- 款匹配的「理由」必须写**证据链**：图A 门襟扣型/领型/纹样 ↔ 图B 对应款的一一对应，
  对不上必须如实写并降置信度或判无匹配，**禁止脑补特征**。
- **不设「展示起点」字段**（砍掉，决策 5）。
- 封面帧额外钉一句「主体居中、主播仅在边缘或不入画」。
- 多色款声明「颜色是变体不是款差异」。

### 3.3 多色并排候选（决策 4）

- 位置：`src/liveclip/match.py` 的 `build_candidate_pages`（现第 196 行）+ 图库 index 结构
- 现状：`data/cache/feishu_img/index.json` 一款一图（`file` 单字段），`_candidates`
  （steps/match.py 第 212 行）逐条 `(sku, 单图路径)`。
- 改为：一款可存多张图（多色）。同款多图在候选拼图里**并排成一个候选单元**，
  一个编号 = 一个款号。
- 实例已就位：`data/cache/feishu_img/101-25B31.jpg`（红）+ `101-25B31_black.jpg`（黑），
  已并排图 `data/cache/feishu_img/101-25B31_combined.jpg`（可参考，正式实现要改 index 结构，
  不硬编码这个文件）。
- index 结构兼容：单图款照旧，多图款存图列表。

### 3.4 封面帧衔接（决策 5）

- 位置：`src/liveclip/cover.py` 的 `pick_frame`（现第 207 行）
- 现状：`measure_frame_quality` + `select_frames(top_n=1)` 挑「清晰度+稳定性」最高的 1 帧。
- 改为：封面选帧复用 match 三合一产出的 LLM `cover_frame` 帧号 → 反推秒 → 抽那一帧当封面。
  物理量 `pick_frame` 不再做「语义选帧」，最多保留为「LLM 封面帧缺失时的兜底」。

### 3.5 解析与归属（决策 5 配套）

- 位置：`src/liveclip/match.py` 的 `parse_match_response`（现第 425 行）
- 扩展解析三合一输出：款号归属逻辑沿用现有 `Confirmed`/`NeedsConfirm` 代数类型不变，
  新增解析 `cover_frame`（帧号 → 秒）与 `视频中商品描述`。
- 封面帧帧号 → 秒 的映射由代码算（帧号 F_n → 第 n-1 秒），**不由 LLM 报秒**。

---

## 4. 架构衔接点（02 已定，不要另做判断）

1. **输入从 segment 换成组素材**：match 步骤的输入从 `plan.json` 的 segment，改成
   「选片后的 Top N 组」——组号 = `quality_score.json` 的 `group_id`（口径同 subcopy 的
   `only_styles`，见 `src/liveclip/steps/subcopy.py` 第 127 行注释），视频 =
   `data/recut/<session>/group{id}_素材.mp4`（精剪后的组素材，**不是全场 raw**）。
   Top N 加 config 字段（建议 `steps.match.top_n`，默认 7，给同款剔除留缓冲）。
2. **同款去重后置**：三合一跑完，同款（同款号）只留打分最高那个，其余从候选剔除。
   这是「款号前置」的用途，不是新增打分维度。
3. **无匹配分两路**（ADR-038「最可能错的地方」第 2 条）：「无匹配」可能是「库内漏匹配」
   或「真库外」。低置信度 + 无匹配 → 触发一次 1s 加密抽帧重跑；仍无匹配才归「库外」，
   款号字段标「待确认」交人工。**漏匹配（款号空）安全，误匹配（写错款号）危险，宁可偏保守。**

---

## 5. 边界（硬约束）

- **只写实现，不写测试**（测试是 04/05 的活）。真跑取证时，跑通即可，不补断言。
- 在 **release/V2.0** 分支 commit/push，**不碰 main**。
- **不改 ADR-038 已定稿的决策**，实现中发现与决策冲突的问题，回来报，不自己改方案。
- 遵守 `match.py` 头注释的硬约束：
  - `max_completion_tokens` ≥ 8000（`max_tokens` 已弃用）；
  - 不传 `temperature`（M4 固定 1，传值静默失效）；
  - `reasoning_effort=low`（降耗主杠杆）；
  - 禁传字段（款号/价格/成本/销量/利润/账号/供应商）用 `sanitize_for_llm` 挡在 prompt 外，
    拦截点在代码里，不在提示词里。
- **成本边界**：真跑取证时，三合一调用走 MiniMax（约 18k token/次 ≈ ¥0.09，订阅内），
  可跑；**封面出图走开拍 15 豆/次**，真跑验证到「封面帧帧号正确」即可，**不真出封面图**，
  出图留给正式出片环节。

---

## 6. 验收标准

真跑以下三个 case，全部满足才算完成：

1. **`group42_素材.mp4`**：款号命中 **101-25B31**，理由里含「图A↔图B 门襟扣型/领型对应」
   的证据链；`cover_frame` 落到一个帧号（可反推秒）；`视频中商品描述` 有内容；**无**
   「展示起点」字段。
2. **`group22_素材.mp4` 与 `group18_素材.mp4`**：各自款号都判到**同一款 101-25C10**
   （同款交叉验证，款号前置的依据）。
3. **候选拼图**：101-25B31 在候选里呈现**红黑并排**成一个单元（多色款生效）。

---

## 7. 现有代码位置索引（省你找的时间）

| 对象 | 文件/行 |
|---|---|
| 匹配主链路 | `src/liveclip/match.py` |
| `MATCH_PROMPT` | `src/liveclip/match.py:138` |
| `build_candidate_pages` | `src/liveclip/match.py:196` |
| `parse_match_response` | `src/liveclip/match.py:425` |
| `match_frames`（一次调用入口） | `src/liveclip/match.py:707` |
| match 步骤入口 `run` | `src/liveclip/steps/match.py:30` |
| `_pick_frames`（要改的抽帧） | `src/liveclip/steps/match.py:139` |
| `_candidates`（读图库） | `src/liveclip/steps/match.py:212` |
| 封面选帧 `pick_frame` | `src/liveclip/cover.py:207` |
| `MatchConfig` | `src/liveclip/core/config.py:749` |
| match 配置 | `config.toml` `[steps.match]`（第 367 行） |
| 打分产物（选片输入） | `data/recut/<session>/scoring/quality_score.json` |
| 组素材（视频输入） | `data/recut/<session>/group{id}_素材.mp4` |
| 双色实例 | `data/cache/feishu_img/101-25B31{,_black,_combined}.jpg` |
