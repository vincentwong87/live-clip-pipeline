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

⚠️ **不要用退格去清「没点中的纯文本 #词」再重试**（2026-12-14 真跑）：退格会**误删前一个 mention**（实测 mention 数 4→3）。⇒ 失败处置见 §2.3.1（**重试一次 + 退化 recheck，不再报错停**）。

**验证**：回读 `[contenteditable=true]` 里 `span.mention` 数量 = hashtag 数量；词无现成话题时第一个候选显示「添加」（点它 = 新建话题，同样生效）。
⚠️ **判据只看 `mention` 数，不看截图颜色** —— TikTok **草稿态的 mention 就是黑色普通文本**，蓝色是发布后作品页的样式。

### 2.3.1 hashtag 失败处置 = 重试一次 → 退化为 recheck（2026-12-15 用户拍板，T55 容错）

**不深挖 T55 根因**（候选「存在但点击不生效」，偶发约 1/3），靠容错兜住：

1. **自动重试一次**：整个 hashtag 点选流程（光标归位 → 输 `#` → 输中文词 → 等候选 → 点选）**重新走一遍**。⚠️ 重试前先清掉第一次残留的纯文本 `#词`（**不能退格**——会误删前一个 mention，见上方；用安全方式清，如重新聚焦后选中残留文本再删）。
2. **仍失败 → 退化为 recheck**：**不点发布**（**auto 模式也强制如此**）、停在点发布前、账本写 `pending` 交人。**红线**：绝不「带 hashtag 不对的正文」点发布——这是对旧「报错停」fail-stop 的升级：从「整条失败」改为「部分失败交人」（正文已填好，人可以补 hashtag 再点）。
3. **判据**：回读 `span.mention` 数 ≠ 预期 hashtag 数 ⇒ 触发退化（`run_publish._publish_one` 的 mention 校验，auto 模式也**强制不点发布**，不因 `--confirm` 放行）。

> 落点：ADR-042 决策 7；实现改动两处 —— `add_hashtag`（失败重试一次，还失败返回 False 不 raise）+ `_publish_one`（mention 校验升级为「auto 也强制不点发布」）。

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

⚠️ **recheck 成功后默认【保留 tab】**（2026-12-15 用户实测纠正，**口径已翻**）：之前这里写「必须关 tab」，理由是「调试时反复跑会堆到 10 个 tab」——**但这跟 recheck 的语义直接矛盾**：recheck 存在的意义就是「表单填好、停在点发布前、**等人点发布**」⇒ **tab 关了人根本点不了**。
⇒ **默认行为**：只断 CDP WS 连接（`publisher.close()`），**tab 留在浏览器里**等人点发布。
⇒ **嫌 tab 堆积**（调试场景）：显式加 `--close-tab`（本条跑完就关），或下次跑之前加 `--close-old-tabs`（**开新 tab 前**清掉所有遗留上传页 tab —— ⚠️ 会连人正在编辑/正要点的那个一起关掉，确认没人手在点再用）。
⇒ **auto 分支照旧关 tab**：点发布 + 读 `video_id` 都在同一个 tab 上，读完就没必要留。
⇒ **失败分支（recheck）= 人工兜底，脚本不做任何自动动作**（2026-12-15 用户口径：「recheck 情况下，失败就由人工兜底，不用做什么的其实」）：**不关 tab**（那个 tab 正是人要接手的那一个 —— 可能已填好正文/部分 hashtag，可直接在页面上补完再点）、**不重试**、**不清场**。
  - **auto 模式不同**：它带 `--confirm` 授权（无人值守），失败必须收干净（关掉本条新开的 tab），否则下次重试在脏状态上叠加。
  - tab 堆积由显式 `--close-old-tabs` 解决。

⚠️ **上传页不刷新**（§3.1）：需要重置状态就**关页重开**。

### 2.6 点发布后、记账前的崩溃窗口（人工兜底，方案 b）

**动作顺序**（`run_publish._publish_one` → 主流程 `_record`）：
1. `click_publish()` 点发布 —— **唯一不可逆外发动作**
2. `read_video_id()` 回读视频 ID（回读不到 → `SUBMITTED_UNVERIFIED`，已有「先去后台确认」提示）
3. return result → 主流程 `_record()` 记账落盘 `upload.json`

**崩溃窗口** = 从 `click_publish()` 成功、到 `_record()` 落盘之间。若此间进程被 kill（断电 / 崩溃），视频已发布但账本无记录 ⇒ 下次重跑会**重复发布**。

**为什么不加机制**：单人使用，窗口只有发布流程最后几秒、概率极低。为此加「PENDING 预写」会引入状态机复杂度，是过度工程（用户 2026-12-21 拍板 **方案 b：人工兜底**）。

**人工兜底流程**（发布脚本若在此窗口崩溃）：
1. 去 Seller Center 后台 `/tiktokstudio/content`，按标题确认该条是否已发布。
2. **已发布** → 补账本：直接跑对账回填 `reconcile_upload.py`（§5），或手工在 `upload.json` 补一条 `SUCCEEDED` 记录。
3. **未发布** → 直接重跑。

> 辅助：`_publish_one` 在点发布前会打印一条提示（指向本节），崩溃时看日志即可定位到这个窗口。

## 3. 三个坑

### 3.1 Draft.js state/DOM 不同步
根因 = 用裸 DOM Selection API 操作 Draft.js，或 `execCommand('insertText')` 含 `#` 时崩 ⇒ state 与 DOM 脱节 / 崩 React「出错了请重试」。
**解法 = 按通道分工**（§2.2 / §2.3）：全选走 `execCommand('selectAll')`、正文写入走 CDP `Input.insertText`、hashtag 的 `#` 走 `dispatchKeyEvent`、中文词走 `execCommand('insertText')`。
⚠️ **不要「刷新页面」恢复**——12-14 用户指示上传页**不刷新**（刷新弹「过往编辑的视频未保存」模态框挡住一切交互）；需要重置状态就**关页重开**。

### 3.2 光标定位
`execCommand('selectAll')` + `Input.insertText` 覆盖正文后光标自然停在末尾。hashtag 逐个点选时**不要重新点击编辑器定位光标**（重新点击会把光标带到点击处、插到正文中间）；点选后光标停在话题末尾的空格后，直接继续输下一个 `#`（§2.3 空格规则）。

### 3.3 位置字段
`input[placeholder="搜索位置"]`，输入地点名后候选 `div.Select__item`，真实鼠标点击选值。

默认值 = 账号级配置 `[steps.upload].location`（**当前 `"滨海湾"`**）+ `[steps.upload].location_expect`（**`"滨海湾"`**）。**换账号改配置零改代码**；留空 = 不填位置（位置字段本身可选）。

⚠️ **三条实测钉死的机制**（2026-12-15）：

1. **查询串用中文目标名，别用英文别名** —— 位置联想是**增量前缀匹配**：输入英文 `"Marina Bay"` ⇒ 候选全是 POI 名（「滨海湾金沙酒店」/「Marina Bay Sands Garden Park」…），**中文区域名「滨海湾」压根不出现**；输入中文 `"滨海湾"` ⇒ **首条就是「滨海湾」**（连测 5 轮 **5/5 稳定命中首位**）。
2. **清空必须用 JS setter + `input`/`change` 事件** —— **退格无效**（退格只删*光标处那一个字*，而光标留在开头 ⇒ 退 4 轮只少 1 个字符）；CDP 的 `Meta+A` 在普通 `<input>` 里也**选不中**（那是 Draft.js 的 `execCommand('selectAll')` 通道才有的行为）。⇒ `Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set` + 手工派发事件，实测**一次清空成功**。
3. **输入前光标要归位到末尾** —— `Input.insertText` 插在**光标处**，光标留在开头会把词插反（实测把查询串搞成 `Marina Bay xMaMarina Bay…`，候选集直接失真）⇒ `el.focus()` + `setSelectionRange(n, n)`。

⚠️ **候选必须按文本精确匹配（`location_expect`），不取第一条** —— 候选顺序会随相关性/热度变 ⇒「取第一条」是**不确定落点**（实测同一查询不同轮次首条不同）。**匹配不上 ⇒ 留空不填**，**绝不静默退化成第一条**。

⚠️ **位置是「尽力而为」，任何一步失败都留空、不卡发布**（2026-12-15 用户口径：「如果找不到固定的，就留空」）—— 位置字段本身可选，**不值得为它把整条发布卡死**。失败路径：找不到输入框 / 尺寸为 0 / 清空失败 / 候选匹配不上 / 点选后回读为空 ⇒ **一律留空 + 打印警告**，其余动作照常。
（⚠️ **与「AI 生成的内容」开关不同**：那个不披露就是**红线**，必须报错停。）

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

### 4.2 「更多」折叠区（2026-12-15 实测定论）

**「AI 生成的内容」「披露作品内容」「观众控制」三个开关在「显示更多」折叠区里**，不在默认可见那一排（默认可见的是高清上传 / 音乐版权检查 / 内容快速检查）。

折叠态下，这三项的祖先 `jsx-… options-form` 是 `display:none` ⇒ 整条链（`<input>` → `Switch__content` → `Switch__root` → … → `options-form`）**全部 0×0**，点不到。点「显示更多」（class `more-btn`，展开后变「收起」）后，input 与父容器同为 28×16，才可点。

**三条硬约束**：

1. **先展开「显示更多」**：折叠态父容器 rect = 0，点不到；`apply_switch_policy` 前置调 `expand_more_section()`。
2. **判可见性 / 找点击坐标必须用父容器 `Switch__content` 的 rect，不能用 `<input>` 本身** —— 展开后两者重合，但取父容器最稳（`_switch_state` 已用父容器 class 判 checked，与之配套）。
3. **判据是可见性（父容器 `w>0 && h>0`），不是「switch 数」** —— `[role=switch]` 数量**恒为 6**，折叠前后不变。

**红线**：`apply_switch_policy` 找不到 / 开不了「AI 生成的内容」开关必须 `PublishError` **报错停**，不得静默跳过 —— 否则等于「不披露 AI 就停在点发布前」，违反「必须披露」的拍板。

> 更正留档：本节初版（02，2026-12-15 早）误判「不是折叠、input 带 `height:0`」，被 03 真跑实测推翻（取证见 [RES-042 §4.3](../research/042-publish-automation-realrun.md)）——真因是祖先 `options-form` 的 `display:none`。**结论层（必须展开、几何取父容器、报错停）始终未变**。

> 若实现时发现「披露作品内容」的实际语义与本表不符（如不是商业披露），回报 02 再定，不擅自改处置。


---

## 5. 对账回填（recheck 的第三段）

recheck 是三段式（ADR-042 决策 6）：**批量预填 → 人点发布 → 对账回填**。人点发布后账本停 `PENDING`，缺「回填 `platform_video_id` + `SUCCEEDED`」这一步 ⇒ 幂等只拦 `SUCCEEDED`/`SUBMITTED_UNVERIFIED`、**不拦 `PENDING`** ⇒ 重跑会重复预填，且 `video_id` 缺失断掉 D-3 的依据。

### 5.1 命令

```bash
uv run python scripts/reconcile_upload.py --ledger data/ledger/upload.json --account <账号>
```

`--dry-run` 只打印不写账本。

### 5.2 匹配键 = **title**（不是款号）

- 账本 `UploadRecord` 有 `style_code` 但**没有 title** ⇒ 已补字段（`to_dict`/`from_dict` 同步，老账本兼容读空串）。
- 作品列表（`/tiktokstudio/content`）每条 `<a href="/@账号/video/<19位ID>">`，**链接文本 = 标题 + 描述 + hashtags 拼接**，**不含款号**。
- ⇒ `style_code` 在作品列表里找不到 ⇒ **唯一可行的桥梁是 title**。
  （⚠️ ADR-042 决策 6 原文写的「style_code 回退标题」有瑕疵 —— 只能按标题。）

### 5.3 三条红线

1. **匹配不上 ⇒ 保持 `PENDING` + 列出交人**，绝不猜（回填错了 = 账本说谎 ⇒ 影响后续判重与 D-3 删除回填）。
2. **唯一性存疑（匹配到多条）⇒ 不回填**，列出交人（同名作品可能是重发或改标题再发）。
3. **标题太短会误匹配** —— 标题是链接文本的**前缀**（「上新」能命中一堆）⇒ 最短 **8 字**，不够则直接判「无法匹配」。

### 5.4 ⚠️ 标题的权威来源是**成片 meta**，不是账本

账本里的 title 由 recheck 写入，而 **recheck 可能失败**（hashtag 联想间歇不触发，台账 T50）⇒ 失败的记录**根本没写进账本** ⇒ 账本里那条老记录的 title 仍是空。
⇒ 对账时从 `_packaged/<key>.json` 的 `title` 补（剪辑台账 `edited.json` 用 `sku` 把 key 对上款号）。

### 5.5 实测（2026-12-15）

真实作品列表上：标题「马面裙的宋锦山水纹是织出来的」→ **唯一命中** `7717550030629997830`；不存在的标题 → **0 命中**。端到端（注入探针记录跑真回填）→ 正确回填 `SUCCEEDED` + `video_id`，匹配不上的正确保持 `PENDING` 列出交人。
