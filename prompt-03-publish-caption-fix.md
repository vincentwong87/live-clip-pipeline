# 交 03：发布 caption/hashtag 填表修正 v3（推翻 v2「纯文本 hashtag」方案）

## 一句话

v2 让你「hashtag 纯文本拼进 caption、删掉点选」——**这个方向错了**。02 连 9222 实测：纯文本 `#词` 只插普通文本、**不生成话题**，必须逐个「输 `#` → 等候选 → 点选」生成 `<span class="mention">`。正确组合是**三通道分工**：正文走 `Input.insertText`、`#` 走 `dispatchKeyEvent`、中文词走 `execCommand('insertText')`。照改，不要再重新调研。

## 根因复盘（连 9222 逐项实测，全部钉死）

| 动作 | 正确通道 | 为什么 |
|---|---|---|
| 全选 | `document.execCommand('selectAll')` | 唯一有效全选（选区长度正常） |
| 填正文 | CDP `Input.insertText` | 中文/换行/纯文本 OK，光标落末尾 |
| 输 `#` | `Input.dispatchKeyEvent {type:"char", text:"#"}` | 真实键盘路径，触发 hashtag 联想弹候选 |
| 输中文词 | `document.execCommand('insertText', false, "词")` | 更新 editorState 触发候选过滤 |
| 点选 | CDP 真实鼠标点击候选 | 生成 `<span class="mention">` |

**三个已证伪的通道（别用）**：
- ❌ `execCommand('insertText')` 含 `#` → **崩 React「出错了请重试」**（这是上一版 03 崩溃的真凶）
- ❌ `Input.insertText` 含 `#` → 不崩但只插纯文本、不触发联想（不是话题）
- ❌ `dispatchKeyEvent` 逐字输中文 → char 事件对中文无效，候选变 0

## 改法清单

### `src/liveclip/publish.py`

**1. `insert_text()`** —— 保持 CDP `Input.insertText`（填正文用，v2 已经是对的，不用动）。

**2. `_select_all()`** —— 保持 `execCommand('selectAll')`（已对，不用动）。

**3. `set_caption()`** —— 只填正文（title + description），**不含 hashtag**：

```python
def set_caption(self, title, description):
    """填正文。真实点击聚焦 → selectAll → Input.insertText。不含 hashtag。"""
    self._click_editor()          # 真实鼠标点击编辑器
    self._select_all()            # execCommand('selectAll')
    caption = f"{title}\n\n{description}" if description.strip() else title
    self.insert_text(caption)     # CDP Input.insertText
```

**4. `build_caption()`** —— 改回只拼 title + description（去掉 v2 加的 hashtag 拼接）。

**5. `add_hashtag(tag)`** —— **恢复点选逻辑**（v2 删掉了），机制如下：

```python
def add_hashtag(self, tag: str, first: bool) -> None:
    """逐个点选 hashtag 生成 mention（STD-009 §2.3）。"""
    if first:
        # 第一个 hashtag 前手动补一个空格（正文末尾无空格）
        self._call("Input.dispatchKeyEvent", {"type": "char", "text": " "})
        time.sleep(0.4)
    # 1. 输 #（真实键盘路径，弹候选）
    self._call("Input.dispatchKeyEvent", {"type": "char", "text": "#"})
    time.sleep(1.8)
    # 2. 输中文词（execCommand，触发候选过滤）
    self._call("Runtime.evaluate", {"expression": f"document.execCommand('insertText', false, {json.dumps(tag)})"})
    time.sleep(2.2)
    # 3. 找精确匹配候选（name 去掉 # 前缀后与 tag 全等），真实鼠标点它
    cand = self._find_exact_candidate(tag)   # 返回 {x, y} 或 None
    if cand is None:
        raise PublishError(f"hashtag {tag} 无精确候选")
    self._click(cand["x"], cand["y"])
    time.sleep(1.2)
```

`_find_exact_candidate(tag)` 用 `document.querySelectorAll('div.hashtag-suggestion-item')`，取每个 `innerText` 的**第一行**、去掉 `#` 前缀、`trim()` 后与 `tag` 全等，命中即取 `getBoundingClientRect()` 中心。

**6. `_wait_hashtag_candidate()` / `_mention_count()`** —— 恢复：`_mention_count()` 回读 `[contenteditable=true]` 里 `span.mention` 的数量（选择器就是 `span.mention`，不是 `a[href]`）。

**7. `run()`** —— 恢复 hashtag 逐个点选循环：

```python
caption_ok = self.set_caption(title, description)
for i, tag in enumerate(hashtags):
    self.add_hashtag(tag, first=(i == 0))
mention_count = self._mention_count()
if mention_count != len(hashtags):
    raise PublishError(f"mention 数 {mention_count} ≠ hashtag 数 {len(hashtags)} —— 不点发布")
```

### `scripts/run_publish.py`

**8. `_publish_one()`** —— 回读判据从「caption 含 #词」改回「mention 数 = hashtag 数」：

```python
mention_count = int(result.readback.get("mention_count", 0))
if mention_count != len(hashtags):
    result.message = f"⚠️ mention 数 {mention_count} ≠ {len(hashtags)} —— 回读不一致"
```

**9. 失败关 tab**（保留）：`except PublishError` 分支补 `publisher.close_tab()`。

**10. 注入幂等**（保留）：`select_file` 注入前查「文件名已在页面」，是则 return。

## 验证要点（改完自测，务必盯）

1. `set_caption` 后回读 `innerText` 等于「title + 空行 + description」（不含 #）。
2. 逐个 `add_hashtag` 后，`_mention_count()` 递增到 `len(hashtags)`。
3. 全程 `document.body.innerText` 不出现「出错了」。
4. **空格规则**：第一个 hashtag 前有空格，后续 hashtag 之间**只有一个空格**（不是两个）；若出现双空格，是「点选后 TikTok 自动补了空格 + 脚本又补了一个」——检查 `add_hashtag` 只在 `first=True` 时补空格。
5. 故意触发一次失败，确认 tab 被 `close_tab()` 关掉、不残留。

## 不改的

- `select_file` 用 `DOM.setFileInputFiles` 注入（RES-009 已证），只加幂等判据。
- 定时发布、开关区、点发布的机制照 STD-009 现有描述，本次不碰。
- hashtag **内容策略**（固定 5 格）是独立任务 `prompt-03-hashtag-fixed5.md`，本 prompt 只管「把 meta 里的 hashtags 逐个点选成话题」，不碰内容生成。
- 不写测试；改实现导致测试红，整理成 proposal 交回来（测试分工纪律）。
