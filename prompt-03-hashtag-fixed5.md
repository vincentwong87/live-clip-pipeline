# 03 交接 —— hashtag 回填固定 5 格 + 封面钩子输入改 basis

> **范围**：两处改动落代码。**不写测试**（补测清单整理好交 04/05）。
> **决策依据**：[ADR-017](../docs/adr/017-hashtag-strategy.md)（固定 5 格，用户 2026-12-14 拍板回填）+ [ADR-040](../docs/adr/040-cover-product-image-first-eye-fidelity-hook.md) 决策 4（输入来源演进 hashtags→basis）。
> **前置**：`copy.py`（`COPY_PROMPT_TEMPLATE` / `StyleCopyItem` / 解析与校验）、`cover.py`（`generate_cover_copy` / `COVER_COPY_PROMPT`）。

---

## 背景（为什么改）

hashtag 的权威策略一直是 [ADR-017](../docs/adr/017-hashtag-strategy.md) 的「固定 5 格」，但从 1.0 的 `copy.py` 实现起就没落地：prompt 只写了「2–5 个、不带 #」，LLM 自由发挥成「卖点词列表」。实测产出（`data/segments/.../copy.json`）：

```
四经绞罗、版型、省、女装          ← 「省」是制版词，不是买家会搜的词
香云纱、面料、垂感、优雅           ← 缺地域词、缺宽泛词
```

用户 2026-12-14 验收发现并拍板**回填固定 5 格**。连带：封面副标题（ADR-040 决策 4）原本用「hashtags 卖点词」做钩子输入，hashtags 回填固定 5 格后不再承载卖点词，改从 `basis` 取。

## 改动 1：copy.py 的 hashtag 改固定格（固定格本地拼 + 第 5 格 LLM 填）

**核心原则（ADR-017「LLM 只填最后一格」）**：固定格是**账号级策略**（`[hashtag].base`，**不硬编码**，换账号改 config），**本地拼，绝不经过 LLM**（不让 LLM 抄，抄必漏地域词）。LLM 只产出「特有词」1 个。

### 1a. `COPY_PROMPT_TEMPLATE` 改造

- 删掉【话题标签】段的「`{hashtag_min}` 到 `{hashtag_max}` 个；每个都不带 # 前缀、不含空格」。
- 改为【视频特有词】段，输出字段从 `hashtags` 数组改为 **`specific_tag` 单个字符串**：

```
【视频特有词】
输出 1 个话题特有词：这条视频的差异化卖点（面料差异 / 工艺 / 版型特点），
不含 # 前缀、不含空格、不超过 5 个汉字。提不出就输出空字符串 ""。
前几格（{hashtag_base}）由本地拼（**账号级配置，不硬编码**），你**不要输出**它们。
```

- 输出 JSON 骨架里 `"hashtags": [...]` → `"specific_tag": "..."`。

### 1b. 本地拼格

LLM 返回后，本地拼成最终 hashtags（**对外接口不变，下游零改动**）：

```
hashtags = hashtag_base + ([specific_tag] if specific_tag else [])
```

`hashtag_base` 从 config 的 `[hashtag].base` 读（**账号级，不硬编码**）。换账号改 config 的 base，代码/prompt 零改动。

- 落盘 / 返回的 `hashtags` 仍是**最终 5 格列表**（specific_tag 空则 4 个）。`copy.json`、`StyleCopyItem.hashtags`、`package.py`/`subcopy.py`/`cover.py` 的消费方**不用改**。
- `specific_tag` 不得与前 4 格重复（「香云纱/丝绸/新加坡/马来西亚」重复则判失败）。

### 1c. config 外置（账号级，不硬编码）

`config.toml` 新增 `[hashtag]` 段（**账号级策略**）：

```toml
[hashtag]
# 账号级 hashtag 固定格。**换账号改这里，代码/prompt 零改动**。
# V1 单账号（tiktok 东南亚香云纱店）；多账号时再扩 [accounts.<name>] 结构。
base = ["香云纱", "丝绸", "新加坡", "马来西亚"]
```

`copy.py` / `subcopy.py` 都从 `[hashtag].base` 读固定格，**不硬编码任何品类词 / 地域词**。
配套在 `config.py` 的 copy/subcopy 配置 dataclass 里加 `hashtag_base` 字段（或独立 `HashtagConfig`），默认值 = 空列表（空 = 不拼固定格，行为同旧版）。

### 1d. 校验逻辑适配

原「`hashtags` 2–5 个、无 #、无空格」的校验，改为对 `specific_tag` 校验：
- `specific_tag` 要么空字符串、要么 1 个词；
- 不含 `#`、不含空格、不与 `hashtag_base` 里的固定格重复；
- 拼好的 `hashtags` 数量 = `len(base)` 或 `len(base) + 1`。

`hashtag_min` / `hashtag_max` 参数**退役**（数量由「固定格 + specific_tag 有无」决定，不再需要区间）。`hashtag_extra_languages` 保留现状（默认空，不与固定格冲突）。

## 改动 2：cover.py 钩子输入 hashtags → basis

ADR-040 决策 4 原「输入 = title + hashtags 卖点词（黑名单过滤）」作废，改为「输入 = title + basis 卖点要点」。

### 2a. `generate_cover_copy` 入参

`hashtags`（或经黑名单过滤后的卖点词）→ 改为 `basis`（`[{start, end, claim}]`，主播原话卖点要点）。

### 2b. `COVER_COPY_PROMPT` 改造

- 输入线索从「hashtags 卖点词」改成「basis 卖点要点」，让 Flash **自己从 basis 提炼卖点词**并生成钩子。
- **红线不变**（ADR-040 决策 4）：
  1. 款号 sku 不进 prompt；
  2. 钩子不与内容脱节（标题党）；
  3. **不放技术术语**（「省」这类制版词，讲解时是加分、封面上是看不懂减分）——这条对 basis 提炼尤其重要，basis 里可能有「省道」这类原话，钩子不得照搬。
- **兜底**：`basis` 为空 ⇒ 副标题钩子降级泛词「高定女装」（写进 prompt 或代码常量，可配）。

### 2c. 黑名单的去留

`COVER_BLACKLIST_TERMS`（品类/泛词黑名单）**仍保留**——它从「过滤 hashtags」改「过滤 basis 提炼出的候选卖点词」，继续拦「女装/面料/优雅」这类泛词混进钩子。误杀卖点仍是风险（「显瘦/垂感」是卖点不是泛词），黑名单口径不动。

## 红线

- **不写测试**。
- 对外接口 `hashtags`（`copy.json` / `StyleCopyItem.hashtags`）保持「固定格 + 特有词」的最终列表**不变**，下游 package/cover/subcopy 零改动。
- 不碰 `match.py` / `steps/match.py` / 双图视觉识别链路（ADR-041 的 `extract_visual_attrs` / `locate_torso_frame`）。
- 改动 1 和改动 2 是**两个独立改动**，分开 commit（方便回滚）。

## 验收基准

1. 重跑 copy（现 `data/sessions/7716544547778398996` 或任一 session）：每条 `hashtags` = `hashtag_base + ["<特有词>"]`（即 `["香云纱", "丝绸", "新加坡", "马来西亚", "<特有词>"]`），特有词是差异化卖点（面料/工艺/版型），**不是**「省/女装/面料/优雅」这类制版词或泛词；不含 `#`、无空格、不与 `hashtag_base` 固定格重复。
2. `specific_tag` 提不出时 → hashtags 只落固定格（`len(base)` 个），不编造。
3. cover 钩子：输入改 basis 后，副标题钩子仍是**真钩子**（非「四经绞罗·版型」式卖点罗列、非技术术语）；basis 空 → 副标题降级「高定女装」。

## 补测清单（交 04/05，本轮不写）

- `specific_tag` 与 `hashtag_base` 固定格重复 → 判失败。
- `specific_tag` 含 `#` / 空格 → 判失败。
- `hashtag_base` 自定义（如换账号改 `["香云纱", "丝绸", "泰国"]`）→ 拼出的固定格随之变化，代码零改动。
- cover 钩子：basis 空 → 泛词兜底；basis 含「省道」原话 → 钩子不出现「省」。
