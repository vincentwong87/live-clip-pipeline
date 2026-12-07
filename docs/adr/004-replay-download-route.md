# ADR-004 — 回放下载：Playwright 提取 URL + httpx/ffmpeg 下载，本地专用持久化 profile

**状态**：accepted（**实施前须先完成 §「首次实施须手工验证」12 项**）
**日期**：2026-12-06
**关联**：plan §6 关键步骤结论；[RES-002](../research/002-tiktok-replay-mechanism.md)（调研事实）；[STD-001](../standards/dependency-admission.md)
**影响范围**：环节 1 下载、环节 5 上传（同一套浏览器策略）、CI 边界

> 调研事实（browser-use 取证、TikTok 入口与形态、登录态限制、风控证据强度）已移至 [RES-002](../research/002-tiktok-replay-mechanism.md)。本 ADR 只留决策。

---

## 背景

环节 1 要把 TikTok 直播回放自动下载到本地。硬需求是**可无人值守 + 确定性可复现 + 复用登录态**。

调研（RES-002）确认了三件事：WorkBuddy browser-use skill 缺下载能力且只能模型实时驱动；开源 browser-use 1.0 虽可零 LLM 跑，但连本地 Chrome 需人点 Allow，无法无人值守；纯 httpx + 导出 cookie 因设备指纹绑定而拿不到接口响应。

## 决策

### 1. 路线：Playwright 只做「导航 + 提取视频 URL」，httpx/ffmpeg 负责下载

| 职责 | 实现 | 理由 |
|---|---|---|
| 打开回放页、读 `<video src>` 或拦截网络请求拿 URL | **Playwright**（Python） | 唯一同时满足「复用登录态 / 确定性可复现 / 零 LLM 成本 / 可无人值守」 |
| 实际下载 | **httpx**（分片 + 断点续传）或 ffmpeg（HLS 场景） | 浏览器下载大文件慢且不可控 |

**不做**：Playwright 点"下载"按钮；纯 HTTP 盲打内部 API（要逆向 `X-Bogus`/`A_Bogus`，TikTok 会改，性价比低）；browser-use（开源库或 WorkBuddy skill）。

### 2. 登录态：专用持久化 `user_data_dir`

- 新建专用 Chrome profile 目录（`~/.liveclip/chrome-profile/`），**绝不复用日常 profile**。
- 首次手工登录一次 Seller Center，之后长期复用。
- **不导出 cookie 给 httpx**（DBSC 方向在堵，且指纹绑定）。
- 下载请求带与浏览器一致的 `Referer` / `User-Agent` / `Cookie`（从 Playwright context 读取，**仅用于同一次下载**）。

### 3. 运行位置：本地 macOS，不进 CI

- 把 storageState / cookie 存进 CI secrets = **店铺 session 上云，泄露即店铺被接管**；
- CI 里重新登录 = **触发新设备风控**。

⇒ 环节 1/5 只本地跑。CI 只覆盖纯计算与 ffmpeg 合成素材测试。

### 4. 风控红线（写进代码，不靠人记得）

- **低频、不并发**：单场串行，场次间留间隔。
- **只读**：不点任何写操作按钮（改价/上下架/回复）。
- **不自动登录**：登录态失效 → **硬失败停止 + 明确提示人工重新登录**。
- **出现验证码 / 滑块 / 异常登录提示 → 立即停止自动化**，改为"脚本辅助 + 人工点最后一步"。

### 5. 大文件可靠性（下载层，与 Playwright 无关）

| 层 | 做法 |
|---|---|
| 分片 | HTTP Range 切 N 片（起点 8MB/片），每片独立下载、独立重试。单片失败只重下那一片 |
| 元数据 | `raw/<id>.mp4.part` + `raw/<id>.mp4.part.json`（URL、过期时间、Content-Length、已完成片位图） |
| 可重试错误 | 网络超时 / 连接重置 / 5xx → 指数退避，`max_attempts=3`（进 config） |
| **不可重试错误** | **403/401（URL 失效）→ 不盲目重试**，回 Playwright 重新提取 URL，**从已下载字节偏移续传**；404 / 签名错误 → 硬失败 |
| 风控信号 | 验证码 / 滑块 → 立即停止自动化（决策 4） |
| 校验 | `Content-Length` 与实际字节一致 + ffmpeg 完整解码探测，通过才 `rename` 成 `.mp4`；失败保留 `.part` 供诊断 |
| 幂等 | `.part.json` 存在且 URL 未过期 → 接着下；完整 `.mp4` 存在且校验通过 → 跳过 |

**关键设计点**：403 时不是"放弃"也不是"从头再来"，而是**拿新 URL 续旧文件**。只要 Range 支持，新 URL 完全可以接着 `bytes=<已下载>-` 续 —— 所以"URL 时效短"不等于"续传做不了"。

**⚠️ 这整套设计依赖 CDN 支持 Range（验证第 5 项）。若不支持**，退化为：整文件单连接下载 + 失败从头重来 + 靠"URL 失效就重新提取"兜底。2–4GB 文件在网络抖动时代价很高。

## 首次实施须手工验证（12 项，做完才能写代码）

1. 打开 Seller Center（东南亚站点）→ 数据罗盘 → 直播分析 → 选一场**有回放**的场次 → 直播大屏 → 右下角「直播回放」。**确认入口现在还在不在、叫什么**
2. 回放页 F12 → Elements → 选中 `<video>` → 看 `src`：`https://...mp4?...` → mp4 直链；`blob:https://...` → MSE，真实地址在 Network
3. F12 → Network → 勾 **Preserve log + Disable cache** → 筛选 Media，搜 `m3u8` / `mp4` / `mpd` → 刷新播放 → 记录：HLS 还是渐进 mp4；签名参数（`x-tt-params` / `tt_token` / `expire` / `sign`）；`Referer` / `Cookie` / `User-Agent`
4. 视频 URL 复制到**新标签页**直接打开：能播/能下 → 无 Referer 与登录校验；403 或跳登录 → 必须 Playwright 带上下文
5. `curl -I`（不带 header）：看状态码 + `Content-Type` + `Content-Length` + **`Accept-Ranges`**。有 `Accept-Ranges` → 决策 5 的分片续传可行
6. **时效测试（最关键）**：URL 放 5 分钟 / 30 分钟 / 2 小时后各 `curl -I` 一次，记录何时开始 403
7. 确认「场次列表」怎么来：Network 里找列表 XHR/Fetch，看 JSON 能否直接拿到每场 `live_id` / 回放 URL。**若列表接口直接带 URL → 可跳过 UI 遍历**
8. F12 → Application → Cookies：Seller Center 域下有哪些 cookie（`sessionid` / `sid_tt` / `msToken` / `ttwid` / `uifid`）、localStorage 有无 token
9. **指纹绑定测试**：cookie 复制进 `curl`（同 UA）请求列表接口，能否返回数据。返回空/报错 → 绑定指纹，纯 HTTP 不可行
10. 找一场 40 天前的直播，看回放是否还在 → 确定保留期，决定调度频率
11. 在**新建的专用 Chrome profile** 里手工登录一次 Seller Center，确认是否触发额外验证。**不要在日常 profile 上试**
12. 最小 Playwright 试跑：只打开回放页、读 `video.src`、打印，**不下载**。观察是否出现验证码 / 滑块

## 推荐会反转的情况

| 情况 | 应对 |
|---|---|
| 回放 src 是**长效、无签名、无 Referer 校验**的 mp4 | **降级到纯 HTTP**，不必 Playwright 全程 |
| 回放是 **HLS/m3u8 且分片需页面 JS 生成的 token** | Playwright 必须全程驱动播放器并拦截网络请求；复杂度上升但仍优于 browser-use |
| Seller Center 有**官方「下载回放」按钮且走稳定内部 API** | Playwright 调该 API + httpx 下载，**最稳** |
| TikTok Shop Open Platform 上线**回放下载官方 API** | **全面转向官方 API，放弃所有浏览器方案** |
| 实测出现任何风控提示 | **立即停止自动化**，改为脚本辅助 + 人工点最后一步 |

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| 登录态是人工前置条件 | 首次必须手工登录专用 profile；失效时流程硬停 | 明确报错"请重新登录 <profile 路径>"；不自动登录 |
| Playwright + 浏览器是较重依赖 | 需 `playwright` 包 + 浏览器二进制（数百 MB） | 只在环节 1/5 用；CI 不装；已按 STD-001 登记 |
| 下载与提取耦合在同一次会话 | 若 URL 短时效，拿 URL 后必须立即下载 | 第 6 项时效测试先做；实现上"提取"与"下载"在同一次调用内完成，不落盘 URL 供后续复用 |
| 浏览器结构变化会打破选择器 | TikTok 改版即失效 | 选择器集中一处 + 失败即硬停并提示"页面结构可能已变"，不猜不重试 |
| 不进 CI ⇒ 无自动化测试覆盖 | 只能本地跑 | 接口隔离：`download.py` 只暴露 `fetch_replay(...) -> Path`，测试用 `FakeDownloader`（[STD-002](../standards/cross-cutting-and-testing.md)） |
| 调研基于 2022 年二手教程 | 入口与形态可能已变 | 12 项手工验证是**实施前置** |

## 最可能错的地方

**如果第 7 项验证发现「场次列表接口直接带长效回放 URL」，整条 Playwright 路线会被大幅简化甚至取消** —— 只需一次浏览器会话拿 session，之后 httpx 批量拉。届时应重写本 ADR 而不是硬套。

其次：**如果回放已改 HLS 且分片 token 由页面 JS 实时生成**，Playwright 方案复杂度显著上升，此时值得重新评估"是否值得自动化"——也许人工点下载 + 自动切片更划算。

## 不在本 ADR 范围内

- **环节 5 上传**的具体页面操作（HITL、幂等键、回读验证）：本 ADR 只约束"同用专用 profile + 不进 CI + 只读/写分离"。
- **步骤抽象与测试分层**：[ADR-006](006-step-abstraction.md) / [STD-002](../standards/cross-cutting-and-testing.md)。
