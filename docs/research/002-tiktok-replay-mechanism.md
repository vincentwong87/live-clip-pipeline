# RES-002 — TikTok 直播回放获取机制调研

**性质**：调研事实（证据，不做决策）
**日期**：2026-12-06
**决策去向**：[ADR-004 回放下载路线](../adr/004-replay-download-route.md)
**证据强度**：见每节标注。**本文件只陈述查到什么，不做取舍。**

---

## 1. WorkBuddy browser-use skill 不是开源库包装，是自研，本项目不可用

本机取证（`~/.workbuddy/plugins/cache/workbuddy-browser-use/browser-use/1.2.3/`）：

| 证据 | 内容 |
|---|---|
| `bin/browser-mcp`、`browser-extension-native-host` | `Mach-O 64-bit executable arm64`，**Rust 编译**，非 Python 包 |
| `plugin.json` | `"description": "Control Chrome, Edge, and QQ Browser through the WorkBuddy browser extension."`，author = WorkBuddy |
| `skills/.../SKILL.md:52` | 「只使用 `mcp__browser__*` 浏览器工具，**不使用命令行浏览器、CDP 服务或其他浏览器控制方式**」 |
| 二进制 `strings` | 无 playwright / puppeteer / cdp / storage_state；走 Chrome **Native Messaging** |

**能力边界**（从二进制内工具描述提取）：只有 `browsers_list` / `tabs_*` / `tab_goto` / `tab_screenshot` / `dom_cua_*` / `cua_*`。
**没有**：JS 执行、网络请求拦截、**下载触发**、headless 模式。

**结论**：缺下载能力，且只能由模型实时驱动。

## 2. 开源 browser-use 1.0 已移除全部确定性开关

来源：`github.com/browser-use/browser-use` 的 `MIGRATING.md` / `AGENTS.md`。

| 能力 | 1.0 状态 |
|---|---|
| `planner` 全系（`enable_planning` / `planner_llm` / `planner_interval`） | **已移除** |
| `initial_actions` / `directly_open_url` | **已移除**，替代方案是"写进 task 文本"（仍需 LLM） |
| `use_vision` | 只有 `False` 保留；`True` / `'auto'` 仅警告并忽略 |
| ActionRegistry 注入参数（`browser_session` / `page_url` / `cdp_client`） | **已移除**，动作只作为**模型工具**存在 |
| `storage_state` / `cookie_whitelist_domains` | **已移除** → 改为 `cloud_profile_id` / `Browser('chrome', profile=...)` / `user_data_dir` |
| 每次调用消耗 token | 成立：「one step is one model request」 |

**反转点**：browser-use 1.0 的底层引擎 **browser-harness 可以零 LLM 跑确定性 Python**（`browser-use <<'PY' ... PY`，helpers 预导入 + 裸 `cdp()` 可用）。

**它仍不适合本项目**，但理由不是"烧 token"，而是**连本地 Chrome 需要人工介入**：① `chrome://inspect/#remote-debugging` 开关；② **每次 Chrome 运行弹一次「Allow remote debugging?」且抢焦点**；③ macOS 还要额外跑 `browser-harness mac-approve`。**无法无人值守。**

## 3. TikTok 回放获取：入口确定，形态不确定

| 项 | 证据强度 | 内容 |
|---|---|---|
| 入口 | 🟡 4 个独立中文来源一致，**但均为 2022 年** | TikTok Shop Seller Center → 数据罗盘 → 直播分析 → 选场次 → 直播大屏 → 右下角「直播回放」 |
| 视频形态 | 🟡 **从教程行为反推，非抓包一手证据** | 2022 年是 mp4 直链（教程：F12 抠 `<video src>` → 新标签页 → 右键另存为成功；若是 blob/HLS 则另存为无效）。**当前是否已改 HLS/blob 查无实据** |
| yt-dlp 支持 | ✅ 已读源码 | 不支持。`TikTokLiveIE._VALID_URL` 只匹配 `@user/live` 与 `m.tiktok.com/share/live/<id>`（直播中才有效）；`TikTokIE` 只匹配 `embed|share/video|@user/video`，**不匹配 `/live`**。回放无任何 extractor |
| 内部 API 签名 | ✅ | 需 `msToken` / `ttwid` / `X-Bogus` / `A_Bogus`；**UA 计入签名、TLS 指纹会被比对、缺 cookie 时返回 200 + 空响应体** |
| 官方 Shop API | 🟡 查无实据 | LIVE API 已开放 performance dashboard + auction products，Q4 上 LIVE MCP。**「回放下载 endpoint」查无实据**（Partner Center 文档是 JS 渲染，抓不到 endpoint 列表） |
| 保留期 | ❌ 查无实据 | 二手称 30 天，未在官方页面核实 |

## 4. 登录态复用：导出 cookie 这条路会越来越堵

| 问题 | 结论 |
|---|---|
| Chrome cookie 导出给 httpx | macOS cookie 由 Keychain「Chrome Safe Storage」密钥加密，需解锁 Keychain；**Chrome 127+ 引入 App-Bound Encryption**，macOS 侧在推 DBSC（私钥存 Secure Enclave 不可导出） |
| TikTok 是否绑设备指纹 | **间接证据成立**：签名把 UA / TLS 指纹 / cookie(`uifid`) 都算进去，缺 cookie 返回 200 + 空 body ⇒ **纯 httpx + 导出 cookie ≠ 能拿到接口响应** |
| Playwright 复用**日常** Chrome profile | ❌ 不能。① Chrome 运行时 profile 被锁（Playwright 源码 `browserFactory.ts:192` 抛 `Browser is already in use for ${userDataDir}, use --isolated`）；② **Chrome 136 起默认 profile 目录上 `--remote-debugging-port` / `--remote-debugging-pipe` 失效** |
| Chrome 144+ 新开关连运行中的 Chrome | 能，但**每次连接弹「Allow remote debugging?」需人点** |

## 5. 风控：证据强度分布

| 强度 | 内容 |
|---|---|
| **查无实据** | 没有 TikTok 官方或任何权威来源说明「用 Playwright 访问 Seller Center 会被封号/限流」 |
| **低可信，不可引用** | 防关联浏览器厂商的营销内容（mbbrowser / kuajingnote / tt123 / ozm360）声称"设备指纹重复 99% 封号率""AI 风控 3.0 检测 17 种关联特征"——**数字无法核实，且全部出自卖指纹浏览器的网站** |
| **间接** | 社区反馈"刚启动的 Playwright 会话就会触发验证码"（Reddit 二手转述） |
| **未核实原文** | TikTok ToS 禁止自动化访问 |

---

## 未解决 / 需现场确认

以上全部基于 2022 年二手教程与源码阅读。**当前真实形态必须现场验证**，验证清单见 ADR-004 §「首次实施须手工验证」。其中最关键两项：

- **URL 时效**：视频 URL 放 5min / 30min / 2h 后何时开始 403 —— 决定"拿 URL"与"下载"能隔多久。
- **CDN 是否支持 Range**：决定大文件能否断点续传。
