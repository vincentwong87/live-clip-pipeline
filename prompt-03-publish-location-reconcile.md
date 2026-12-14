# 交 03：发布收尾两件事 —— 位置字段（set_location）+ 对账回填（reconcile）

## 一句话

两件**独立**的收尾改动，**分开 commit**：

1. **位置字段**：2.0 `publish.py` 漏了位置字段（location），补 `set_location`，值走账号级配置 `[steps.upload].location = "Marina Bay"`。
2. **对账回填**：recheck 人点发布后账本停 `PENDING` 没人回填，补 `scripts/reconcile_upload.py`（读后台作品列表 → 回填 video_id + SUCCEEDED）。

---

## 改动 1：位置字段 set_location（STD-009 §3.3）

### 权威机制（STD-009 §3.3，02 已实测背书）

- 位置字段 = `input[placeholder="搜索位置"]`（combobox）。
- 输入地点名 → 候选 `div.Select__item` → **真实鼠标点选**（同 hashtag 点选）。
- **02 实测**：输入「Marina Bay」→ 候选第一条「滨海湾/新加坡」。
- 默认值 = 账号级配置 `[steps.upload].location`，当前 `"Marina Bay"`；**留空 = 不填位置**（字段本身可选）。

### 实现（只碰发布填表，不碰其他已闭环动作）

1. `config.toml` `[steps.upload]` 段加 `location = "Marina Bay"`（带注释：发布位置，账号级；换账号改这里，代码/prompt 零改动）。
2. `UploadConfig`（config 加载处）加 `location: str = ""`，读 `[steps.upload]`。
3. `publish.py` 加 `set_location(name)`：
   - 找 `input[placeholder="搜索位置"]`，聚焦；
   - 输入 name（CDP `Input.insertText`，02 实测有效弹候选）；
   - 等候选（`div.Select__item`），**真实鼠标点选**第一条匹配项；
   - 回读验证：位置字段显示「滨海湾」或「Marina Bay」；找不到 / 点不到 → **报错停**（`PublishError`，不静默——跟「AI 生成的内容」开关同一红线）。
4. `run_publish.py` 填表流程：`set_caption` + `add_hashtag` 之后、开关之前调 `set_location`；`location` 为空则跳过。

---

## 改动 2：对账回填 reconcile_upload.py（ADR-042 决策 6）

### 权威机制（ADR-042 决策 6）

recheck = 「批量预填 → 人点发布 → 对账回填」三段式。人点发布后账本停 `PENDING`，缺「回填 `platform_video_id` + `SUCCEEDED`」这一步。补独立对账命令。

### ⚠️ 匹配键现状（02 已查；ADR-042 决策 6 写的「style_code 回退标题」有瑕疵，**以此为准**）

- 账本 `UploadRecord` 字段：`style_code` / `source_sha256` / `account` / `status` / `platform_video_id` / `published_sha256` / `message` / `updated_at` —— **没有 title**。
- 作品列表（T22）`/tiktokstudio/content`：每条 `<a href="/@账号/video/<19位ID>">`，链接文本 = **标题 + 描述 + hashtags 拼接** —— **不含款号**。
- ⇒ `style_code` 在作品列表里找不到、`title` 账本里没存，**中间缺桥梁**。

**匹配键方向（02 定，03 落地实现 + 真跑验证）**：

- 账本 **补 `title` 字段**（`UploadRecord` 加 `title`，recheck 发布写账本时把 meta 的 title 一并写入；`to_dict`/`from_dict` 同步）。
- 对账按 `title` 去作品列表链接文本匹配。
- **03 真跑确认**：作品列表链接文本是否稳定含发布时填的 title（caption 首行就是 title）。若稳定 → 按 title 匹配落地；若不稳（截断/改名）→ **回报 02 再定，不自己发明匹配键**。

### 功能

1. 读账本 `PENDING` 条目（含 title）。
2. 连 9222，读 `/tiktokstudio/content` 作品列表（提取 19 位 ID + 链接文本；可复用 `publish.py` 的 9222 连接/evaluate 基础能力，是否抽公共由你定）。
3. 按 title 匹配 `PENDING`：
   - **唯一匹配** → 回填 `platform_video_id` + 状态 `SUCCEEDED`。
   - **匹配不上 / 唯一性存疑** → 保持 `PENDING`，**列出交人**（不自动回填）。
4. `record_upload.py` 手动兜底保留，不动。

---

## 边界（不碰）

- `dismiss_draft_modal` / `close_tab` / `fill_caption` / `add_hashtag`（三通道+光标归位+mention 判据）/ `set_schedule` / `apply_switch_policy` —— 都已闭环，别改坏。
- hashtag 固定 5 格（已验收）。
- **不写测试**（补测清单交 04/05）。

## 验收判据

- 改动 1：真跑 recheck，`read_form()` 回读位置字段显示「滨海湾」（或 Marina Bay）；`location=""` 时跳过不填、不报错。
- 改动 2：真跑对账命令，`PENDING` → `SUCCEEDED` + `platform_video_id` 回填正确；匹配不上路径列出交人、不自动回填。
- 两改动分开 commit。

## 交付

- 改完 commit + push（release/V2.0，同分支可自主）。
- 真跑贴回读：`read_form()` 的 location 字段值 + reconcile 的对账结果（款号 ↔ 19 位 ID 对照）。
