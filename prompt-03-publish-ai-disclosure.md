# 交 03：AI 生成声明开关 —— input height:0 误判修复（推翻「折叠区」方向）

## 一句话

之前「AI 声明在『更多』折叠区、要先展开」的方向**错了**（02 也错，已回改 STD-009 §4.2）。真相：**「AI 生成的内容」开关就在默认可见区**，只是它的 `<input>` 元素带内联 `style="height:0; overflow:hidden"`（TikTok 把 aria 绑定和视觉渲染分离——input 只做无障碍，**视觉开关是父容器 `Switch__content`**，实测 `28×16` 可见）。你现在的 `_switch_visible` / `_switch_position` 用 input 本身的 `getBoundingClientRect()` 判可见性/找坐标，对「AI 生成的内容」恒得 height=0 ⇒ 误判「不可见」⇒ 走「展开折叠区」⇒ 找不到入口 ⇒ **绕圈**。

## 权威机制（STD-009 §4.2，已按实测回改）

- 发布表单下方 **6 个 `role=switch` 全在默认可见区**（高清上传 / 评论 / 复用内容 / 观众控制 / 音乐版权检查 / 内容快速检查 / **AI 生成的内容** / **披露作品内容**），**没有「AI 声明在折叠区」这回事**。
- 「AI 生成的内容」的 `<input>` 是 `height:0; overflow:hidden`（aria 隐藏实现），**真实可点的开关是父容器 `Switch__content`**。
- 开关点击必须真实鼠标（JS `.click()` 无效，§4.1）；读状态用父容器 class（`Switch__content--checked-true/false`），这个你已写对。

**02 已实测背书（2026-12-15 真实鼠标）**：点父容器中心 `(x=416, y=646)` ⇒ 开关 `checked-false → checked-true` 一次成功。可见性/坐标只要落到**父容器**就能通。

## 改动（只碰 `src/liveclip/publish.py` 开关区）

### 核心：几何从 input 改到父容器

`_switch_visible` 和 `_switch_position` 里，`s.getBoundingClientRect()` 的 `s`（`role=switch` 的 `<input>`）换成**父容器 `s.parentElement`**（即 `Switch__content`）。两处都改：

1. **`_switch_visible(label)`**：可见性判据 = `s.parentElement.getBoundingClientRect()` 的 `height>0 && width>0`。改了之后「AI 生成的内容」会正确返回可见（父容器 28×16）。
2. **`_switch_position(label)`**：中心坐标 = 父容器 rect 的 `x+w/2, y+h/2`。改了之后点击落点正确（父容器中心），能一次点中。

### 连带：`expand_more_section` 可以整个退掉

「AI 声明在折叠区、要先展开」这个假设不成立。两个选择（**推荐 A**）：

- **A（推荐）**：删掉 `expand_more_section` 的调用和整个函数；`apply_switch_policy` 里直接 `_switch_visible` → `set_switch`。因为 AI 声明本来就在可见区，展开是无用功，留着只会再次踩 input-height-0 的坑。
- **B（保守）**：保留函数，但改判据为父容器 rect；则 `expand_more_section` 第一步 `if self._switch_visible(...)` 会直接返回 True（已可见），不再去找「显示更多」。

### 保留：`apply_switch_policy` 的报错停红线（你已改对）

「AI 生成的内容」找不到 / 开不了 ⇒ `raise PublishError`（不静默跳过）——这条你已经写对，保留。「披露作品内容」保持关（默认关，确认存在即可，不用点）。

## 边界（不要碰，已验证对）

- `dismiss_draft_modal` / `close_tab` / `fill_caption` / `add_hashtag`（三通道+光标归位+mention 判据）/ `set_schedule` —— 都已闭环，**别改坏**。
- hashtag 词源「固定 5 格」属 copy 环节，**本次不动**。

## 验证要点（改完自测）

1. `_switch_visible("AI 生成的内容")` 在**不展开任何东西**的前提下返回 `True`（父容器 28×16 可见）。
2. `apply_switch_policy` 跑完，`read_form()` 回读 `switches["AI 生成的内容"] == true`、`switches["披露作品内容"] == false`。
3. 真实鼠标点一次父容器中心即开（不反复点、不进「展开折叠区」分支）。
4. 故意让开关找不到（临时改 label）⇒ 报错停，不是静默 False。
5. 其余开关（高清上传等）不被误动；recheck 成功后 upload tab 恒为 0。

## 交付

- 改完 commit（feature 分支可自主 commit / push）。
- 不写测试（补测清单交 04/05）。
- 真跑一轮 recheck，把 `read_form()` 回读的 `switches` + `switch_visible` 完整贴回来，我确认「AI 生成的内容 = true」后才算验收。
