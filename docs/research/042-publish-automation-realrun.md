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

## 5. recheck 关 tab（防堆 tab）—— ✅ 跑通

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
