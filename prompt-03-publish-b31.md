# 交 03：四经绞罗小衫（101-25B31）走一遍发布 + 回填

## 目标

用「四经绞罗小衫」这个款走一遍完整发布（recheck 模式，人点发布）+ 对账回填，闭环 2.0 主流程最后一段。

## 现状（02 已查清，别重复调研）

| 项 | 值 |
|---|---|
| 成片 | `data/sessions/7716544547778398996/clips/_packaged/7716544547778398996@3721.500.mp4`（41.54s，现成） |
| 封面 | `data/sessions/7716544547778398996/clips/_packaged/7716544547778398996@3721.500.cover.jpg`（现成） |
| 款号 | `101-25B31` |
| meta 文案 | **旧策略**：hashtags=`【四经绞罗/版型/省/女装】`（非固定5格）、title=`「四经绞罗小衫，版型合体还有省」`（**含「省」制版词**） |
| 账本 | `101-25B31` 已是 `pending`（title 空） |
| 为什么不在本次固定5格里 | 它在视频 62 分钟处（3721.5s），本次 dense 只覆盖到 23 分钟（~1415.7s）；它是上一轮旧策略的产物 |

## 要做的事（按顺序）

### 步骤 1：补固定 5 格新文案，写进 meta

只改 `data/sessions/7716544547778398996/clips/_packaged/7716544547778398996@3721.500.json` 的 **4 个字段**，其余字段（`_source_sha256` / `_published_sha256` / `template_version` / `duration_seconds` / `style_code` 等）**一个都别动**：

- `title`：**去「省」**，突出卖点（从主播原话提炼，如「四经绞罗小衫，版型合体显瘦」）
- `description`：**去「省」相关表述**，保留卖点（四经绞罗结实耐穿、透气性好、版型合体）
- `hashtags`：固定 5 格 = `["香云纱", "丝绸", "新加坡", "马来西亚", "四经绞罗"]`（前 4 格从 config `[hashtag].base` 读，第 5 格 = `四经绞罗`）
- `specific_tag`：`"四经绞罗"`

文案生成方式：title/description 用 LLM（Flash，copy 的固定 5 格 prompt）单款生成；若 copy 单款入口跑不通（这个款不在本次 subclip 范围），就用固定 5 格规则构造，并在 commit message 标注「规则补，非 LLM」。

**红线**：title 和 hashtags 都**不得出现「省」**（制版词，用户已明确禁）。

### 步骤 2：publish recheck（人点发布）

```bash
uv run python scripts/run_publish.py --session 7716544547778398996 --only 7716544547778398996@3721.500
```

- mode 默认 recheck（**不加** `--mode auto` / `--confirm`），停在点发布前
- 位置默认取 config `[steps.upload].location`（滨海湾）
- 填表：选文件 → 正文（新 title + description）→ 5 个 hashtag 点选 → 位置=滨海湾 → AI 声明=开 → **停点发布前**
- **不点发布**

### 步骤 3（人做）：浏览器点发布

步骤 2 跑完，把 `read_form()` 回读结果贴回来。用户确认后**在浏览器点发布**。

### 步骤 4：reconcile 回填（等用户说「发完了」再跑）

```bash
uv run python scripts/reconcile_upload.py --ledger data/ledger/upload.json --dry-run   # 先预览
uv run python scripts/reconcile_upload.py --ledger data/ledger/upload.json            # 确认无误后真回填
```

回填后账本 `101-25B31`：`pending` → `succeeded` + 19 位 `video_id`。

## 约束

- 不点发布（recheck 停在点发布前，放行权在人）
- hashtag 判据看 `_mention_count()` 回读值（预期 **mention=5**），不看截图颜色
- 固定 5 格从 config `[hashtag].base` 读，别硬编码
- 不碰已闭环代码：publish 填表 / hashtag 点选 / 开关 / set_location / copy 固定格 / reconcile 逻辑
- 不写测试（补测清单交 04/05）
- 每处只试一次，429 / 失败就留档交人，不反复撞

## 验收

- 步骤 2 跑完，`read_form()` 回读：**mention=5**、位置=滨海湾、AI 声明=true、正文含新 title
- 贴回来给用户确认 → 用户点发布 → 跑步骤 4 回填 → 账本 `101-25B31` 转 `succeeded` + 填 `video_id`
