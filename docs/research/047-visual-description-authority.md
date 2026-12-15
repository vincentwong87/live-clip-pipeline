# RES-047 — ADR-043 落地：画面描述权威来源切换（match `video_description`）

**日期**：2026-12-15
**执行**：03（Flash）
**决策依据**：[ADR-043](../adr/043-visual-description-authority.md)
**关联**：[RES-046](046-e2e-rerun-memguard.md) §4.8（病根证据）、[ADR-038](../adr/038-llm-visual-one-shot.md)（match 三合一）、[ADR-039](../adr/039-cover-copy-source-hashtags.md)（封面/文案数据源）

---

## §1 背景（一句话）

RES-046 §4.8 端到端真跑发现 preselect 5 候选里 **3/5 的画面描述与实际画面对不上**（张冠李戴）。根因：`color_and_style` 由 chat 在**段级（300–400s）**尺度估款时间窗，把多件衣服混进一个 style ⇒ 描述的是「另一个时刻的衣服」。

而 match 的 `video_description` **早已产出**（ADR-038 决策 5 的三合一之一）、**看帧**、与画面严格对齐 —— **只是下游没接线**。

本轮把三处消费方的画面描述来源从 `color_and_style` 换成 `video_description`。

---

## §2 查证：两个必须先查清的点（prompt 指定）

### 2.1 manual 档 match 是否产出 `video_description`？

**❌ 不产出 —— 恒为空串。**

证据（`src/liveclip/steps/match.py:490`，manual 档的 `_to_manual_record`）：

```python
"video_description": "",
```

manual 档**零 LLM**（ADR-038 决策 6）⇒ 三合一（含画面语义）不跑 ⇒ `video_description` 恒为 `""`。

⇒ **决策 3 的兜底在 manual 档（日常生产档）下 100% 生效**。ADR-043 已认这个代价（「从『深色落肩上衣』退回『香云纱上衣』」）。

### 2.2 match 判「若无匹配」时 `video_description` 是否仍输出？

**代码层面：两个字段独立解析**（`match.py:752` vs `:757`）：

```python
video_description=str(payload.get("视频中商品描述", "") or "").strip(),   # L752
...
no_match=_as_bool(payload.get("若无匹配", False)),                       # L757
```

⇒ **解析上互不影响** —— 库外组**可以**带画面语义。

**但模型行为未实测** —— MATCH_PROMPT 里两者是**并列字段**，样例 JSON 里 `视频中商品描述` 与 `若无匹配` 同为空串 ⇒ **模型在判无匹配时是否仍会填画面语义，prompt 没有约束**。

⇒ **⚠️ 结论只到「代码允许」这一层，「模型是否会给」需 llm 档真跑实测**。落进台账 T58 的「须实测确认」。

### 2.3 查证中发现的两个额外事实（影响实现方式）

| 事实 | 证据 | 影响 |
|---|---|---|
| **`copy.json`（两版）都没有 `color_and_style` 字段** | `CopyItem.to_dict`（copy.py:254）/ `StyleCopy.to_dict`（copy.py:2020）都不含它 | ⇒ `run_cover.py` 的 `copy_item.get("color_and_style", "")` **恒为空串** ⇒ **封面的画面描述一直是空的** —— 本次才补上真来源 |
| **主链路 `run_batch` 里没有 match 步** | `run_batch.py:75-90` 的步骤常量表无 match；`STEPS` 有 `match` 但编排层没排 | ⇒ 主链路 `video_description` **恒空** ⇒ 决策 3 兜底 100% 生效（直到 match 进主链路） |

---

## §3 实现

### 3.1 新增共享模块 `src/liveclip/core/visual_description.py`

ADR-043 决策 1 的**唯一落地入口**（三处消费方都从这里取，不再各读各的）：

| 函数 | 作用 |
|---|---|
| `load_visual_descriptions(path)` | 读 `match_result.json` → `{group_id: VisualDescription}`；**文件不存在 ⇒ 空 dict**（不是错误） |
| `load_group_ranges(recut_dir)` | 读打分产物 `quality_score.json` → `{group_id: (start, end)}`（**组号↔时间区间的权威来源**） |
| `resolve_by_index(desc, style_index)` | **按组号**取（2.0 链路） |
| `resolve_by_time(desc, ranges, start, end)` | **按时间区间重叠**取（1.0 链路）；多个组重叠 ⇒ 取**重叠最长**的（确定性，不猜） |

### 3.2 ⚠️ 对齐口径分两套（关键设计）

**为什么必须分两套** —— 两套链路的款序号**不同源**：

| 链路 | 款序号来源 | match 的 `group_id` 来源 | 对齐方式 |
|---|---|---|---|
| **2.0 组级**（`subcopy` / `--recut-session`） | `style_index`（`group_dense_units_into_adjacent_groups` 分配，**从 1 开始**） | 打分产物 `quality_score.json` 的 `group_id` | **按组号直接取** —— `subcopy.py:239` 注释已确认「`style_index` **==** 打分 `quality_score.json` 的 `group_id`（`probe_scoring.py` 已确认）⇒ 直接匹配，**不重排、不转 0-based**」 |
| **1.0 预选**（`copy` / `preselect`） | `analysis.json` 的款序号（**chat 分析产出**） | 同上（选片打分） | **按时间区间重叠取** —— 两套编号不是同一套，按序号对齐就是张冠李戴（正是本 ADR 要根治的病） |

### 3.3 三处消费方的改动

| 文件 | 改前 | 改后 |
|---|---|---|
| `src/liveclip/copy.py` | `StyleCopyInput.color_and_style`；prompt 写「颜色与款式：{color_and_style or '（分析未给出描述）'}」 | 字段改名 `visual_description`；prompt **有值才写**「画面描述：X」，**空则整行不写**（决策 3 兜底，不写误导性占位） |
| `src/liveclip/cover.py` + `scripts/run_cover.py` | `build_cover_prompt(color_and_style=...)`；模板 `主播展示一条{fabric_term}，{color_and_style}。` | `build_cover_prompt(visual_description=...)`；模板 `主播展示一条{fabric_term}{visual_description}。`（**描述块为空 ⇒ 连逗号都不写**） |
| `scripts/run_package.py` | `subtitle = color_and_style`（两处） | `subtitle = video_description`（经 `_attach_visual_descriptions` + `_apply_visual_description_as_subtitle`） |

**copy → cover 透传链**（prompt 实现要点 2）：`run_cover.py` 的 `copy_item.get("color_and_style")` **本来就恒空**（copy.json 没这字段）⇒ 本次不是「改透传」，而是**新增来源**：`_load_visual_descriptions()` 读 match → `_visual_description_for()` 按组号/时间取 → 塞进 `style["visual_description"]` → `build_cover_prompt(visual_description=...)`。

### 3.4 兜底（决策 3）—— 绝不退回

三处空值行为：

| 处 | 空时的行为 |
|---|---|
| copy prompt | **不写**「画面描述」行（只写「面料：X」+ 卖点） |
| cover prompt | **不写**画面描述段（`主播展示一条香云纱。`） |
| 字幕 | **留空**（不烧「（未识别）」之类占位） |

⚠️ `build_cover_prompt` 保留了 `color_and_style` 形参（**默认空**），但**调用方一律不传** —— 只在显式传入且 `visual_description` 为空时才用（兼容旧调用）。`run_cover.py` 的调用点已改为只传 `visual_description`。

### 3.5 dry-run 预览（ADR-043 验证方式）

三处都打印：

```
款 12 ｜ 画面描述来源 = video_description，值 = 红色竹叶印花中式上衣，黑袖口盘扣立领
款 15 ｜ video_description 空 → 降级为只写 fabric_term + 卖点（面料：扎染）
```

---

## §4 实测（真场次 `7716544547778398996`）

### 4.1 copy dry-run（**无 match 结果 ⇒ 全降级**）

```
款  8 ｜ video_description 空 → 降级为只写 fabric_term + 卖点（面料：宋锦）
款 12 ｜ video_description 空 → 降级为只写 fabric_term + 卖点（面料：香云纱）
...
[warning] 画面描述来源 = match video_description（**无 match 结果 ⇒ 降级为只写面料+卖点**）
```

⇒ **兜底生效，不崩** ✅

### 4.2 造 match 结果后（**验证按时间区间对齐**）

造 5 个组，组区间 = preselect 的 5 个款区间：

```
款  8 ｜ 画面描述来源 = video_description，值 = 黑底仙鹤螺钿马面裙，蓝白海浪下摆
款 12 ｜ 画面描述来源 = video_description，值 = 红色竹叶印花中式上衣，黑袖口盘扣立领
款 14 ｜ 画面描述来源 = video_description，值 = 粉紫菱形几何印花套装
款 15 ｜ video_description 空 → 降级为只写 fabric_term + 卖点（面料：扎染）
款 16 ｜ 画面描述来源 = video_description，值 = 藕粉色提花上衣配紫色马面裙
```

⇒ **5 款全部按时间区间正确对齐**（款 12 ↔ 红色印花上衣、款 8 ↔ 马面裙、款 15 库外组正确降级）✅

### 4.3 run_package / run_cover dry-run

```
═══ 画面描述预览（ADR-043 · 权威来源 = match video_description）═══
  款 12 ｜ 画面描述来源 = video_description，值 = 红色竹叶印花中式上衣，黑袖口盘扣立领
  ...
【视频内容】主播展示一条香云纱，红色竹叶印花中式上衣，黑袖口盘扣。   ← 有描述
【视频内容】主播展示一条香云纱。                                     ← 空时降级
```

⇒ 封面 prompt **不再带 `color_and_style`** ✅

### 4.4 清理

测试数据（`data/recut/7716544547778398996/`）已用 `remove_tree` 清掉；红线校验 `data/ledger/upload.json` / `data/live_list.json` **shasum OK**。

---

## §5 验收核对

| 验收标准 | 结果 |
|---|---|
| 三处消费方改读 `video_description` | ✅ copy / cover+run_cover / run_package |
| `color_and_style` 不再出现在 cover/copy/subtitle 的**对外文案**里 | ✅ 全仓 grep 确认 —— 只剩 `preselect.py` 的**内部人工审阅清单**打印（对照证据，符合决策 4） |
| `video_description` 空时降级为只写 `fabric_term` + 卖点，不崩 | ✅ 三处都验过 |
| dry-run 预览能清晰展示每款取到的画面描述 | ✅ 三处都有 |

---

## §6 单测清单（**交 04**）

⚠️ **03 不写测试**（项目分工硬约束）。

| # | 用例 | 断言 |
|---|---|---|
| 1 | `load_visual_descriptions` 文件不存在 | 返回 `{}`，**不抛异常** |
| 2 | `load_visual_descriptions` JSON 损坏 | 返回 `{}`，不抛 |
| 3 | `load_visual_descriptions` 根节点不是 dict | 返回 `{}` |
| 4 | 组记录缺 `group_id` | 跳过该条，不崩 |
| 5 | `group_id` 非数字 | 跳过，不崩 |
| 6 | `video_description` 为 `None` | 归一成 `""`（`usable` 为 False） |
| 7 | `assignment` 不是 dict / status 不是 confirmed | `sku` 为空，不崩 |
| 8 | `load_group_ranges` 文件不存在 / `group_range` 长度 < 2 | 跳过该组 |
| 9 | `resolve_by_index` 取不存在的组号 | 返回 `""` |
| 10 | `resolve_by_time` 区间不重叠 | 返回 `""` |
| 11 | `resolve_by_time` 多个组重叠 | 取**重叠最长**的（确定性） |
| 12 | `resolve_by_time` 边界相接（重叠 = 0） | 返回 `""`（不算重叠） |
| 13 | `build_payloads` 传 `visual_descriptions` | `StyleCopyInput.visual_description` 取到值 |
| 14 | `build_payloads` 不传（None） | `visual_description` 为 `""` |
| 15 | `build_prompt` 有描述 | 含「画面描述：X」，**不含**旧 `color_and_style` |
| 16 | `build_prompt` 无描述 | **不含**「画面描述」行、**不含**旧 `color_and_style`，含「面料：X」 |
| 17 | `build_cover_prompt` 有描述 | prompt 含描述，**无**「细节可见」 |
| 18 | `build_cover_prompt` 无描述 | prompt **不含**描述、**无**「细节可见」 |
| 19 | `build_cover_prompt` 显式传 `color_and_style` + 无 `visual_description` | 兼容路径生效（用旧值） |
| 20 | `_attach_visual_descriptions` + `_apply_visual_description_as_subtitle` | subtitle = 描述；空 ⇒ subtitle 空 |
| 21 | run_package `_load_items_from_dense` | **不读** `color_and_style`（subtitle 初值空） |
| 22 | run_package `_load_items`（preselect） | 同上 |

---

## §7 遗留（交 02 / 04）

| # | 事项 | 归属 |
|---|---|---|
| 1 | **「若无匹配」时模型是否仍给画面语义** —— 代码允许，**模型行为未实测** | llm 档真跑时确认 |
| 2 | **主链路没有 match 步** ⇒ 兜底 100% 生效 | 编排层（`run_batch` 加 match 步是独立决策） |
| 3 | **manual 档下封面/标题失去「颜色款式」的具体性** —— ADR-043 已认的代价 | 若嫌贫瘠 ⇒ 后续评估「人在 match 关口补一句画面描述」 |
| 4 | match 的帧网格粒度（一个子片段内多件衣服切换） | ADR-043「最可能错的地方」—— 本 ADR 只接线，未改 match 识别逻辑 |
