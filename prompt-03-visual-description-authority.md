# Prompt-03 · 画面描述权威来源切换（ADR-043 落地）

> 交 03 执行。**用 Flash 模型**。单测交 04，03 不写测试。
> 决策依据：`docs/adr/043-visual-description-authority.md`（先读它再动手）。

## 背景（一句话）

端到端真跑发现 preselect 5 候选里 3/5 画面描述与实际不符（张冠李戴）。根因：`color_and_style`（画面描述）由 chat 在**段级（300–400s）**尺度估款时间窗，把多件衣服混进一个 style。而 match 的 `video_description`（画面语义描述）早已产出、与帧严格对齐、但下游没接线。**本轮把三处消费方的画面描述来源从 `color_and_style` 换成 `video_description`。**

## 任务：三处接线 + 兜底

### 改动点（3 处消费方）

| 文件 | 现在 | 改成 |
|---|---|---|
| `src/liveclip/copy.py`（约 L725「颜色与款式」） | 读 `color_and_style` | 读 `match_result.json` 的 `video_description` |
| `src/liveclip/cover.py`（约 L331「{color_and_style}」） | 读透传的 `color_and_style` | 读 `match_result.json` 的 `video_description` |
| `scripts/run_package.py`（约 L548 / L577 `"subtitle"`） | 读 `color_and_style` | 读 `match_result.json` 的 `video_description` |

### 兜底逻辑（决策 3）

`video_description` 为空时：**不写 `color_and_style`**，三处只写 ASR 可证实的（`fabric_term` + 卖点词），不崩、不强写颜色款式。

### 实现要点（先查清再写）

1. **match 的 group ↔ copy 的 style_index 对应关系**是接线关键。`run_package.py` 已有「match 款号 → package style_code」回绑链，copy 侧复用同一关联。**先读 `run_package.py` L498 附近怎么读 `match_result.json`、怎么回绑，照同样方式在 copy/cover 里取 `video_description`。**
2. **cover 的 `color_and_style` 来自 copy 透传**（`run_cover.py` 读 `copy_item.color_and_style`）—— 改时要**沿 copy → cover 透传链一起改**，不能只改 cover 一处。
3. 三处现在都有空值兜底（空值不崩），改接线**不引入崩溃风险**，保持这个性质。

### 先查证的两个点（查完写进报告，不用等我）

- **manual 档 match 是否产出 `video_description`**（大概率不产出，零 LLM）—— 决定决策 3 兜底是否长期生效。
- **match 判「若无匹配」时 `video_description` 是否仍输出**（`match.py` L752 解析 `video_description` 与 L757 解析 `no_match` 是独立的，但模型行为要实测）。

## 红线（不许做）

1. **不删 chat 的 `color_and_style` 字段**（决策 4：保留作对照证据，只改消费方）。chat 的 prompt 模板（STD-006）**一个字都不动**。
2. **不改 match 的识别逻辑**——`video_description` 已经解析、已经落盘，match 侧零改动。本 ADR 只接线。
3. 三处兜底**不许退回 `color_and_style`**——空就是空，只写 `fabric_term` + 卖点。
4. 单测**不写**，整理成清单交 04。

## dry-run（必须）

实现后**先 dry-run 预览**，再真跑：

- 打印每个款「画面描述来源 = `video_description`，值 = X」或「`video_description` 空 → 降级为只写 fabric_term + 卖点」。
- dry-run 输出交人过目，**人确认后再真跑**（跑端到端或单款验证）。

## 验收标准

- 三处消费方改读 `video_description`，`color_and_style` 不再出现在 cover/copy/subtitle 的**对外文案**里。
- `video_description` 空时三处降级为只写 `fabric_term` + 卖点，不崩。
- dry-run 预览能清晰展示「每个款取到的画面描述是什么」。
- 报告里写清：① manual 档是否产 `video_description`；② 若无匹配时是否仍输出画面语义；③ copy→cover 透传链怎么改的；④ match group ↔ style_index 怎么对应的。
