# STD-009 发布操作手册（TikTok Studio 半自动上传）

> **权威位置**：环节 5「选文件 → 填表 → 定时 → 点发布」的全部机制细节。
> 调研证据：[RES-009](../research/009-file-input-cdp-injection.md)（选文件注入）、[RES-005](../research/005-tiktok-upload-probe.md)（上传可行性）。
> 半自动交接与 HITL 决策：[ADR-015](../adr/015-uploader-semi-auto.md)。

## 1. 前置

- Chrome 以 `--remote-debugging-port=9222` 启动且已登录 Seller Center（启动命令见 [docs/README.md](../README.md)「运行前置」）。
- 脚本只连 `localhost:9222`，**不负责起 Chrome / 登录**。连不上即报错提示人工。

## 2. 五个动作的正确姿势

### 2.1 选文件（全自动，无需真人）
CDP `DOM.setFileInputFiles` 直接把文件路径注入隐藏 `<input type="file" accept="video/*">`，绕过 user activation 校验。三个坑（详见 RES-009）：
- WebSocket 握手 `suppress_origin=True`（抑制 Origin 头，否则 403）；
- input 是隐藏的，注入不看可见性；
- 注入成功后 input 被销毁——这是「TikTok 已接收」的信号，不是错误。

### 2.2 填描述（Draft.js 富文本）
描述框是 `div[contenteditable="true"]`（Draft.js），**不是 textarea**，不可 `input.value=xxx`。
- 清空 + 覆盖：Selection API 手动全选（`range.selectNodeContents(ed)` + `sel.addRange(range)`）→ CDP `Input.insertText` 覆盖。
- `execCommand('selectAll')` 和 CDP `Meta+A` **都无效**（选区长度 = 0，导致内容累加错乱）。

### 2.3 hashtag 点选（必须真实鼠标点击候选）
⚠️ **不是「输入 `#文字` 即识别」**（2026-12-10 实测推翻旧结论）。
- 正确机制：输入 `#词` → 等 **约 2.5s** 候选异步加载 → **真实鼠标点击**候选 `div.hashtag-suggestion-item`（role=option，第一个 focused 即精确匹配）。
- JS `.click()` 和键盘 Enter **都无效**（Enter 无候选时变换行）。
- 词无现成话题时第一个候选显示「添加」（点它 = 创建新话题，同样生效）。
- 验证：点选后 `#词` 变 `<span class="mention">`，`innerHTML` 里 `mention` 数 = 有效话题数。

### 2.4 定时发布
- 点 `label`（innerText 精确「预约发布」）radio → 展开日期/时间选择器。
- 弹层是 floating-ui portal（挂在 body 下，用 `aria-controls` 指向的 id 找），不在 trigger 附近。
- 弹层内两个 `[role=listbox]`：小时 + 分钟（步长 5），点对应 `[role=option]` 选值，设完 Escape 关。
- 时区默认 `(GMT+8) 本地时间`，无需改。

### 2.5 点发布（HITL，必须人工确认）
- 定时模式下提交按钮文字是「**预约发布**」（`button.Button__root`，innerText 精确「预约发布」），与同名 `label`（radio）区分。
- 点发布是写操作，**放行权在人**（spec §4.1），脚本默认停在点发布前，带 `--confirm` 才点。

## 3. 三个坑

### 3.1 Draft.js state/DOM 不同步
运行时反复操作后编辑器会「state 与 DOM 不同步」——JS 设 selection 后 Draft.js 不认，insertText 变成光标插入而非替换选区，Backspace 删到软换行段边界卡死。**唯一可靠解法 = 刷新页面**（React 重新挂载，草稿自动保存，刷新后 state/DOM 恢复同步）。

### 3.2 光标定位
全选 insertText 后光标自然停在末尾，**后续 hashtag 逐个 insertText 不要重新定位光标**（重新 collapse / 鼠标点击经 Draft.js 映射会错位，内容插到标题行）。顺序 = 全选覆盖 caption → 连续 insertText `" #词"` → 等候选 → 点选。

### 3.3 位置字段
`input[placeholder="搜索位置"]`，输入地点名后候选 `div.Select__item`，真实鼠标点击选值。

## 4. 开关区（每个视频都出现，非一次性）

发布表单下方一排 `role=switch`，实测（2026-12-14 CDP 探查）语义与默认态如下：

| 开关 | 默认 | 处置 |
|---|---|---|
| 高清上传 | 开 | 不动 |
| 评论 / 复用内容 | 开 | 不动 |
| 观众控制 / 音乐版权检查 / 内容快速检查 | 关 | 不动 |
| **AI 生成的内容**（旁注 `Add this label for aigc`） | 关 | **脚本固定开**（用户 2026-12-14 拍板：封面是开拍 AI 重绘、文案 LLM 写，必须披露） |
| **披露作品内容**（品牌/商业内容披露） | 关 | **保持关**（用户 2026-12-14 拍板：自营不发商业合作） |

### 4.1 开关点击用真实鼠标

`role=switch` 的 JS `.click()` 无效，须 CDP 真实鼠标点击（同 hashtag 点选）。首次打开有「用户级首次使用」模态框挡点击，人点掉后后续不弹，脚本才可继续（2026-12-10 实测：模态框未确认时开关点不动，确认后真实鼠标一点即开）。

> 若实现时发现「披露作品内容」的实际语义与本表不符（如不是商业披露），回报 02 再定，不擅自改处置。
