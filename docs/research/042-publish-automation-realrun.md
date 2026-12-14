# RES-042 发布自动化真跑验收（2026-12-14 晚）

> **性质**：真跑取证（不是机制调研）—— 02 已把 §2.2/§2.3 通道钉死，本文档只记录**按 STD-009 实现后的真跑结果**与**实测中发现的偏差**。
> **实现**：`src/liveclip/publish.py` + `scripts/run_publish.py`。
> **权威手册**：[STD-009](../standards/009-tiktok-publish-sop.md)。
> **证据强度**：✅ = 本机 9222 真跑复现；⚠️ = 单次观测、未重复验证；❌ = 实测证伪。

---

## 0. 一句话结论

**正文 + hashtag 点选链路已跑通（recheck 3/3 稳定，mention=4、正文逐字一致、tab 零堆积）；定时发布未跑通**（TimePicker 是**滚轮**不是下拉，点 option 的坐标落在视口外被遮挡）⇒ **auto 模式端到端未验收**。

---

## 1. 清草稿（STD-009 §2.0）—— ✅ 跑通

**实测现象**：账号有草稿时，新开上传页弹**两个**框 —— ①「过往编辑的视频未保存。继续编辑？」② 点完第一个「放弃」后弹「放弃此次发布？」。

**实现的三条硬约束**（`dismiss_draft_modal`）：

| 约束 | 实现 | 实测 |
|---|---|---|
| 幂等收敛 | 循环评估 body，**两个关键字都消失**才算干净 | 回读 body：两个关键字均无 ✅ |
| 有界重试 | 全程 `deadline`，超时 `return False` | — |
| 失败即停 | `open_tab` / `wait_for_form` 收到 `False` 立即 `raise` | — |

**关键实现点**：按钮必须**按框定位**（在含关键字的 modal 元素内找「放弃」），全局 `find` 会选中第一个框 ⇒ 点错框 ⇒ 第二个框消不掉 ⇒ 死循环。

**清干净的判据**（实测）：

```
activeElement = DIV.notranslate public-DraftEditor-content   ← 不是 TUXModal
execCommand('selectAll') 后 selection len = 38                 ← 编辑器内容长度，不是 body 的 710
```

⚠️ **先等页面加载完再判存在性**：刚建 tab 时 `body` 为空，此时判「模态框不在」是**假阴性**（模态框是渲染完才弹的）⇒ 必须先等 `readyState=complete` 且 body 非空。

---

## 2. 填正文（STD-009 §2.2）—— ✅ 跑通，但有两条实测补丁

**通道**（与 STD-009 §2.2 一致）：真实鼠标聚焦 → `execCommand('selectAll')` → CDP `Input.insertText`。

### 2.1 补丁一：写入后必须**回读逐字校验**（不重写则静默丢字）

实测有一次 `Input.insertText` 写入后回读**少了一个「一」**（「一道一道」→「一道」），而页面**不报错**。⇒
写入后回读 `innerText`，不等就**整体重写一次**；两遍仍不等 ⇒ **报错停**（宁可不发布，也不发缺字的文案）。

> 换行差异不算差异：Draft.js 段落渲染会多出空行 ⇒ 比较前把 `\n{2,}` 折成 `\n\n`（**丢字仍会被抓出来**，字符数变了）。

### 2.2 补丁二：`execCommand('insertText')` **不能做覆盖**

实测：用它「覆盖」已有正文的结果是 **标题消失 + 正文重复**（选区被清掉，但新文本插在**光标处**）。
⇒ **覆盖只走 `Input.insertText`**；`execCommand('insertText')` 只用于 hashtag **追加**中文词（要的就是「在光标处追加」）。

### 2.3 已证伪（❌ 2026-12-14 实测）

| 通道 | 结果 |
|---|---|
| `execCommand('insertText')` 覆盖正文 | ❌ 标题消失 + 正文重复 |
| 裸 DOM Selection API（`selectNodeContents`） | ❌ EditorState 与 DOM selection 不同步 ⇒ 崩 |
| CDP `Input.insertText` 含 `#` | ❌ 只插纯文本，不触发联想（不是话题） |
| `execCommand('insertText')` 含 `#` | ❌ **崩 React「出错了请重试」**（12-14 崩溃真凶） |

---

## 3. hashtag 点选（STD-009 §2.3）—— ✅ 跑通（3/3 稳定）

**三通道**（缺一不可）：`#` → `dispatchKeyEvent{type:"char"}`；中文词 → `execCommand('insertText')`；点选 → 真实鼠标。

**实测结果**：recheck 连跑 3 轮，每轮 **mention = 4**（`#四经绞罗` `#版型` `#省` `#女装`），正文 84 字与目标逐字一致。

### 3.1 补丁：光标归位（间歇失败的根因）

实测出现过 **候选 0 个**（联想压根没弹）的间歇失败，现场：焦点在编辑器 ✅、页面未崩 ✅，但正文尾部已插入纯文本「#省」。
根因判定：**点选 mention 后光标可能落在 mention 内部** ⇒ 输 `#` 不触发联想。
⇒ `add_hashtag` 开头做**光标归位**：真实鼠标聚焦 → `execCommand('selectAll')` → `ArrowRight` 折叠选区到末尾（**不改内容**）。加了这步后连续 3 轮 3/3 稳定。

### 3.2 判据只看 `mention` 数，不看截图颜色

⚠️ **TikTok 草稿态的 mention 就是黑色普通文本**，蓝色是发布后作品页样式。判据永远看 `_mention_count()` 回读值（`span.mention` 数量）。
（2026-12-15 02 澄清：截图颜色不是判据。）

### 3.3 已证伪

- ❌ `dispatchKeyEvent` 逐字输中文：char 事件对中文无效，候选变 0。
- ❌ 用**退格**清掉没点中的纯文本再重试：会**误删前一个 mention**（mention 数从 4 掉到 3）⇒ 改为「找不到候选就报错停」。

---

## 4. 定时发布（STD-009 §2.4）—— ❌ **未跑通**

**实测结构**（与 STD-009 §2.4 的描述有出入）：

```
.Picker__root.schedule-picker  ×2   ← 日期「2026年12月14日」+ 时间「20:10」
.TimePicker__panel--columns-two     ← 滚轮面板（不是普通下拉）
  .TimePicker__column[role=listbox] ×2
      小时列：24 项 00..23
      分钟列：12 项 00,05,10,..,55（步长 5）
.TimePicker__selectionBand          ← 选中带（当前值落在带里）
```

**失败现象**：按 `[role=option]` 的 `getBoundingClientRect()` 点击目标项 —— 目标项 '12' 的坐标是 `y=44.5`，**落在视口顶部被 sticky header 遮挡的区域** ⇒ 点空 ⇒ **弹层整体关闭**、picker 文本仍是 `20:10`（值没变）。
⇒ **直接点 option 的坐标不可靠**：滚轮里不在可见区（选中带附近）的项点不到。

**待定机制**（未实现，需回 02 或另开任务）：
- 方案 A：用 CDP `Input.dispatchMouseEvent{type:"mouseWheel"}` **滚动滚轮**，把目标值滚进选中带再点；
- 方案 B：只改**分钟**（小时已是 20），避开日期 picker；
- 方案 C：改用键盘方向键（未验证 TimePicker 是否响应）。

⚠️ **连带问题**：跨天预约还需改**日期** picker（`2026年12月14日`），机制未探。

---

## 4.3 「AI 生成的内容」开关的可见性机制 —— ✅ 跑通（含一处**对 STD-009 §4.2 的实测更正**）

**背景**：02 派单要求把「AI 声明在折叠区、要先展开更多」的方向推翻（prompt-03-publish-ai-disclosure.md），改为「开关在默认可见区，只是 `<input>` 带 `height:0`」。

**03 按 prompt 改完（几何判据 input → 父容器）后真跑 ⇒ prompt 的机制描述与页面实际不符，如实记录**：

### 4.3.1 三轮真跑取证

**第一轮（按 prompt 改：几何取父容器、删掉展开逻辑）** ⇒ ❌ 全军覆没：

```
_switch_visible('AI 生成的内容')  = False
_switch_position('AI 生成的内容') = None
→ PublishError: 开关「AI 生成的内容」不可见（父容器尺寸为 0）
```

**第二轮（逐层 dump DOM 链）⇒ 找到真因**：

```
折叠态（AI 生成的内容）：
  [0] INPUT  0x0 @(0,0)  cls='Switch__input'          inline='appearance: none;'
  [1] DIV    0x0 @(0,0)  cls='Switch__content Switch__content--checked-false'
  [2] DIV    0x0 @(0,0)  cls='Switch__root'
  [3] DIV    0x0 @(0,0)  cls='jsx-1157814305 switch'
  [4] DIV    0x0 @(0,0)  cls='Tooltip__root'
  [5] DIV    0x0 @(0,0)  cls='jsx-1157814305 container'
  [6] DIV    0x0 @(0,0)  cls='jsx-1566941760 options-form'   ← disp=none ★

展开后：
  [0] INPUT  28x16 @(402,580)  cls='Switch__input'        inline='appearance: none;'
  [1] DIV    28x16 @(402,580)  cls='Switch__content …'
  …
  [6] DIV    846x249 @(301,432) cls='jsx-1566941760 options-form'  ← disp=block
```

**⇒ 真因是祖先 `options-form` 的 `display:none`**，**不是** input 的 `height:0`。
input 的内联样式**只有** `appearance: none;`（**没有** `height:0`）。
折叠态下 input 到 `options-form` **整条链全是 0×0**。

**第三轮（全部 6 个开关的折叠态可见性）⇒ 定论**：

| 开关 | 折叠态 | 隐藏祖先 |
|---|---|---|
| 高清上传 | ✅ 可见 | — |
| 音乐版权检查 | ✅ 可见 | — |
| 内容快速检查 | ✅ 可见 | — |
| **披露作品内容** | ❌ 0×0 | `options-form`（display:none） |
| **AI 生成的内容** | ❌ 0×0 | `options-form`（display:none） |
| 观众控制 | ❌ 0×0 | `options-form`（display:none） |

点「显示更多」（class `more-btn`，展开后变「收起」）⇒ 三项隐藏祖先全部变 `None`，全部可见。
**`[role=switch]` 数量恒为 6，折叠前后不变** ⇒ 「switch 数增加」不能当判据。

### 4.3.2 与 STD-009 §4.2 / prompt 的对照

| 项 | STD-009 §4.2 / prompt 描述 | 03 实测 | 处置 |
|---|---|---|---|
| input 内联 `height:0; overflow:hidden` | 有 | ❌ **没有**（只有 `appearance:none`） | **已回写 §4.2 更正** |
| 「不是折叠，开关就在可见区」 | 是 | ❌ **是折叠**（祖先 `display:none`） | 同上 |
| 几何判据取父容器 `Switch__content` | 要 | ✅ **采纳**（展开后 input 与父容器同为 28×16，取父容器更稳） | 代码已改 |
| 仍需先展开「显示更多」 | 不需要 | ✅ **需要**（折叠态父容器 rect=0，点不到） | **保留展开逻辑**（prompt 的方案 B） |
| 判据 = 可见性，不是 switch 数 | 隐含 | ✅ 实测 switch 数恒 6 | 代码已改 |
| AI 声明开不了必须报错停 | 要 | ✅ 保留 | 代码已改 |

### 4.3.3 最终实现（03 落地的方案）

- `_switch_position` / `_switch_visible`：几何与可见性判据 `s` → **`s.parentElement`**（`Switch__content`）；可见性 = 父容器 rect 的 `w>0 && h>0`。
- `expand_more_section`：**保留**（方案 B）—— 第一步 `_switch_visible("AI 生成的内容")` 直接返回 True（已展开）就跳过展开；折叠态才去找「显示更多」。
- `apply_switch_policy`：先展开 → 逐个 `_switch_visible` → `set_switch` → **终检 AI 声明必须为 True**（不达标 `PublishError`）。
- 顺带修：`read_form` 的文案查找只上溯 **6 层**（AI 声明标签层级更深 ⇒ 回读 `switches` 拿到空 dict ⇒ recheck 回显「开关：」空白）⇒ 改 **8 层**，与 `_switch_position`/`_switch_state` 对齐。

### 4.3.4 真跑验收

**recheck 端到端（3 轮全绿）**：

```
话题：4 个 mention —— #四经绞罗, #版型, #省, #女装
开关：
  高清上传 = 开          ← 默认态，未误动
  披露作品内容 = 关       ← 目标态
  AI 生成的内容 = 开      ← 目标态 ★（披露红线）
  观众控制 = 关
  音乐版权检查 = 关
  内容快速检查 = 关
status = pending（已停在点发布前）
```

**负向用例 3/3 全部报错停**（不静默跳过）：

| 负向 | 结果 |
|---|---|
| 找不到开关（改 label） | ✅ `PublishError: 找不到开关「不存在的开关」—— 页面结构变了` |
| 「显示更多」入口被藏 | ✅ `PublishError: 找不到「显示更多」折叠入口 —— AI 声明开关在里面，展开不了就等于不披露就发（红线）` |
| 展开后 AI 开关仍不可见（模拟祖先 `display:none`） | ✅ `PublishError: 点了「显示更多」但「AI 生成的内容」仍不可见 —— 不披露 AI 就发是红线，报错停` |

**tab 不堆积**：recheck 成功后 upload tab 恒为 0（调试脚本残留的 tab 已手工清）。

⚠️ **一处既有的间歇问题（非本轮引入）**：hashtag「省」偶发「候选 0 个」（本轮 3 轮里中 1 轮）。现场诊断显示焦点正常、页面未崩、纯文本「#省」已插入 ⇒ 联想未触发。已知的缓解是**光标归位**（`selectAll` + `ArrowRight`），但仍非 100%。⇒ 记入 §6 待办第 6 条。

---

---

## 5. recheck 关 tab（防堆 tab）—— ⚠️ **本节口径已被推翻（2026-12-15）**

> **⚠️ 本节结论已作废，勿据此改代码。**
> **作废原因**：关 tab 的动机是「调试时反复跑，每跑一遍留一个 tab（现场堆到 10 个）」，
> 但**这跟 recheck 的语义直接矛盾** —— recheck 存在的意义就是「表单填好、停在点发布前、
> **等人点发布**」⇒ **tab 关了人根本点不了**。
> **现行口径**（见 [STD-009 §2.5](../standards/009-tiktok-publish-sop.md) 与
> [RES-043](043-real-publish-hashtag5-cover-basis.md) §5）：**recheck 成功后默认保留 tab**
> （只断 WS 连接）；嫌堆积时显式 `--close-tab` / `--close-old-tabs`。
> 下方原文保留仅作**来龙去脉**记录。

**现象**：recheck 成功后不关 tab ⇒ **每跑一遍留一个 tab**（现场堆到 10 个）。
⇒ `recheck` 成功分支 `return` 前 `close_tab()`；**auto 分支不能关**（点发布 + 读 `video_id` 要在同一个 tab）。

**实测**：清理现场（0 个残留）→ 连跑 3 轮 recheck，每轮 mention=4、**跑完 upload tab 恒为 0** ✅。

---

## 6. 未完成 / 待办

| # | 项 | 状态 | 备注 |
|---|---|---|---|
| 1 | 定时发布滚轮机制 | ❌ 未通 | §4；auto 端到端的前置 |
| 2 | `auto --confirm` 端到端（点发布 + 回读 `platform_video_id`） | ⏸ 未跑 | 依赖 #1；且属真实写操作，需人授权 |
| 3 | 「回读失败 → `SUBMITTED_UNVERIFIED`」负向验收 | ⏸ 未跑 | 依赖 #2 |
| 4 | 幂等判重的 `source_sha256` | ⚠️ 本条数据为空 | `_packaged/_raw/` 里没有开拍原片 ⇒ 判重退化，CLI 已显式提示 |
| 5 | hashtag 词源「固定 5 格」 | ➖ 不在此范围 | 属 copy 环节（`prompt-03-hashtag-fixed5.md`） |
| 6 | hashtag 联想偶发不触发（「省」等） | ⚠️ 间歇 | §4.3.4；3 轮里中 1 轮，焦点正常但候选 0 个；缓解=光标归位，仍非 100% |

## 7. 补测清单（交 04/05，本轮不写测试）

1. `dismiss_draft_modal`：两框都在 ⇒ 点两次；body 两个关键字都消失才返回 True；`discard=False` ⇒ 抛错。
2. `dismiss_draft_modal`：点不掉 ⇒ 超时返回 False（**有界**，不无限循环）。
3. `open_tab`：dismiss 返回 False ⇒ 抛错停（**不继续跑**）。
4. `set_caption`：回读不等于目标 ⇒ 重写一次；两遍不等 ⇒ 抛错。
5. `set_caption`：换行差异（`\n\n\n` vs `\n\n`）⇒ 视为一致；**丢字 ⇒ 视为不一致**。
6. `add_hashtag`：候选 0 个 ⇒ 抛错停（**不退格**、不重试开新 tab）。
7. `add_hashtag`：mention 数 +1 才算成功；点了候选但没 +1 ⇒ 抛错。
8. `run()`：mention 数 ≠ hashtag 数 ⇒ 抛错，**不点发布**。
9. `run_publish.py`：recheck 成功 ⇒ tab 被关；auto 成功 ⇒ tab 保留。
10. `run_publish.py`：`PublishError` ⇒ `close_tab()` 被调用（不留残 tab）。
11. `run_publish.py`：账本已有 `succeeded`/`submitted_unverified` ⇒ 跳过（不重复发布）。
12. `select_file`：页面已显示该文件名 ⇒ **不重复注入**（幂等）。
