# RES-007 — 直播回放列表抓取取证

**性质**：调研事实（证据，不做决策）
**日期**：2026-12-09
**决策去向**：[ADR-018 决策 2](../adr/018-pipeline-orchestration.md)（直播列表 AI 驱动浏览器抓取）
**状态**：✅ 已现场复核 + **CDP 全链路验证通过**（2026-12-09 18:27，回放 URL 提取闭环）

---

## 1. 回放入口路径（用户一手 + 现场复核确认）

```
直播历史记录（shop.tiktok.com/streamer/compass/live-details/view）
  → 每行「直播大屏」按钮
    → 直播大屏（/workbench/live/overview?room_id=<场次ID>&region=SG）
      → 右侧「直播回放」区 → 右上角「下载」按钮
```

**⚠️ 关键边界（用户 2026-12-09 明确，不变）**：「下载」按钮**只用来「拿 URL」，不触发浏览器下载**。页面下载慢、易卡、无断点续传。**下载一律走 `download_replay.py`**（分片 + 独立超时 + 断点续传，ADR-004 决策 5）。

## 2. 现场复核结果（浏览器实驱，2026-12-09 17:55）

| # | 待确认项 | 复核结论 | 证据强度 |
|---|---|---|---|
| 1 | 列表页 URL | `https://shop.tiktok.com/streamer/compass/live-details/view`（侧边栏路径：数据分析 → **直播历史记录**） | 🟢 实驱导航 |
| 2 | 列表字段 | 列：**直播**（缩略图 + 标题 + **场次ID**）、开始时间、归因GMV、归因成件数、观看次数、直播曝光次数、操作。每行一个「直播大屏」链接 | 🟢 截图 |
| 3 | **拿 URL 方式** | **右键被拦截** —— 三次右键（下载按钮×2、视频画面×1）均无菜单。见 §3 | 🟢 实测 |
| 4 | 分页 | 有分页控件（当前 2 条 / 第 1 页）；日期筛选「近 7 天」（12/03–12/09） | 🟢 截图 |

**两个附带发现**：

- **场次ID = room_id**：列表页每行的「场次ID」（19 位数字，带复制图标）就是直播大屏 URL 的 `room_id` 参数（实测 `7716544547768398996` 两处一致）。⇒ 拼大屏 URL 无需额外解析。
- **列表页有「导出」按钮**：可能能直接导出列表数据（标题/场次ID/时间），比 DOM 抓取更稳定。**待验证导出格式**（T25）。

## 3. 关键发现：「拿 URL」不能靠右键，扩展模式缺抓包能力

**实测**：直播大屏页三次右键（下载按钮、视频画面）均**无上下文菜单** —— TikTok 播放器层拦截了 `contextmenu`（防「另存为」）。且下载按钮不是静态 `<a href>`（右键无「复制链接地址」）。回放视频区**不出现在 DOM 快照里**（疑在 iframe / shadow DOM / canvas 渲染）。

**工具能力边界（本轮实测得出）**：当前 `mcp__browser` 扩展模式只有「截图 / DOM 快照 / 坐标点击 / tab 导航」，**没有 JS 执行（eval）和网络抓包（Network）工具**。⇒ 无法在扩展模式下读 `<video>.src`，也无法从网络请求里抠 mp4 直链。

**结论**：「自动抓回放 URL」在扩展模式下**做不成**（缺 JS 执行 + 网络抓包），出路有二。**B 方案（CDP）已现场验证通过**（§5）。

## 4. 对「自动抓列表」实现的影响（已修正）

**可自动化的**（CDP 全自动）：列表抓取 + 回放 URL 提取，全链路 CDP 脚本可完成（§5 已验证）。

**对 download_replay.py 的影响（重要，交 03）**：回放从「mp4 直链」变为「**HLS 流（.m3u8 + .ts 分片）**」——见 §5。下载器已定案改「**解析 m3u8 逐片下 ts + 断点续传**」（2026-12-09 20:04，见 ADR-018 决策 2）—— ffmpeg 一把梭已因中断作废 1.24GB 被推翻。

---

## 5. CDP 方案现场验证（2026-12-09 18:27，全链路闭环）

**启动方式（已验证可行）**：Chrome 158 强制要求 `--remote-debugging-port` 配 `--user-data-dir`（默认 profile 被拒，`DevTools remote debugging requires a non-default data directory`）。用**复制 profile** 到 `~/chrome-automation`（`ditto` 复制，登录态一个字节不丢），启动：

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="$HOME/chrome-automation" \
  --restore-last-session
```

**CDP WebSocket 连接**：需 `suppress_origin=True`（否则 403，Chrome 136+ 的 Origin 校验）。

**验证结果（逐项）**：

| 验证项 | 结果 |
|---|---|
| CDP 端口 9222 通 | ✅ `curl /json/version` 返回 `webSocketDebuggerUrl` |
| CDP 执行 JS（`Runtime.evaluate`） | ✅ `suppress_origin` 后正常 |
| seller 登录态（副本 profile） | ✅ 账号 `xiangyunshasilkatelier`，列表页有数据 |
| 列表读取 | ✅ 场次ID = room_id（`7716544547778398996`），每行「直播大屏」按钮 |
| 大屏页导航 | ✅ `/workbench/live/overview?room_id=<ID>&region=SG` |
| 回放视频 src | `blob:`（MSE 流式，非直链） |
| **Network 抓包拿真实 URL** | ✅ `Network.requestWillBeSent` 抓到 m3u8 |

**回放是 HLS VOD 流，不是 mp4**：

| 事实 | 值 |
|---|---|
| 主清单 URL | `v16m-default.akamaized.net/.../dash/hls-...m3u8?...&download=true`（带 `download=true` + `ft=` token + `l=` 时间戳） |
| 主清单可下载性 | ✅ 无 header 直下，HTTP 200，344KB |
| 分片格式 | `.ts`（MPEG-TS），986 个 × ≈4s ≈ **65 分钟**（对应 1h7min 直播） |
| 加密 | ❌ 无（`EXT-X-KEY` 计数 0） |
| 音视频 | 单条合流（无 `STREAM-INF` 分离），`EXT-X-ENDLIST` = VOD |
| 分片签名 | `x-expires=1828189115`（≈2027 年，近 1 年有效）+ `x-signature` |
| 分片可下载性 | ✅ 单分片 HTTP 200，1.7–2.4MB |

**下载方案（交 03 实现，已定案）**：**解析 m3u8 逐片下 `.ts` + 断点续传 + 并发拉高吞吐**。~~`ffmpeg -i <m3u8> -c copy` 最简~~ 已被推翻（中断作废 1.24GB，`moov` 封尾在最后，产物被杀即全废）。

---

## 未决

- **T25**：列表页「导出」按钮的导出格式（是否含场次ID/标题/时间，能否替代 DOM 抓取）。
- ~~**T26**~~ **已关闭（2026-12-09 20:00）**：主清单 `l=` 实测 76 分钟仍 200，非短期有效；分片 `x-expires=1828189115`（2027-12）长期有效。逐片下 ts 断点续传可行。
