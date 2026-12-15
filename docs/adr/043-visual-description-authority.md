# ADR-043 — 画面描述的权威来源：match `video_description` 取代 chat `color_and_style`

**状态**：accepted（2026-12-15）
**日期**：2026-12-15
**决策者**：用户（2026-12-15 定「按方向 1 推进」，注意 dry-run）
**关联**：[ADR-034](034-a2b-llm-granularity-and-contract.md)（决策 4：款号不进 LLM）、[ADR-037](037-lexicon-merge-and-config-externalization.md)（match mode manual/llm）、[ADR-038](038-llm-visual-one-shot.md)（match 三合一：款号+封面帧+画面语义）、[ADR-039](039-cover-copy-source-hashtags.md)（封面/文案数据源）、[RES-046](../research/046-e2e-rerun-memguard.md) §4.8（病根证据）
**影响范围**：`src/liveclip/cover.py`、`src/liveclip/copy.py`、`scripts/run_package.py`（三处消费方）；`color_and_style` 从「对外权威」降级为「内部对照证据」

---

## 背景

[RES-046](../research/046-e2e-rerun-memguard.md) §4.8 端到端真跑暴露：preselect 候选 5 款里 **3/5 的画面描述与实际不符**（张冠李戴）。根因是 `color_and_style`（画面描述）由 **chat 分析**（`kaipai chat`，喂视频、黑盒）在**段级（300–400s）尺度**上估「款时间窗」，把一段里多件衣服混进一个 style 记录 ⇒ 描述的是「另一个时刻的衣服」。

而 **match（款号视觉匹配）早已产出更可靠的画面描述，只是下游没接线**：

- match 的 `MatchResult.video_description`（prompt 定义：「画面语义：这件衣服是什么、颜色/面料/版型的客观描述」）**已经解析、已经落盘**进 `match_result.json`（ADR-038 决策 5 的「三合一」之一）。
- match 是**看帧**的（帧网格 → LLM 视觉识别），`video_description` 与画面严格对齐，不会张冠李戴。
- 但 cover / copy / subtitle 三处现在读的是 chat 的 `color_and_style`，**不读 match 的 `video_description`**。

`color_and_style` 的三个消费方（grep 全代码确认）：

| 消费方 | 用途 | 错位后果 |
|---|---|---|
| `cover.py` | 封面钩子「主播展示一条{fabric_term}，{color_and_style}」 | 封面文案描述与实际不符 |
| `copy.py` | 标题/描述「颜色与款式：{color_and_style}」 | 标题描述错 |
| `run_package.py` | 字幕 `"subtitle": color_and_style` | 字幕带错描述 |

三者撞的是 RES-008 的 X3（「AI 描述与实际商品不一致」）——发布前合规红线。

**关键澄清**：`color_and_style` 错**不会导致款号回绑错**——match 做的是「帧 vs 飞书图库」纯视觉匹配，不读 `color_and_style`。它污染的范围仅限上述三处**文本生成**。

## 决策

### 决策 1：画面描述的权威来源 = match 的 `video_description`

「这段画面里的衣服是什么颜色/款式」这个信息，**唯一权威来源 = match 的视觉识别**（`video_description`），不再由 chat 的 `color_and_style` 充当。

**核心原则**：画面描述的唯一可靠来源是「正在看帧的视觉识别」。没有视觉识别（manual 档）就不产出画面描述——**宁可缺位，不可张冠李戴**。

### 决策 2：三处消费方改接线（cover / copy / subtitle）

`cover.py`、`copy.py`、`run_package.py` 三处的「画面描述」字段，从读 `color_and_style` 改为读 `match_result.json` 的 `video_description`。

- 三处现在都是「有兜底」的（空值不崩、只是文案变贫瘠），改接线不引入崩溃风险。
- cover 的 `color_and_style` 来自 copy 透传（`run_cover.py` 读 `copy_item.color_and_style`），改时须沿 **copy → cover 透传链**一起改，不能只改 cover 一处。
- 需要建立 **match 的 group ↔ copy 的 style_index** 对应关系（这是接线关键）。`run_package.py` 已有「match 款号 → package style_code」回绑链（ADR-008 数据契约），copy 侧复用同一关联，**实现方式交 03 查现有回绑链后定**。

### 决策 3：`video_description` 为空时的兜底（manual 档 / 无匹配）

`video_description` 为空（manual 档 match 不跑视觉、或 match 判「若无匹配」未给画面语义）时：

- **不写 `color_and_style`**（它不可靠，不退回）。
- 三处**只写 ASR 可证实的**（`fabric_term` 面料术语 + 卖点词），颜色款式不强写。

**代价要认**：manual 档（日常生产档）下，标题/封面会失去「颜色款式」的具体性——从「深色落肩上衣」退回「香云纱上衣」。这是「宁缺毋滥」的必然代价。

### 决策 4：chat 的 `color_and_style` 字段本轮**保留不删**（降级为内部对照证据）

不删 chat 输出里的 `color_and_style` 字段，只改消费方。理由：

1. **改动最小、风险最低**——不碰 chat 的 prompt 模板（STD-006），不影响 `styles` 其他字段（时间窗 / `selling_point_dense_range` / `fabric_term`）的稳定性。
2. **留对照证据**——保留 `color_and_style` 能验证「`video_description` 是不是真比它准」。
3. **省 token 收益小**——`color_and_style` 是 output token，全场几十个 style 也就几百字，相比 input token（copy 单组 1469）可忽略。

删字段作为「省 token 优化」后续单独评估。

## supersede

无（新增决策）。但 [ADR-039](039-cover-copy-source-hashtags.md) 中「封面/文案数据源含 `color_and_style`」的角色被本 ADR 调整——三处消费方不再读它。

## 最可能错的地方

**match 的 `video_description` 粒度**：一个子片段（几十秒）内部若有多件衣服切换，match 的帧网格也可能混（但比 chat 整段 300s 一锅炖细得多，且 match 有「若无匹配」/低置信兜底）。需实测确认。

**「若无匹配」时 `video_description` 是否仍可靠输出**：match 的 prompt 里「视频中商品描述」和「若无匹配」是并列字段，解析也是独立的（`video_description` 与 `no_match` 分开取值），理论上「若无匹配」时仍可能给画面描述；但这是模型行为，**须实测**。若「若无匹配」时不给，则无匹配场景画面描述也缺位（落到决策 3 兜底）。

**manual 档 match 是否产出 `video_description`**：manual 档（ADR-037）零 LLM、款号人标注，match 的三合一（含画面语义）大概率不跑 ⇒ `video_description` 恒空 ⇒ 决策 3 兜底长期生效。03 实现前先查清 manual 档 match 的调用路径。

## 验证方式

- **dry-run 先行**：实现后先 `--dry-run` 预览（打印每个款「画面描述从 `video_description` 取，值是什么」），交人过目再真跑。
- **llm 档端到端**：重跑一场，对比「`video_description` 驱动」vs「`color_and_style` 驱动」的三处文案，画面描述准确率应显著提升（RES-046 §4.8 的 3/5 错位应收敛）。
- **manual 档 / 无匹配**：验证决策 3 兜底——三处只写 `fabric_term` + 卖点，不出现 `color_and_style`，不崩。

## 不在本 ADR 范围内

- 删 chat 的 `color_and_style` 输出字段（省 token 优化，后续单独评估）。
- manual 档「人在 match 关口补一句画面描述」增强（后续可选）。
- match 帧网格的粒度优化（本 ADR 只接线，不改 match 识别逻辑）。
