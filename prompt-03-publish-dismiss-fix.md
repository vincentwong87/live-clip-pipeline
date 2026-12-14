# 交 03：发布自动化「清草稿」健壮性修复（幂等收敛 + 失败即停）

## 定性（先看清楚这是什么问题）

这是**代码健壮性修复**，不是新功能，机制早就探明（STD-009 §2.0 已写死）。一句话概括需求：

> **发现草稿态 → 点放弃 → 干净后才继续；点不干净就报错停，绝不无限重试。**

现状是 `dismiss_draft_modal` 点一次「放弃」就返回、关不干净第二个框，上层又忽略返回值 + 无限 `continue`，三处叠加成死循环。

## 现象

03 跑发布时反复「开页弹『是否放弃』→ 重试」，现场堆 5 个 upload tab 全卡在「文件已上传 18.07MB、但 caption 还是文件名」。

## 根因（已连 9222 探明，别重新调研）

`dismiss_draft_modal` 只处理**第一种**模态框「过往编辑的视频未保存」，点一次「放弃」就 `return True`。但 TikTok 点完这个「放弃」后，会**再弹第二个「放弃此次发布？」确认框**（「放弃」动作的二次确认中间态，见 STD-009 §2.0）。

这个第二个框没被处理，一直挡在页面上，后果链：

1. 第二个框吃掉焦点 ⇒ `_focus_editor` 点编辑器时 `activeElement` 一直是这个 `TUXModal`；
2. `execCommand('selectAll')` 全选的是 body 全文（710 字符），不是编辑器内容（38 字符）；
3. `insertText` 全落空 ⇒ `set_caption` 回读仍是文件名 ⇒ 抛「caption 写入失败」；
4. 上层重试又开新 tab → 又弹草稿 → 又点一次放弃 → 二次确认框又留下 → 死循环。

## 健壮性总纲（三条硬约束，本次修复的目标）

1. **幂等收敛**：`dismiss_draft_modal` 返回时必须保证页面**干净**——body 里既无「过往编辑的视频未保存」也无「放弃此次发布」。不满足就继续点，直到两个判据都消失，或超时。
2. **有界重试**：所有「点放弃」循环必须有明确 `deadline`，超时 `return False`，**绝不无限循环**。
3. **失败即停（fail-stop）**：dismiss 失败/超时时，上层**必须报错停**，不能忽略返回值继续往下跑，更不能「重试开新 tab」（开新 tab 只会让草稿框越堆越多）。

## 修复（三处一起改，缺一不可）

### 改点 1：`dismiss_draft_modal` 改成「循环点放弃直到干净」

把「点一次放弃就 return」改成「循环评估 body → 点对应框的放弃 → 重新评估」，核心伪代码：

```python
def dismiss_draft_modal(self, *, discard=True, timeout=15.0):
    self._wait_page_ready(timeout=30.0)   # 已有，保留
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = self.evaluate("document.body ? document.body.innerText : ''")
        has_draft  = "过往编辑的视频未保存" in body
        has_abandon = "放弃此次发布" in body
        if not has_draft and not has_abandon:
            return True        # 两个判据都消失 ⇒ 干净，收敛成功
        if not discard:
            raise PublishError("页面弹着草稿/确认模态框 —— 不自动丢弃你的草稿（--discard-draft 才丢）")
        # 优先点【当前挡路】的框：二次确认框在最上层，先处理它；
        # 否则处理草稿恢复框。点掉后两个框一起消失（实测）。
        keyword = "放弃此次发布" if has_abandon else "过往编辑的视频未保存"
        pos = self._find_discard_button_in_modal(keyword)
        if not pos or float(pos.get("w", 0)) <= 0:
            time.sleep(0.5)
            continue
        self.click(pos["x"], pos["y"])
        time.sleep(1.0)
        # 不 return，回到循环顶部重新评估，直到两个判据都消失
    return False   # 超时（有界重试的边界）
```

### 关键：按钮必须「按框定位」，不能全局 find

两个框**都有「放弃」按钮**，`document.querySelectorAll('button')` 全局 `find(innerText==='放弃')` 会选中第一个（草稿恢复框的），点错框 → 二次确认框消不掉 → 继续死循环。

`_find_discard_button_in_modal(keyword)` 的正确写法（在框内找）：

```js
(() => {
  const modals = [...document.querySelectorAll('.TUXModal, [class*=modal]')];
  const m = modals.find(m => (m.innerText || '').includes(KEYWORD));
  if (!m) return '';
  const b = [...m.querySelectorAll('button')].find(x => (x.innerText || '').trim() === '放弃');
  if (!b) return '';
  const r = b.getBoundingClientRect();
  return JSON.stringify({x: r.x + r.width/2, y: r.y + r.height/2, w: r.width, h: r.height});
})()
```

> 若 `dismiss_draft_modal` 复用现有内联 JS，把它抽成一个私有 helper 方法也行，但**必须保留「按框定位」语义**，不能退回全局 `find`。

### 改点 2：`open_tab` 检查 dismiss 返回值（失败即停）

第 196 行现在是 `self.dismiss_draft_modal(discard=discard_draft)`，返回值被丢。改成：

```python
if not self.dismiss_draft_modal(discard=discard_draft):
    raise PublishError(
        "清草稿超时 —— 页面还有模态框残留，报错停，不继续（避免越开越多 tab）"
    )
```

### 改点 3：`wait_for_form` 里的草稿分支改成「收敛 + 失败即停」

第 509-511 行现在是检测到「过往编辑的视频未保存」就 `dismiss` + `continue`。改成：

1. 检测关键字**两个都要认**：`过往编辑的视频未保存` 或 `放弃此次发布`；
2. 调 `dismiss_draft_modal` 后**检查返回值**：返回 False 就 `raise PublishError` 报错停，**不 continue**；
3. 返回 True 才 `continue` 重新评估表单。

## 验证要点（改完自测）

1. 账号里有草稿时跑一次，日志应看到**两次「放弃」点击**（草稿框 + 二次确认框），不是一次；
2. 点完两个框后回读 body：既无「过往编辑的视频未保存」也无「放弃此次发布」；
3. `_focus_editor` 点击编辑器后，`document.activeElement` 应变 `public-DraftEditor-content`（不是 `TUXModal`）；
4. 随后 `execCommand('selectAll')` 选区长度 ≈ 编辑器内容长度（文件名 38 或 caption 长度），**不是几百**；
5. **故意留一个草稿**再跑一次，确认：不重试死循环、tab 不被越堆越多、dismiss 成功返回 True 后流程正常走完；
6. **负向**：人为让 dismiss 超时（或挡住二次确认框不点），确认 `open_tab` / `wait_for_form` **报错停**，而不是继续跑或开新 tab。

## 不改的边界

- 不碰 §2.2 填正文、§2.3 hashtag 点选、§2.4 定时、§2.5 点发布的通道分工（那部分已钉死，是对的）；
- 不碰「失败关 tab」和「注入幂等」（已实现，保留）；
- 不碰上层 `upload.py` 的重试调度逻辑（本次只把 dismiss 收敛 + 失败即停做对，死循环从根上断掉）；
- 不新增「刷新页面」逻辑（上传页不刷新，用户指示，见 STD-009 §3.1）。

## 参考

- 机制权威：STD-009 §2.0（「二次确认中间态」的正确序列 + 按框定位按钮）。
- 现场实锤：2026-12-14 03 跑出 5 个 upload tab 全卡「放弃此次发布？」框；点掉后页面恢复、编辑器可聚焦、选区 38（正常）。
- 本次定性：**健壮性修复**（幂等收敛 + 有界重试 + 失败即停），不是机制调研，不需要回 02。
