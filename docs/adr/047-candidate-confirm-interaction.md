# ADR-047 — 候选→确认的交互形态（apply CLI 为唯一真源，不绑定驱动方式）

**状态**：accepted
**日期**：2026-12-17
**关联**：spec 003 §4.1（术语闭环）｜[ADR-046](046-asset-ledger-audit-trail.md)（台账底座，本 ADR 修正其决策 2 措辞）｜[ADR-044](044-main-pipeline-recut-line.md) 决策 4（match manual 档「清单 + 回填」先例）｜[ADR-008](008-data-contract.md)（账本 append-only 先例）

## 背景

ADR-046 定了台账底座（`data/assets/ledger.jsonl` + `apply` 命令唯一写入口），但把「候选→确认」的**人机交互形态**留作独立 ADR。这里要定的是：系统提出候选后，**人怎么确认 / 拒绝 / 修改**，用什么载体、什么入口。

现状有两个先例可供复用，但语义不同、不能直接套：

| 先例 | 做法 | 与资产闭环的差异 |
|---|---|---|
| match manual 档（ADR-044 决策 4） | 段1 出 `manual_pending.json` 清单，段2 `--apply-labels` 参数回填（CLI 参数、人可直接传；项目当前由对话层代传） | match 是**场级内聚**（款号标注，一场一次）；资产是**全局跨场**（规则变更，累积生效） |
| scoring 未命中词（RES-048 §8） | 落 `unmatched_words.json`，**无消费方** | 这正是闭环的「收集」产物，缺的是「候选 → 确认」后半段 |

## 决策

### 1. 确认的执行载体 = `apply` CLI，不绑定任何驱动方式

`apply` 是**完整、可独立执行的 CLI**：人在终端直接敲 `apply confirm <id>` / `apply reject <id>` / `apply edit <id> --word=X` 即可完成确认，**不依赖任何 AI 对话界面**。候选清单 `candidates.json` 是稳定、自解释的格式（字段齐全、`candidate_id` 可直接引用），**人和机器都能读**。

**设计不假设「对话层 AI 作为执行载体」** —— 「AI 读清单 → 问人 → 代敲 apply」只是**一种可选的驱动方式**，等价于人自己手敲；管道在没有任何 AI 界面的环境下照常可确认、可生效。match manual 档的实质也是这个：`--apply-labels` 本质是 CLI 参数、人可直接传，项目当前「由对话层代传」只是使用习惯，不是设计形态。

**取代 ADR-046 决策 2 的「人编辑后回填」措辞** —— 手编 JSON 无校验、易错；`apply` CLI 逐条校验（asset_type 白名单 + 指纹回查）更稳，且与「谁驱动」无关。ADR-046 决策 2 其余部分（落点 / JSONL）不变。

### 2. `candidate_id` 人类可引用 + `apply list` 渲染清单

`candidate_id` 不能只有机器哈希（如 `term:9f2a…`），否则人直接敲 apply 无从下手。collector 生成时附**短序号**（候选清单内 `1, 2, 3…`），apply 同时支持**按序号**与**按内容**（`--word=四锦角踝`）两种引用。`apply list` 子命令把候选清单渲染成人类可读的表格/文本（序号、词、建议动作、依据摘要），纯 CLI 环境也能先看后敲。

### 3. 唯一写入口 `apply` 命令，三态对应三种子操作

| 人的动作 | `apply` 子操作 | 台账记录 | 本体 |
|---|---|---|---|
| 确认 | `confirm <candidate_id>` | 「生效」 | 原子改本体（STD-005 加行 / cover.py 改常量 / config.toml 改值） |
| 拒绝 | `reject <candidate_id>` | 「拒绝」 | 不动 |
| 修改后生效 | `edit <candidate_id> --<field>=<value>` | 「生效（经修改）」 | 原子改本体（用修改后的值） |

`apply` 是**唯一写入口**（继承 ADR-046 决策 4）：绕过它直接改 STD-005 / cover.py / config.toml = 台账与本体脱节，视为违规。

### 4. 候选清单 schema（含建议动作与依据）

```json
[
  {
    "candidate_id": "<asset_type>:<fingerprint>",
    "asset_type": "term | asr_mapping | selling_class | category_field | expression",
    "fingerprint": "归一化内容指纹",
    "word": "候选词 / 字段名 / 句式",
    "action": "建议动作（新增 / 错词映射 / 合并到已有词 / 改归类 / 忽略）",
    "evidence": "依据（原文位置、出现次数、知识库出处；无依据标「待查」）",
    "source": "来源（session / 步骤 / 出现次数）",
    "status": "pending"
  }
]
```

**`asset_type` 枚举在此定死**（候选 schema 依赖它），其中 **`selling_class`（卖点分类）显式列为一类** —— 卖点词表是 STD-005 的「卖点分类」列，它的迭代（漏词收集、归强子类候选）与「术语纠错」是**两个子循环**，机制不同（错词有对错、卖点分类有模糊性），必须分开点名，不并进 `term`。

`action` / `evidence` 的**生成逻辑**（纯规则 vs LLM 辅助）不在此 ADR，交「各资产类型的候选生成规则」后续 ADR（ADR-046 末尾已预告）。

### 5. 不重复推荐 + 可恢复：靠台账指纹去重

- 候选被 `confirm` / `reject` 后，其 `(asset_type, fingerprint)` 记入台账，**collector 下次收集时跳过已处理指纹**（不重复推荐）。
- `reject` 是「已处理」状态，**不是删除**：对已 reject 的候选再次 `confirm` = 恢复（重新生效）。恢复是显式动作，不做「自动撤销拒绝」。

### 6. 生效时机 = 读本体自然生效，无「生效开关」

`apply confirm` 原子改本体后，**下一场运行时读本体即自然生效**（STD-005 读新行、cover.py 读新常量）。**不引入「待生效」状态或开关** —— 加开关意味着「改了本体但没启用」的中间态，徒增复杂度且容易「改了忘了开」。

### 7. 新增 collector 步骤：把散落的候选聚合成清单

每场收尾新增一个 **collector**（纯本地、零 LLM）步骤，把散在各步骤的收集产物聚合到 `data/assets/candidates/<session>/candidates.json`，并对台账指纹去重、补 `candidate_id`。首期聚合源 = `scoring/unmatched_words.json`（未命中词）；后续各能力包（包 B 品类异常、包 C 表达候选）往同一清单追加。

## 备选与否决理由

| 方案 | 否决理由 |
|---|---|
| 人手编 `candidates.json` 回填（ADR-046 原措辞） | 手编 JSON 无校验、易错；apply CLI 逐条校验（asset_type 白名单 + 指纹回查）更稳，且与「谁驱动」无关 |
| 复用 match 的 `--apply-labels` | 语义错位（款号标注 vs 规则变更）；match 是场级内聚、资产是全局跨场，入口应独立 |
| 每类资产各写一个 apply（term_apply / expr_apply…） | 重复造轮子；统一 apply + `asset_type` 参数即可，台账 schema 也统一 |
| 加「待生效」开关 | 「改了本体没启用」的中间态，容易忘了开；读本体自然生效最简单 |

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| 新增 collector 步骤 + apply 命令 | 两个新入口 | collector 零 LLM；apply 沿用 match 先例，成本低 |
| 人工确认动作 | 每场收尾需人对候选逐条拍板（无论谁驱动） | 清单聚合后批量确认；apply 支持一次传多条（id 列表） |
| asset_type 枚举要维护 | 新增资产类型需登记 | 值域在 config 常量定死，非法值 apply 报错 |

## 最可能错的地方

- **人引用错候选（序号/词面撞车）→ apply 改错本体**：candidate_id 带 `asset_type`，apply 执行前校验「asset_type ∈ 白名单 + 指纹回查台账存在该候选」，并对「将改哪个本体、加什么内容」**回显确认**后才落盘。发现方式：S-2 抽检误报率。
- **reject 后误恢复**：`confirm` 对已 reject 候选 = 恢复，需二次确认（apply 提示「该候选曾被拒绝」）。发现方式：台账 audit 链。
- **collector 漏收集某类候选**：靠 S-5 盘点清单核对「有哪些收集产物」是否全被 collector 覆盖。

## 验证方式

- S-2：抽检候选正确率 + 确认/拒绝动作计数，台账「生效/拒绝」记录与本体 git diff 对得上（同 ADR-046 门禁）。
- 恢复：对 1 个 reject 候选执行 `confirm`，确认台账出现「恢复」链、本体恢复该候选内容。
- 纯 CLI 闭环：在无任何 AI 界面的终端，用 `apply list` 看清单 → `apply confirm <序号>` 完成一次确认，验证候选→生效全程不依赖对话层。

## 不在本 ADR 范围内

- 各资产类型的候选生成规则（`action` / `evidence` 怎么判、要不要 LLM）—— 后续 ADR。
- 账号配置结构（`[accounts.<name>]`）—— 独立 ADR。
- 盘点分工（哪些 asset_type 进自动迭代 / 仅收集 / 保持人工）—— 独立 ADR。
- dense 风格切分与核心句判定 —— 取证后独立 ADR。
