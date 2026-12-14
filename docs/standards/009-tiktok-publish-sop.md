# STD-009 发布操作手册（TikTok Studio 上传自动化）

> **权威位置**：环节 5「选文件 → 填表 → 定时 → 点发布」的全部机制细节。
> 调研证据：[RES-009](../research/009-file-input-cdp-injection.md)（选文件注入）、[RES-005](../research/005-tiktok-upload-probe.md)（上传可行性）。
> 上传自动化交接与 mode 决策：[ADR-015](../adr/015-uploader-semi-auto.md)（决策 1/3 已 supersede）、[ADR-042](../adr/042-upload-mode-auto-recheck.md)。

## 1. 前置

- Chrome 以 `--remote-debugging-port=9222` 启动且已登录 Seller Center（启动命令见 [docs/README.md](../README.md)「运行前置」）。
- 脚本只连 `localhost:9222`，**不负责起 Chrome / 登录**。连不上即报错提示人工。

## 2. 动作的正确姿势

### 2.0 开页清草稿（二次确认中间态）
⚠️ **只要账号里有草稿，每次新开上传页都弹「过往编辑的视频未保存」模态框**。点「放弃」后，TikTok 会**再弹第二个「放弃此次发布？」确认框**——这就是「放弃」动作的**二次确认中间态**（不是新东西，是同一件事的两步）。必须**再点一次「放弃」**，两个框才一起消失、页面才干净。

**正确序列**：
1. 点「过往编辑的视频未保存」框内的「放弃」；
2. 等第二个「放弃此次发布？」框弹出（约 1s），点它框内的「放弃」；
3. 回读 body 里既无「过往编辑的视频未保存」也无「放弃此次发布」⇒ 干净。

⚠️ **两个框都有「放弃」按钮，全局 `querySelectorAll('button')` + `find('放弃')` 会选错框** —— 必须**在对应模态框内**找「放弃」按钮（先按框文案定位模态框，再在框内找按钮）。

⚠️ **不点掉这个框的后果（2026-12-14 03 现场实锤）**：它挡住整个页面，编辑器焦点永远给不进去 —— `execCommand('selectAll')` 会全选 body（几百字符）而非编辑器内容，`insertText` 全落空，`set_caption` 回读失败 ⇒ 崩 + 重试死循环（现场 5 个 tab 全卡在「文件已上传、caption 还是文件名」）。

### 2.1 选文件（全自动，无需真人）
CDP `DOM.setFileInputFiles` 直接把文件路径注入隐藏 `<input type="file" accept="video/*">`，绕过 user activation 校验。三个坑（详见 RES-009）：
- WebSocket 握手 `suppress_origin=True`（抑制 Origin 头，否则 403）；
- input 是隐藏的，注入不看可见性；
- 注入成功后 input 被销毁——这是「TikTok 已接收」的信号，不是错误。

### 2.2 填描述（Draft.js 富文本）
描述框是 `div[contenteditable="true"]`（Draft.js），**不是 textarea**，不可 `input.value=xxx`。
**正确序列**（2026-12-14 完整验证）：
1. 点编辑器聚焦（CDP 真实鼠标点击）；
2. `document.execCommand('selectAll')` 全选（✅ 唯一有效全选）；
3. CDP `Input.insertText(caption)` 覆盖写入（✅ 中文、`\n` 都 OK）。

⚠️ caption 正文里**不要带 `#词`** —— hashtag 必须走 §2.3 的「输 # → 点选」流程，纯文本 `#` 只会插入普通文本、不会被识别成话题。

⚠️ **写入后必须回读逐字校验**（2026-12-14 真跑补丁）：实测有一次写入后回读**少一个字**而页面**不报错**。⇒ 回读 `innerText`，不等就**整体重写一次**；两遍仍不等 ⇒ **报错停**（宁可不发布，也不发缺字文案）。换行差异不算差异（Draft.js 段落渲染会多出空行，比较前把 `\n{2,}` 折成 `\n\n`）。

⚠️ **`execCommand('insertText')` 不能做覆盖**（2026-12-14 真跑）：用它覆盖已有正文的结果是**标题消失 + 正文重复**（选区被清掉，新文本插在**光标处**）。⇒ 覆盖只走 `Input.insertText`；`execCommand('insertText')` 只用于 §2.3 hashtag **追加**中文词。

**已证伪的通道**：
- ❌ `document.execCommand('insertText')`：**纯文本 OK，但含 `#` 崩**（hashtag 联想组件收到非键盘路径的 `#` ⇒ React 崩「出错了请重试」）；且**不能用于覆盖**。
- ❌ CDP `Meta+A`（Cmd+A）：全选无效（选区长度 0，实测）。
- ❌ 裸 DOM Selection API（`selectNodeContents`）：EditorState 与 DOM selection 不同步 ⇒ 崩。

### 2.3 hashtag = 必须点选（生成 mention 话题结构）
⚠️ **TikTok 上纯文本 `#词` 不是有效话题**（2026-12-14 连 9222 实测：`Input.insertText` 填入的纯文本 `#词` 在编辑器里是普通文本 span，不生成 `<span class="mention">` 话题链接）。必须逐个「输 # → 等候选 → 点选」。

**正确序列**（每个 hashtag）：
0. **光标归位**（2026-12-14 真跑补丁）：真实鼠标聚焦 → `execCommand('selectAll')` → `ArrowRight` 折叠选区到末尾（**不改内容**）。⚠️ 点选 mention 后光标可能落在 mention **内部**，此时输 `#` **联想不弹**（实测：候选 0 个）。
1. 输入 `#`：CDP `Input.dispatchKeyEvent {type:"char", text:"#"}`（**真实键盘路径**，触发 hashtag 联想弹候选）。⚠️ 不能用 `execCommand('insertText')`（遇 # 崩）、不能用 `Input.insertText`（只插纯文本、不触发联想）。
2. 输入中文词：`document.execCommand('insertText', false, "词")`（更新 Draft.js editorState 触发候选过滤）。⚠️ 中文**不能**用 dispatchKeyEvent 逐字输（char 事件对中文无效，候选会变 0）。
3. 等约 2s 候选异步加载 → 真实鼠标点精确匹配的 `div.hashtag-suggestion-item`（name 去掉 `#` 前缀后与目标词全等）。
4. 点选后 `#词` 变 `<span class="mention" data-testid="mentionText">`，且 TikTok **自动在话题后补一个空格**。

**空格规则（实测关键坑）**：第一个 hashtag 前手动输一个空格（caption 正文末尾无空格）；**后续 hashtag 直接输 `#`，不要再手动补空格** —— 点选后 TikTok 已自动补空格，再补一个成双空格会导致下一个 hashtag 联想失效（候选不弹）。

⚠️ **不要用退格去清「没点中的纯文本 #词」再重试**（2026-12-14 真跑）：退格会**误删前一个 mention**（实测 mention 数 4→3）。⇒ 找不到候选就**报错停**。

**验证**：回读 `[contenteditable=true]` 里 `span.mention` 数量 = hashtag 数量；词无现成话题时第一个候选显示「添加」（点它 = 新建话题，同样生效）。
⚠️ **判据只看 `mention` 数，不看截图颜色** —— TikTok **草稿态的 mention 就是黑色普通文本**，蓝色是发布后作品页的样式。

### 2.4 定时发布
- 点 `label`（innerText 精确「预约发布」）radio → 展开日期/时间选择器。
- 弹层是 floating-ui portal（挂在 body 下，用 `aria-controls` 指向的 id 找），不在 trigger 附近。
- 弹层内两个 `[role=listbox]`：小时 + 分钟（步长 5），点对应 `[role=option]` 选值，设完 Escape 关。
- 时区默认 `(GMT+8) 本地时间`，无需改。

⚠️ **时间选择器是「滚轮」不是普通下拉**（2026-12-14 真跑发现，**本条未跑通**）：结构是 `.TimePicker__panel--columns-two` + 两个 `.TimePicker__column[role=listbox]`（小时 24 项 / 分钟 12 项步长 5）+ `.TimePicker__selectionBand`（选中带）。
⇒ **不能直接按 `[role=option]` 的 `getBoundingClientRect()` 点击**：不在选中带附近的项坐标会落在**视口外/被遮挡区**（实测 '12' 的 y=44.5 ⇒ 点空 ⇒ 弹层关闭、值没变）。
待定机制：滚轮滚动（`Input.dispatchMouseEvent{type:"mouseWheel"}`）把目标值滚进选中带，或只改分钟避开日期 picker。**跨天预约还需改日期 picker**（机制未探）。
（真跑记录见 [RES-042](../research/042-publish-automation-realrun.md) §4。）

### 2.5 点发布（mode 区分：recheck / auto）
- 定时模式下提交按钮文字是「**预约发布**」（`button.Button__root`，innerText 精确「预约发布」），与同名 `label`（radio）区分。
- 点发布是写操作，**放行权在人**。mode 区分（ADR-042）：`recheck`（默认）停在点发布前回显表单；`auto` 带 `--confirm` 才由脚本点发布，且须三道兜底（回读验证 / title 非空硬校验 / 发布前截图留档）。

⚠️ **recheck 成功后必须关 tab**（2026-12-14 真跑）：recheck 的产物已齐（截图留档 + 回显 + 账本 `pending`），tab 留着只会**越堆越多**（现场堆到 10 个）。**auto 分支不能关** —— 点发布 + 读 `video_id` 要在同一个 tab 上。失败分支同样要 `close_tab()`。

⚠️ **上传页不刷新**（§3.1）：需要重置状态就**关页重开**。

## 3. 三个坑

### 3.1 Draft.js state/DOM 不同步
根因 = 用裸 DOM Selection API 操作 Draft.js，或 `execCommand('insertText')` 含 `#` 时崩 ⇒ state 与 DOM 脱节 / 崩 React「出错了请重试」。
**解法 = 按通道分工**（§2.2 / §2.3）：全选走 `execCommand('selectAll')`、正文写入走 CDP `Input.insertText`、hashtag 的 `#` 走 `dispatchKeyEvent`、中文词走 `execCommand('insertText')`。
⚠️ **不要「刷新页面」恢复**——12-14 用户指示上传页**不刷新**（刷新弹「过往编辑的视频未保存」模态框挡住一切交互）；需要重置状态就**关页重开**。

### 3.2 光标定位
`execCommand('selectAll')` + `Input.insertText` 覆盖正文后光标自然停在末尾。hashtag 逐个点选时**不要重新点击编辑器定位光标**（重新点击会把光标带到点击处、插到正文中间）；点选后光标停在话题末尾的空格后，直接继续输下一个 `#`（§2.3 空格规则）。

### 3.3 位置字段
`input[placeholder="搜索位置"]`，输入地点名后候选 `div.Select__item`，真实鼠标点击选值。

## 4. 开关区（每个视频都出现，非一次性）

发布表单下方一排 **6 个 `role=switch`**，**全部在默认可见区**（纵向排列，含「AI 生成的内容」「披露作品内容」，都在）。实测（2026-12-14 CDP 探查 + 2026-12-15 复核）语义与默认态如下：

| 开关 | 默认 | 处置 |
|---|---|---|
| 高清上传 | 开 | 不动 |
| 评论 / 复用内容 | 开 | 不动 |
| 观众控制 / 音乐版权检查 / 内容快速检查 | 关 | 不动 |
| **AI 生成的内容**（旁注 `Add this label for aigc`） | 关 | **脚本固定开**（用户 2026-12-14 拍板：封面是开拍 AI 重绘、文案 LLM 写，必须披露） |
| **披露作品内容**（品牌/商业内容披露） | 关 | **保持关**（用户 2026-12-14 拍板：自营不发商业合作） |

### 4.1 开关点击用真实鼠标

`role=switch` 的 JS `.click()` 无效，须 CDP 真实鼠标点击（同 hashtag 点选）。首次打开有「用户级首次使用」模态框挡点击，人点掉后后续不弹，脚本才可继续（2026-12-10 实测：模态框未确认时开关点不动，确认后真实鼠标一点即开）。

### 4.2 「AI 生成的内容」开关的 input 是 height:0（2026-12-15 实测，关键）

⚠️ **「AI 生成的内容」这个 switch 的 `<input>` 元素带内联 `style="height:0px; overflow:hidden"`** —— 这是 TikTok 把 aria 绑定与视觉渲染分离的实现（input 只做无障碍，视觉开关是**父容器 `Switch__content`**，`getBoundingClientRect()` 实测 `28×16` 可见）。**这不是「折叠」，开关就在可见区。**

**据此两条硬约束**：

1. **判可见性 / 找点击坐标必须用父容器 `Switch__content` 的 rect，不能用 `<input>` 本身** —— 用 input 会把「AI 生成的内容」误判成「不可见」（input 恒 height=0）⇒ 走「展开折叠区」路径 ⇒ 找不到入口 ⇒ 死循环。03 现实现 `_switch_visible`/`_switch_position` 用 `s.getBoundingClientRect()`（input 本身）就是绕圈根因。
2. **读开关状态用父容器 class**（`Switch__content--checked-true/false`），这个是对的，不用改。

**实测铁证（2026-12-15 真实鼠标）**：点父容器中心（`x=416, y=646`）⇒ 开关 `checked-false → checked-true` 一次成功。

**红线**：`apply_switch_policy` **找不到 / 开不了「AI 生成的内容」开关必须报错停**（`PublishError`），**不得静默跳过继续跑** —— 否则等于「不披露 AI 就停在点发布前」，违反「必须披露」的拍板。

> 若实现时发现「披露作品内容」的实际语义与本表不符（如不是商业披露），回报 02 再定，不擅自改处置。

#### 4.2.1 机制更正（03 实测，2026-12-15）—— §4.2 的**结论对，机制描述错**

03 按 §4.2 改完几何判据后真跑，发现 §4.2 描述的机制与页面实际不符，**如实更正**（取证见 [RES-042 §4.3](../research/042-publish-automation-realrun.md)）：

| §4.2 的描述 | 实测真相 |
|---|---|
| `<input>` 带内联 `style="height:0px; overflow:hidden"` | ❌ **没有**。input 的内联样式只有 `appearance: none;` |
| 「这不是折叠，开关就在可见区」 | ❌ **是折叠**。折叠态下祖先 `jsx-… options-form` 是 `display:none` ⇒ 整棵子树（input → `Switch__content` → `Switch__root` → …）**全部 0×0** |
| 父容器 `Switch__content` 实测 `28×16` 可见 | ✅ **展开后**才是 28×16（折叠态是 0×0） |

**⇒ 正确的机制**：TikTok 用**祖先 `options-form` 的 `display:none`** 折叠整块「更多」选项（AI 生成的内容 / 披露作品内容 / 观众控制三项同在 `options-form` 内），**不是**给 input 加 `height:0`。

**⇒ 对实现的净影响（与 §4.2 一致，不冲突）**：

1. **几何/可见性判据仍必须取父容器 `Switch__content`**，不能用 input —— 折叠态两者都是 0，但展开后 input 的 rect 与父容器重合，取父容器更稳（且 `_switch_state` 已用父容器 class，与之配套）。
2. **仍需先点「显示更多」展开**（折叠入口文案「显示更多」，class `more-btn`，展开后变「收起」）—— 折叠态父容器 rect 为 0，点不到。
3. **判据是可见性（父容器 w/h > 0），不是「switch 数增加」** —— `[role=switch]` 数量**恒为 6**，折叠前后不变。

**⚠️ 红线不变**：`apply_switch_policy` 找不到 / 开不了「AI 生成的内容」必须 `PublishError` 报错停，不得静默跳过。

> 本节是 03 的实测更正（不是 02 的决策变更）。若 02 认为 §4.2 的机制描述应保留原样，请推翻本节并告知 03 —— **结论层（必须展开、几何取父容器、红线）未变**。

