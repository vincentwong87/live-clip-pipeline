# 03 交接：发布自动化落代码（CDP + mode auto/recheck）

## 目标

把 TikTok Studio 发布链路从「半自动 + 会话手搓」落成正式代码：**选文件 → 填表 → 定时 → 点发布 → 回读回填**，并支持 `recheck` / `auto` 两个 mode。**机制已全部探明，照 STD-009 实现，不再重新调研。**

## 权威文档（照抄，勿重调研）

| 文档 | 定位 | 怎么用 |
|---|---|---|
| [STD-009](../docs/standards/009-tiktok-publish-sop.md) | 五个动作的**机制唯一权威** | 代码照它逐条实现（选文件注入 / Draft.js 填值 / hashtag 点选 / 定时 portal / `--confirm` 才点发布） |
| [ADR-042](../docs/adr/042-upload-mode-auto-recheck.md) | 发布 mode 方案 + auto 兜底 | mode 语义、放行权、回读判据照它 |
| [ADR-015](../docs/adr/015-uploader-semi-auto.md) | **决策 1/3 已 supersede**，决策 2/4/5/6/7/8 仍有效 | 幂等（原片 hash）、`SUBMITTED_UNVERIFIED`、回读判据等照旧 |
| [RES-009](../docs/research/009-file-input-cdp-injection.md) | 选文件注入的实测证据 | `DOM.setFileInputFiles` 三个坑（`suppress_origin` / 隐藏 input / 注入后销毁） |

## 任务清单

1. **新建 CDP 自动化模块**（建议 `src/liveclip/publish.py`，文件名自定），连 `localhost:9222`，不负责起 Chrome / 登录（连不上报错提示人工，STD-009 §1）。
2. **五个动作**逐条落：
   - 选文件：`DOM.setFileInputFiles` 注入隐藏 `<input type="file" accept="video/*">`
   - 填 caption 正文：见下方「待验证点」
   - hashtag 点选：输入 `#词` → 等约 2.5s 候选 → **真实鼠标点击** `div.hashtag-suggestion-item`（role=option）；JS `.click()` / Enter 无效
   - 定时发布：点 innerText 精确「预约发布」的 `label` → 弹层挂 body（`aria-controls` 指 id）→ 两个 `[role=listbox]` 选小时/分钟
   - 点发布：`recheck` 停在点发布前回显表单；`auto` 带 `--confirm` 才点 `button` innerText 精确「预约发布」
3. **mode 参数**：`--mode recheck|auto`（默认 recheck）+ `--confirm`（auto 模式点发布才用）。
4. **回读回填**：发布后回读 `platform_video_id` → 调 `record_upload.py` 的既有回填逻辑；回读失败 → `SUBMITTED_UNVERIFIED`，零自动重试。
5. **CLI 入口**（建议 `scripts/run_publish.py`）：读成片元数据（title/description/hashtags）→ 调 publish.py → 回读回填。
6. **config**：`[steps.upload]` 加 `mode` 字段（默认 `"recheck"`）。
7. **开关区处置**（照 STD-009 §4 新版）：`role=switch` 用真实鼠标点击 —— **「AI 生成的内容」固定开**（封面是开拍 AI 重绘、文案 LLM 写，必须披露）、**「披露作品内容」（商业）保持关**；其余（高清上传/评论/复用内容/观众控制/音乐版权检查/内容快速检查）保持默认不动。

## ⚠️ 一个待验证点：填 caption 正文的「清空 + 覆盖」

这是**唯一**机制尚未锁定的环节。STD-009 §2.2 的结论与 12-14 实测**互相矛盾**，两方证据如下，你要对比验证后锁定一个稳定实现，**并回写 STD-009 §2.2**（别让它继续打架）：

**STD-009 §2.2（12-10 结论）**：Selection API 手动全选（`range.selectNodeContents(ed)` + `sel.addRange(range)`）→ `Input.insertText` 覆盖；`execCommand('selectAll')` 和 `Meta+A` 都无效。

**12-14 实测（本会话亲手测）**：
- Selection API 全选 → **没生效**（insertText 追加到默认文件名后）
- `Input.dispatchKeyEvent` Meta+A → 没触发全选
- `execCommand('selectAll')` → **生效**（有选区，删掉 205 字符）
- 但 `execCommand('delete')` → **破坏 Draft.js state，React 崩溃「出错了请重试」**

**给你的验证方向**（按序试，别重复踩坑）：
1. 先试 STD-009 的 Selection API 法，重点补「focus 时序」——疑似 12-14 是 focus 未落到位导致选区没被 Draft.js 认（先 `ed.focus()` 再 selectNodeContents，或通过 CDP 真实点击先让焦点进编辑器）。
2. 若 Selection API 仍不稳，试 `execCommand('selectAll')` 后**直接 `Input.insertText` 覆盖**（insertText 替换选区，**不要** `execCommand('delete')`——delete 是崩溃源）。
3. 无论哪种，跑通后回写 STD-009 §2.2，把「哪个有效哪个无效」改成与实测一致。

caption 正文写入的内容 = title + 换行 + description + 换行 + hashtags（顺序见 STD-009 §3.2，hashtag 逐个 insertText 后点选）。

## 复用现有代码（勿重写）

- `upload.py` 的账本 / 幂等 / `build_records` / `SUBMITTED_UNVERIFIED`（ADR-015 决策 6）
- `record_upload.py` 的回填入口
- `list_replays.py` 的 CDP 连接写法（websocket + `suppress_origin=True` + `Runtime.evaluate`）

## 红线 / 边界

- **不写测试**（补测清单列出来交 04/05）
- **不碰上游** match / cover / 文字侧，只做发布环节
- **不脱浏览器直调业务 API**（ADR-015 决策 7 仍成立）
- **发布留 HITL**：`recheck` 默认停；`auto` 必须有决策 4 的三道兜底（回读逐字验证 + title 非空 + 发布前截图留档），缺一不可
- 一次性动作（AI 生成内容开关、首次使用模态框）归人，不脚本化（STD-009 §4）

## 验收基准

- `recheck`：完整跑「选文件→填表→定时→停在点发布前」，回显表单内容与载荷逐字一致，hashtag 是 tag 结构（`mention` 数 = 有效话题数），人确认后回读回填 `platform_video_id`。
- `auto`：`--mode auto --confirm` 跑通，AI 点发布，回读回填成功。
- 两 mode 都验「回读失败 → SUBMITTED_UNVERIFIED」路径。
- 跑完后：STD-009 §2.2 已回写成与实测一致的版本（不再与 12-14 冲突）。
