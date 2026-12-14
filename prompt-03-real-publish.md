# 交 03：真发验证 —— hashtag 固定 5 格 + 封面 basis 端到端 + recheck 真发（人点发布）

## 一句话

hashtag 固定 5 格回填（ADR-017）+ 封面钩子改 basis（ADR-040 决策 4）都已完成并提交，现在做**真发验证**：固定 5 格 hashtags 能正确点选成 mention + 真实发布出去。

## 现状（02 已查清，别重复调研）

- `copy.json`（21:08）已产出 **6 条固定 5 格**文案，`hashtags = ['香云纱','丝绸','新加坡','马来西亚','<特有词>']`，但 **`style_code` 是空的**（回绑在 package 环节做）。
- `_packaged` 里两条成片都是**旧 hashtags**（`四经绞罗/版型/省/女装`、`马面裙/宋锦纹样/…`）且都带 `.published.mp4` = **已发布过**，不能直接发。
- 定时发布没通（T49，TimePicker 滚轮），本轮**立即发布**（不给 `--schedule`）。
- 发布模式已由用户拍板 = **recheck**（AI 填表停在点发布前，**人点发布**）。

## 任务（重跑出片 + 发布，串成一条）

### 1. 重跑 cover（必做）

hashtags 已回填成账号级固定格，封面卖点词**不能再从 hashtags 取**，必须走新 `cover.py`（输入 `basis` = 主播原话）。重跑 `run_cover.py`，产出新封面文案。

### 2. 重跑 package（必做）

用新 `copy.json`（固定 5 格）+ 新 cover 重新打包成片。先 dry-run 预检，再 `--submit` 真打包（扣 8 豆/条，正常）。

- ⚠️ `copy.json` 的 `style_code` 空，package 环节要**回绑**（这是既有逻辑，别跳过）。
- 打包后 meta 的 `hashtags` 必须是**固定 5 格**，`specific_tag` 落盘。

### 3. 跑 publish recheck（停在点发布前）

```
uv run python scripts/run_publish.py --session 7716544547778398996 --mode recheck
```

- **不给 `--schedule`**（立即发布；定时没通）。
- 停在点发布前，回显表单，**等人点发布**。

## 回显（贴回来给用户验收，这是人点发布前的确认关卡）

1. 发的是哪条（`style_code` + 标题 + 成片 key）。
2. 正文全文。
3. **hashtag mention 数 = 5**（香云纱 / 丝绸 / 新加坡 / 马来西亚 / 特有词），用 `_mention_count()` 回读值判断，**别看截图颜色**。
4. `read_form()` 回读的 `switches`：**「AI 生成的内容」= true、「披露作品内容」= false**。

## 边界（红线，别越）

- **不点发布** —— recheck 停在点发布前，由用户点。
- 不设定时。
- **不发旧的 `.published` 成片**（那是旧 hashtags，发了等于没验证回填）。
- 账本新增 `pending` 记录是正常的（recheck 停在点发布前的状态）。
- 不碰 `dismiss_draft_modal` / `fill_caption` / `add_hashtag` / `set_schedule` / `apply_switch_policy`（都已闭环，别改坏）。

## 验收判据

- package 产出的 meta：`hashtags = 固定 5 格`、`specific_tag` 有值。
- publish recheck 回显：`mention=5`、`AI 生成的内容=true`、停在点发布前。
