# 009 — 选文件全自动化：CDP setFileInputFiles 注入

**状态**：调研报告（实测验证通过）
**日期**：2026-12-10
**回答的问题**：RES-005 §3.1 判死的「选文件无法自动化」，能否用 CDP `DOM.setFileInputFiles` 绕过？
**结论用于**：环节 5 上传器的全自动实现（03）
**证据分级**：✅ 已实测

---

## 0. 一页结论

RES-005 §3.1 的结论「AI 连点开对话框让用户选都做不到」**被推翻**。

根因是 CDP **合成点击**过不了 Chrome 的 user activation 校验（`isTrusted=false`）。
但**绕开点击**即可：CDP 的 `DOM.setFileInputFiles` 命令直接把文件路径注入
`<input type="file">` 的 files 属性——不点按钮、不弹对话框、不走手势校验。

2026-12-10 实测：宋锦成片（29.48MB）注入成功，TikTok 接收文件进入上传流程
（进度 18.32%），表单字段全部出现。

---

## 1. 关键前提

| 前提 | 现状 | 说明 |
|---|---|---|
| Chrome 带 CDP 端口 | ✅ 用户 Chrome 已带 `--remote-debugging-port=9222`（social-auto-upload 项目所开） | 复用，零成本 |
| 上传页有隐藏 input | ✅ 1 个 `<input type="file" accept="video/*">`，`hidden:true` | 「选择视频」按钮背后 |
| 已登录 | ✅ `location.href` 无 `/login` | 复用 Default 登录态 |

---

## 2. 三个技术坑（都踩过、都解了）

### 2.1 CDP WebSocket 403

Chrome 158 要求 WebSocket 连接带合法 Origin，否则 403：

```
Rejected an incoming WebSocket connection ... Use --remote-allow-origins
```

**解**：`websocket.create_connection(url, suppress_origin=True)` 抑制 Origin 头。
**无需重启 Chrome、无需加 `--remote-allow-origins`。**

### 2.2 input 是隐藏的

`hidden: true`（`offsetParent === null`），肉眼看不到。
但 `DOM.setFileInputFiles` 不依赖可见性，直接操作 DOM 节点，隐藏 input 照常注入。

### 2.3 注入后 input 被销毁

注入后 `document.querySelector('input[type=file]')` 返回 `null`——
TikTok 的 change 监听器处理完文件后销毁了 input（进入「已选文件」态）。
**这是「文件被接收」的信号，不是失败。** 判断注入是否成功要看页面是否出现
文件名 / 上传进度 / 表单字段，而不是看 `input.files`。

---

## 3. 完整命令序列

（websocket-client 连 9222，伪代码）

```
1. DOM.enable
2. DOM.getDocument                    → root.nodeId
3. DOM.querySelector(root, 'input[type="file"]') → input.nodeId
4. DOM.setFileInputFiles(input.nodeId, [绝对路径])
5. （文件被注入，TikTok 开始上传）
```

---

## 4. 验证结果（2026-12-10 实测）

注入文件：`data/clips/7716544547778398996/_packaged/7716544547778398996@1161.000.published.mp4`（29.48MB）

注入后页面状态：

| 项 | 值 |
|---|---|
| 文件名显示 | `7716544547778398996@1161.000.published.mp4` |
| 规格 | `1080P | 5.4MB/29.48MB | 时长：0m27s` |
| 上传进度 | `18.32% | 还剩 31 秒` |
| 表单字段 | 视频描述 / 话题标签 / 封面（上传中）/ 位置 / 添加链接 全部出现 |

---

## 5. 与既有结论的关系

| 既有结论 | 关系 |
|---|---|
| RES-005 §3.1「选文件无法自动化」 | **推翻**（合成点击过不了，但注入绕开了点击） |
| RES-005 §3.2「抓包重放 API 直调」 | 不再必要（无需逆向签名即可全自动选文件） |
| 用户级约定「不走自建 CDP 脚本」 | **放宽**（复用用户已有 9222 端口，非从零自建；已获用户 2026-12-10 拍板） |
| 发布「放行权在人」 | 不变（选文件 ≠ 发布，发布仍是 HITL） |

---

## 6. 下一步

| # | 动作 | 谁 |
|---|---|---|
| 1 | 实现全自动上传器（选文件 → 填表 → 设定时，发布留 HITL） | 03 |
| 2 | 填表字段探明（标题/描述/hashtag 选择器、定时发布控件） | 02 继续探查 |
