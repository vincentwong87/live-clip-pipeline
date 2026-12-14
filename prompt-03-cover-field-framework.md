# 03 交接 —— 封面字段框架扩展（9→11 字段，覆盖 7 类）

> **范围**：字段框架定稿落代码。**不写测试**（补测清单整理好交 04/05）。
> **决策依据**：README 台账 T47（2026-12-14 用户拍板）。
> **前置**：RES-040（双图视觉识别产品化，现有 `COVER_VISION_ATTRS` / `COVER_VISION_PROMPT` / `VisualAttrs`）。

---

## 背景

现有 `COVER_VISION_ATTRS` 是 9 字段（上装专属：color / inner_color / silhouette / collar / placket / buttons / sleeve / hem / fabric_texture），只覆盖小衫/外套这类上装。要扩展到 7 类（小衫/外套/连衣裙/旗袍/裤/裙/吊带），字段框架定稿为 11 字段三组。

## 定稿字段框架（11 字段，三组）

| 组 | 字段 |
|---|---|
| 通用（4） | `color` / `silhouette` / `fabric_texture` / `hem` |
| 上身（4） | `collar` / `placket` / `sleeve` / `fastening` |
| 下身（3） | `length` / `waist` / `leg` |

## 具体改动（相对现 9 字段）

1. **砍 `inner_color`** —— 封面呈现形态是上人台（ADR-040），内里不可见。
2. **`buttons` → `fastening`（闭合方式）** —— `buttons` 是「纽扣」，中式盘扣是绳结扣、不是纽扣，字段名有语义偏差。改 `fastening`，prompt 里**明确枚举**「盘扣（绳结扣，沿门襟排列）/ 纽扣 / 拉链 / 松紧带 / 系带」，让模型有明确语义，**不靠字段名联想**。
3. **加 `length`（裙长/裤长）、`waist`（腰型/腰线）、`leg`（裤腿/裙摆廓形）** —— 下装/连体专属维度。

## 品类分派（只问该品类适用的字段）

新增 `fields_for_category(category)` 纯函数：

| category | 返回字段 | 数 |
|---|---|---|
| `上装` | 通用4 + 上身4 | 8 |
| `连体` | 通用4 + 上身4 + `length`/`waist` | 10 |
| `下装` | 通用4 + `length`/`waist`/`leg` | 7 |

⚠️ **不拿「领型」去问一条裤子** —— 分派后只问适用字段，避免模型对不适用字段瞎编。

## 实现要点

1. `COVER_VISION_ATTRS` 改 11 字段（按三组顺序）。
2. `COVER_VISION_PROMPT` 更新字段 JSON 骨架 + 描述（fastening 枚举、删 inner_color、加 length/waist/leg）。
3. `VisualAttrs` 适配（to_dict/from_dict 若走 `COVER_VISION_ATTRS` 应自动跟随，检查确认）。
4. 新增 `fields_for_category(category)` 分派函数。
5. `extract_visual_attrs` / `build_cover_prompt_from_attrs` 按 `fields_for_category` 取子集。

## 品类来源（本轮不接，先兜底）

- **先人传 `--category`（上装/连体/下装）** 兜底，跟 `--color` 一样。
- 飞书「品类」字段**本轮不接**（用户 16:06「不考虑飞书品类」），来源另议。
- **未传 `--category` ⇒ 硬失败**（报错提示传 `--category`），不静默猜。

## 红线

- **不写测试**。
- 识别 prompt 保持**通用版**（「警惕常见形态先验」），**不给单字段加码**。
- `silhouette` 缺失仍**硬失败**（不脑补、不用别的字段凑）。
- 不碰 `match.py` / `steps/match.py`。

## 验收基准

- 上装（现 group42 的 `101-25B31` 小衫）走新框架：识别字段 = 通用4 + 上身4，出图质量与 RES-040 的 `cover_vision_prod.jpg` 同级（门襟斜线转直 + 收腰伞摆保住）。
- `fastening` 对上装识别出「盘扣」（不是「纽扣」）。
