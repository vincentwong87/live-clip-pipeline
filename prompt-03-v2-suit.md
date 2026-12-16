# Prompt：2.0 套装第 4 档（品类自适应补档）（交 03，执行类，用 Flash 模型）

## 背景（已定案，无需重查）

任务一~九已全部闭环并 commit（`b4e6c9a` / `d1ed467` / `8ff2787` / `9868a98` / `1f4b971`），**勿重做**。本轮只做一件事：**品类自适应补「套装」第 4 档**。02 已 review 并拍板（见 `docs/adr/041-*.md` 决策 2 的「套装第 4 档」supersede），**本 prompt 是施工图，你按图执行，不重新决策**。

已拍板结论（不要再来问为什么）：
- **加「套装」第 4 档**：三档（上装/连体/下装）覆盖不了「上衣+裤/裙」两件套（本场 group28=短袖上衣+长裤套装，M4 被逼选「下装」⇒ 保真清单丢上衣）。
- **字段分派 = 上身 4 + 下身 3 全字段**（`common+upper+lower`，字段组天然不重叠，**不需新字段、只加组合**）。
- **外搭套装（如「旗袍+外套」）不单独加档**：两件都占上身字段、单值结构天然冲突 ⇒ 按「主件（内搭连体）」判，外套由 match 的 `video_description` 兜底。**已知取舍，不做 pieces[] 结构**（留 3.0）。

## 文件范围（白名单：只碰这些，清单外别找；按任务精准读，不全读）

> **这个清单是「边界」，不是「读书单」**：① 清单外一律不碰；② 清单内也不全读——grep 定位到行号后 `Read` 带 `offset/limit` 只读关键段；③ 别一次打开所有文件。

| 任务 | 文件 | 定位（grep 关键词 / 行号） | 读它干嘛 |
|---|---|---|---|
| A 套装档 | `src/liveclip/cover.py` | `COVER_VISION_CATEGORIES`（L461）/ `_CATEGORY_GROUPS`（L463）/ `COVER_VISION_PROMPT_TEMPLATE`（L617）/ `_CATEGORY_HINT_KEYWORDS`（L538）/ `_CATEGORY_FIELD_DESC_OVERRIDES`（L512）/ `COVER_PROMPT_FROM_ATTRS_TEMPLATE`（L969） | 加套装枚举 + 字段分组 + prompt 判定 + 呈现要求 |
| A | `docs/adr/041-*.md` | `套装` / `决策 2` | 套装档权威口径（只读，别改 ADR） |
| 验证 | `docs/research/048-*.md` | §8.10 / 任务八 / group28 | 上轮套装误判的验收口径 |

---

## 任务十A：加「套装」第 4 档（品类自适应补档）

**改法（集中在 `cover.py`，不动消费端、不动字段结构）**：

1. **枚举**：`COVER_VISION_CATEGORIES`（L461）加 `"套装"`；`_CATEGORY_GROUPS`（L463）加 `"套装": ("common", "upper", "lower")`（= 全部 11 字段）。改完这两处，`_category_fields_block` / `_json_skel_block`（遍历枚举生成的）会自动变四档，无需手改。

2. **识别 prompt 判定 + 字段归属**（`COVER_VISION_PROMPT_TEMPLATE`，L617 起）：在「第一步判断 category」里加套装判定，并明确字段归属：
   - **判定**：画面是「上衣 + 下装」两件（上下装套装，如「上衣+裤/裙」）⇒ `category="套装"`；
   - **字段归属**（套装档）：上身字段（`collar`/`placket`/`sleeve`/`fastening`）写**上衣**；下身字段（`length`/`waist`/`leg`）写**下装**；`color` 写「上装主色 + 下装主色」（两件分开写）；`silhouette` 写**整套整体廓形**（套装卖点就是一套的版型）。
   - **外搭套装边界**：两件**都占上身字段**（如「旗袍+外套」）⇒ **不判套装**，判「连体」（内搭主件），外套细节并入 `video_description` 兜底。

3. **画面语义 hint 关键词**（`_CATEGORY_HINT_KEYWORDS`，L538 起）：加 `("套装", ("套装", "两件套", "上下装", "上衣加", "上衣+", "连衣裙加"))`。⚠️ 顺序：套装关键词要放在「连体/下装」**之前**？否——「上衣+裤」不含「裤/裙/连衣」单字冲突，你按现有优先级规则（连衣含裙先判连体）推敲放哪，**别让「裤」字把「上衣+裤」误判成下装**（这是本次要防的核心）。

4. **套装档字段口径微调**（`_CATEGORY_FIELD_DESC_OVERRIDES`，L512 起）：加 `"套装"` 键，覆盖 `color`（「两件主色，上衣色 + 下装色」）、`silhouette`（「整套整体廓形」）、`hem`（「上衣下摆 + 下装裤脚/裙摆，分开写」）——因为套装有两件，单件口径会混淆。

5. **出图「呈现要求」**（`COVER_PROMPT_FROM_ATTRS_TEMPLATE`，L969 起）：现在写的是「展示上身效果」，套装档要改「上衣+下装完整一套穿在人台上，上下半身都完整呈现，不能只画半身」。用 replace 或按 category 分支处理，别硬改模板影响单件档。

**红线**：
- 外搭套装**不新增档、不建 pieces[] 结构**（明确留 3.0）；
- 字段结构（11 字段）**不动**，只加「套装」这个组合；
- 消费端（`build_cover_prompt_from_attrs` 的 fidelity_list 拼接）**不改**——`fields_for_category("套装")` 返回 11 字段后，保真清单自动全列。

## 任务十B：验证（offline 优先，省额度）

任务十A 改完后验证：

1. **离线验证**（不调 LLM）：`fields_for_category("套装")` 返回 11 字段且顺序 = common+upper+lower；`_category_fields_block()` / `_json_skel_block()` 含套装档；非法品类仍报 CoverError。
2. **真跑验证**（若额度允许）：重跑 cover 验证 group28（短袖上衣+长裤套装）判「套装」、保真清单含 collar/placket/sleeve（上衣）+ length/waist/leg（下装）全字段，**不再被判「下装」**。group28 若因 match 状态未出片，可直接调 `extract_visual_attrs` 传它的商品图+人台帧验证品类自判（offline 传入 category_hint 也能验 hint 命中）。
3. 上装/下装/连体组仍判对（不回归）。

## 红线

1. 不绕过编排层；报错查根因，不重跑糊弄。
2. 不碰测试（单测交 04）。
3. 不自己改 ADR 文档——需要改口径回报 02。
4. 账本不删不改（`data/ledger/`）。
5. **不建 pieces[] 结构**、不动 11 字段结构（套装=组合，不是新字段）。

## 单测方向（交 04，你只实现不写测试）

- `fields_for_category("套装")` = 11 字段（common+upper+lower 顺序、去重）；
- `_normalize_category` 认「套装」枚举、非法仍归一为空/报错；
- 外搭套装（旗袍+外套）prompt 判定走「连体」不判套装；
- 套装档 `color`/`silhouette`/`hem` 字段口径（两件分开写）覆盖生效。

## 交付清单（回报 02 时逐项打勾）

- [ ] 任务十A：套装枚举 + 字段分组 + prompt 判定/字段归属 + hint 关键词 + 口径覆盖 + 呈现要求
- [ ] 任务十B：离线验证（fields_for_category 11 字段）+ 真跑/offline 验证 group28 判「套装」
- [ ] 遗留问题（若有）
