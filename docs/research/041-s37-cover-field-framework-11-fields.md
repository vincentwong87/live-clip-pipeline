# RES-041 —— 封面字段框架扩展（9→11 字段覆盖 7 类，T47）

> **范围**：`prompt-03-cover-field-framework.md`
> **决策依据**：`docs/README.md` 台账 T47（2026-12-14 用户拍板）
> **前置**：[RES-040](040-s36-cover-dual-image-vision-productization.md)（双图视觉识别产品化，9 字段框架）
> **日期**：2026-12-14

> ⚠️ **本轮不写测试**（prompt §红线）—— 单测交 04、自动化测试交 05，补测清单见 §7。
> ⚠️ **烧了 1 次 M4 视觉识别 + 1 次开拍出图（15 豆）**。

---

## 0. 一句话结论

**11 字段三组框架 + 品类分派全部落地并真跑验收通过**：上装走新框架识别 **8 字段零缺失零模糊**
（`fastening` 正确识别为「绳结盘扣」而非纽扣），出图质量与 RES-040 的基线同级
（收腰 A 字伞摆 + 偏襟门襟 + 无头人台 + 无错字全部保住）。

---

## 1. 落点清单

| 文件 | 改动 |
|---|---|
| `src/liveclip/cover.py` | `COVER_VISION_ATTRS` 改 11 字段（按三组顺序）；新增 `COVER_VISION_FIELD_GROUPS` / `COVER_VISION_CATEGORIES` / `COVER_VISION_FIELD_DESCRIPTIONS` / `field_description()`；新增 **`fields_for_category(category)`** 分派纯函数；`COVER_VISION_PROMPT` 改模板 + `build_vision_prompt(category)`；`COVER_PROMPT_FROM_ATTRS_TEMPLATE` 改保真清单占位 + `build_cover_prompt_template(category)` + `_FIDELITY_LINE_TEMPLATES`；`extract_visual_attrs` 加 `category`；`build_cover_prompt_from_attrs` 加 `category`；`detect_attr_issues` 加 `fields` 参数 |
| `scripts/run_cover.py` | 加 `--category`（**必填**，不给 ⇒ 退出码 2 硬失败）；透传 `category` |

**未动**：`match.py` / `steps/match.py`（prompt 红线）、`tests/`、`config.toml` / `CoverConfig`
（品类**不入配置** —— prompt 明确「未传 ⇒ 硬失败，不静默猜」，配置兜底等于偷偷猜）。

---

## 2. 字段框架（11 字段三组）

| 组 | 字段 |
|---|---|
| 通用（4） | `color` / `silhouette` / `fabric_texture` / `hem` |
| 上身（4） | `collar` / `placket` / `sleeve` / `fastening` |
| 下身（3） | `length` / `waist` / `leg` |

相对 9 字段版的两个语义修正：

1. **砍 `inner_color`** —— 封面呈现形态是上人台（ADR-040），内里不可见。
2. **`buttons` → `fastening`** —— `buttons` 语义是「纽扣」，中式盘扣是**绳结扣不是纽扣**。
   字段名改中性 + **prompt 里枚举**（盘扣/纽扣/拉链/松紧带/系带），让模型有明确语义，
   **不靠字段名联想**。

### 品类分派（`fields_for_category`）

| category | 字段 | 数 |
|---|---|---|
| `上装` | 通用4 + 上身4 | 8 |
| `连体` | 通用4 + 上身4 + `length`/`waist` | 10 |
| `下装` | 通用4 + `length`/`waist`/`leg` | 7 |

⚠️ **不拿「领型」去问一条裤子** —— 分派后只问适用字段，避免模型对不适用字段瞎编。

**分派同时作用在三处**（不只是识别）：

| 环节 | 分派效果 |
|---|---|
| 识别 prompt | JSON 骨架只列适用字段 + 字段来源分工那句只列非 silhouette 字段 |
| 缺失/模糊检测 | `detect_attr_issues(fields=...)` 只查适用字段 ⇒ 下装**不会误报 collar 缺失** |
| 封面保真清单 | 按适用字段裁剪保真清单行 ⇒ 下装不写领型/门襟/袖子，连体不写裤腿 |

### 字段口径按品类微调

`field_description(field, category)` 支持品类覆盖：
下装档的 `hem` = 「裙摆/裤脚形状」、`silhouette` = 「腰→下摆/裤脚的宽窄变化」
（上装档说的是「肩→腰→下摆」，下装没有肩）。

---

## 3. 验收结果（真跑）

### 3.1 品类分派（纯函数）

```
上装: 8 字段 ('color', 'silhouette', 'fabric_texture', 'hem', 'collar', 'placket', 'sleeve', 'fastening')
连体: 10 字段 (…上装8…, 'length', 'waist')
下装: 7 字段 ('color', 'silhouette', 'fabric_texture', 'hem', 'length', 'waist', 'leg')
```

### 3.2 上装识别（group42 / `101-25B31` / 商品图 `101-25B31_black.jpg` + 人台帧 `f_006.jpg`）

| 字段 | 识别值 |
|---|---|
| `color` | 深炭灰色，带低对比度同色暗纹 |
| `silhouette` | 肩部较宽，胸腰向内收，腰部明显收紧；腰下向外展开，下摆宽于腰部，呈收腰A字廓形 |
| `fabric_texture` | 细密织纹，表面可见不规则的同色暗纹，整体偏哑光 |
| `hem` | 下摆线整体平直，左右近乎齐平 |
| `collar` | 无立领的圆领，领口带窄贴边 |
| `placket` | 门襟线位于前中略偏右，从领口向下基本竖直延伸，中下段略向左弧并通至下摆 |
| `sleeve` | 短袖，袖身较宽松，袖口为宽直口 |
| `fastening` | **5粒黑色绳结盘扣沿门襟纵向排列，每粒右侧带白色珠状装饰** |

- **8 字段零缺失零模糊** ✅
- **`fastening` 验收点通过**：识别出「绳结盘扣」而不是「纽扣」✅
- usage：input 4621 / output 1307 / total 5928

### 3.3 出图验收（真提交，15 豆）

落盘：`data/sessions/7716544547778398996/clips/_packaged/7716544547778398996@3721.500.cover_fieldframework.jpg`

| # | 标准 | 结果 |
|---|---|---|
| 1 | 廓形 = 收腰 A 字伞摆 | ✅ 腰明显收紧、下摆外展宽于肩 |
| 2 | 门襟 = 前中略偏右 → 中下段向左弧 | ✅ 门襟走势与识别一致 |
| 3 | 深炭灰黑 + 织造暗纹 | ✅ |
| 4 | 无头人台、无人脸/手 | ✅ |
| 5 | 中文无错字（两行文案） | ✅ 「四经绞罗小衫 / 版型合体还有省」 |
| 6 | 扣件 = 绳结盘扣带珠 | ✅ 5 粒黑色盘扣 + 白珠 |

**与 RES-040 基线（`cover_vision_prod.jpg`）同级** —— 两张都是收腰 A 字伞摆 + 偏襟斜线 +
5 粒盘扣带珠、无头人台。⇒ **字段框架扩展没有掉质量**。

---

## 4. 实现要点（踩过的坑）

### 4.1 保真清单的 `{color}` 占位符不能过 `str.format`

`COVER_PROMPT_FROM_ATTRS_TEMPLATE` 里既有「模板占位符」`{fidelity_list}`/`{title}`/`{subtitle}`，
又有「字段占位符」`{color}`/`{silhouette}`/… —— 一次 `format` 会把字段占位符也吃掉。

⇒ **两段式**：① `build_cover_prompt_template` 用 **`str.replace("{fidelity_list}", ...)`**
拼保真清单行（**字段占位符原样保留**）；② `build_cover_prompt_from_attrs` 再 `format` 一次填值。

### 4.2 「不适用字段」在三个地方都要剔

只在识别时剔不够 —— 检测（`detect_attr_issues`）与保真清单也必须剔，
否则下装会被判「collar 缺失」并往 prompt 里写一行领型。

---

## 5. 品类来源（本轮兜底）

- **`--category` 人传**（上装/连体/下装），**不给 ⇒ 硬失败**（退出码 2，不静默猜）。
- **飞书「品类」本轮不接**（用户 16:06「不考虑飞书品类」），来源另议。
- ⚠️ **品类不入 `config.toml`** —— 配置兜底 = 偷偷猜品类，与「不静默猜」冲突。

---

## 6. 遗留

| # | 遗留 | 性质 |
|---|---|---|
| 1 | **下装/连体只在 prompt 层验证过**，没跑真识别 —— 手上没有下装商品图 + 人台帧对 | 待有素材时补 |
| 2 | **品类映射表 7 类 → 3 档是人工的**（小衫/外套/吊带→上装、连衣裙/旗袍→连体、裤/裙→下装） | 来源定了自动从飞书品类映射后，这张表要收进代码 |
| 3 | `inner_color` 砍掉后**旧落盘 `vision_attrs.json` 仍带该字段** | 读回不受影响（`from_dict` 按实际 key 读），但老文件里躺着已废字段 |
| 4 | `fastening` 对「无闭合方式」的款（开襟套衫）模型可能写「无」 ⇒ 落 `vague` | 与既有 `_VAGUE_MARKERS` 口径一致，不特殊处理 |

---

## 7. 补测清单（交 04/05）

| # | 测什么 | 断言 |
|---|---|---|
| 1 | `fields_for_category` 三档 | 字段数 8/10/7、字段名精确匹配、顺序按框架 |
| 2 | `fields_for_category` 非法品类 | `CoverError`（不静默返回空/默认） |
| 3 | `detect_attr_issues(fields=...)` | 只查传入字段；下装档不报 `collar` 缺失 |
| 4 | `build_vision_prompt(category)` | JSON 骨架只含适用字段；**不含** `inner_color`；含 `fastening` 枚举文案 |
| 5 | `build_cover_prompt_template(category)` | 保真清单行数 = 字段数；下装档**不含**领型/门襟/袖子 |
| 6 | `build_cover_prompt_from_attrs(category=...)` | 字段占位符全部替换、**无残留 `{xxx}`**；`silhouette` 缺失仍硬失败 |
| 7 | `extract_visual_attrs(category=...)` | 只解析适用字段；不适用字段不进 `values` |
| 8 | `run_cover.py --category` 缺失 | 退出码 2（EXIT_USAGE） |

---

## 8. 跨文档同步（已做）

- `docs/adr/041-cover-dual-image-vision-attrs.md` 决策 2 的字段表：9 字段 → 11 字段三组 + 品类分派
  （该 ADR「字段来源分工」原则不变，只是字段清单扩了）。
- `docs/README.md` 台账 T47 状态 → ✅ 已实现。
- `CHANGELOG.md` 2026-12-14 段加一条。
