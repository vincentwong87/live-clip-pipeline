# 交 03：hashtag 失败「重试一次 + 退化为 recheck」（T55 容错）

## 一句话

T55（hashtag 候选「存在但点击不生效」，偶发约 1/3）**不深挖根因，靠容错兜住**：hashtag 点选失败 → **自动重试一次** → 仍失败 → **退化为 recheck**（不点发布、停在点发布前、账本 `pending` 交人）。**红线**：绝不「带 hashtag 不对的正文」硬发，auto 模式也强制如此。

## 权威机制（已落文档，照实现、不重新调研）

- **STD-009 §2.3.1**（hashtag 失败处置 = 重试一次 → 退化为 recheck）
- **ADR-042 决策 7**（auto 模式 hashtag 失败退化为 recheck）

## 三处改动（都在 `publish.py` + `run_publish.py`，别碰别的）

### 改动 1：`add_hashtag`（`src/liveclip/publish.py` L713-771）—— 失败重试一次，还失败返回 False

现在 `add_hashtag` 两处失败都 `raise PublishError`（L758 候选找不到 / L767 点完 mention 不增）。改成：

1. 失败（候选找不到 **或** 点完 `after <= before`）→ **清理残留后，完整重走一次** add_hashtag 流程（光标归位 → 输 `#` → 输中文词 → 等候选 → 点选）。
2. 重试后仍失败 → **`return False`（不 raise）**，跳过该 hashtag，让 `run()` 继续往下走（停在点发布前）。

⚠️ **清理残留不能用退格**（STD-009 §2.3：退格会误删前一个 mention，实测 mention 数 4→3）。第一次失败时编辑器里可能残留纯文本 `#词`（候选没点中）或半成品，重试前要**安全清掉残留**（如重新聚焦 → 定位并选中残留文本 → 删），**具体安全清理方式由你设计并真跑验证**，确保不误删已成功的 mention。

### 改动 2：`run()`（`src/liveclip/publish.py` L1653-1657）—— mention 校验不再 raise

现在 L1654-1657：

```python
mention_count = int(self._mention_count())
if mention_count != len(hashtags):
    raise PublishError(f"mention 数 {mention_count} ≠ hashtag 数 {len(hashtags)} —— 不点发布")
```

改成**不 raise**，让 `run()` 正常走到 `read_form()` 返回（`readback` 里带真实的 mention 数）。**「mention 数不对就不点发布」的拦截交给改动 3 的 `_publish_one` 做**（那里能拿到 mode，才能做「auto 也退化」的判断）。

> 若 `run()` 内部其他地方也依赖「mention 全对才继续」（如定时/开关的时序），确认去掉 raise 后不影响它们；受影响就一并理顺，但**定时（`set_schedule`）本次不碰**（auto 顺延待 T49）。

### 改动 3：`_publish_one`（`scripts/run_publish.py` L356-360）—— mention 校验升级为「auto 也强制不点发布」

现在 L356-360 只在 mention 不对时**写 message 警告**，`should_publish = mode == "auto" and confirm`（L363）不理会这个警告 ⇒ **auto 模式会带着 hashtag 不对的正文硬发**（这是当前的红线漏洞，被 `add_hashtag` 的 raise 挡住所以没暴露；改动 1 去掉 raise 后必须补上）。

改成：

```python
if hashtags and mentions != len(hashtags):
    result.message = (
        f"⚠️ mention 数 {mentions} ≠ hashtag 数 {len(hashtags)} —— "
        "hashtag 点选未全成功，退化为 recheck 交人（不点发布，auto 也强制）"
    )
    # ⚠️ 强制不点发布（ADR-042 决策 7）：即使 mode=auto + --confirm 也停在点发布前
    should_publish = False
```

即：mention 数不对时，**无论 recheck 还是 auto，一律停在点发布前、账本 `pending` 交人**。退化的结果和 recheck 正常「停在点发布前」走同一条路径（保留 tab、`status="pending"`、message 注明「退化为 recheck 交人」）。

## 边界（不要碰，已验证对）

- `fill_caption`（三通道 + 光标归位）、`add_hashtag` 的**点选机制本身**（三通道分工 + 空格规则 + mention 判据，只加「重试 + 返回 False」这一层，别动三通道）。
- `dismiss_draft_modal` / `close_tab` / `set_location` / `apply_switch_policy` / `set_schedule` / `reconcile_upload.py`。
- **auto 定时顺延（默认 19:00 + N+1 天）本次不做**——那是 ADR-018 决策 4 演进的策略层，实现依赖 T49（定时发布滚轮机制没通），等 T49 通了再另开任务。
- **不写测试**（补测清单交 04/05）。

## 验证要点（改完自测 + 真跑）

1. **重试发生**：故意让某 hashtag 点选失败 → 日志能看到「重试一次」发生（不是一次失败就返回 False）。
2. **退化为 recheck（recheck 模式）**：hashtag 重试后仍失败 → 停在点发布前、`status="pending"`、message 含「退化为 recheck」、**不点发布**、tab 保留。
3. **退化为 recheck（auto 模式）**：`--mode auto --confirm` 下 hashtag 失败 → **也停在点发布前**（不点发布、账本 pending），验证「auto 也强制不点发布」真的生效（这是改动 3 的核心，红线）。
4. **正常路径不受影响**：hashtag 全点中（mention=5）→ recheck 停在点发布前、auto 正常点发布，行为与现在一致。
5. **清理残留不误删**：重试前清残留后，之前已成功的 mention 数不减少（不退格误删）。
6. recheck 成功 / 失败后 upload tab 行为不变（成功保留、失败不关、`--close-tab` 仍可用）。

## 交付

- 改完 commit（feature 分支可自主 commit / push）。
- 真跑一轮 recheck（正常 hashtag 全中）+ 一轮「故意制造 hashtag 失败」（验证重试 + 退化），把两轮的 `_echo_form` 回读 + 关键日志贴回来。
- 不写测试。

---

**验收判据**：① 日志里「重试一次」可见；② 失败后停在点发布前（auto 也如此）+ 账本 `pending` + message「退化为 recheck」；③ 正常 hashtag 全中路径行为不变。
