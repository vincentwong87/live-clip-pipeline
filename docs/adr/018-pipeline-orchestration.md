# ADR-018 — 串流程编排：从直播列表到上传的批处理入口

**状态**：accepted
**日期**：2026-12-09
**关联**：[ADR-006](006-step-abstraction.md)（步骤抽象 / 编排由人做）、[ADR-013](013-pre-selection-quota.md)（预选择）、[ADR-015](015-uploader-semi-auto.md)（上传半自动）、[ADR-016](016-copy-generation.md)（文案生成）、[RES-002](../research/002-tiktok-replay-mechanism.md)（回放获取机制）、[RES-006](../research/006-cover-generation-routes.md)（封面生成）
**影响范围**：编排入口、直播列表来源、封面脚本化、上传调度、人工关口清单

---

## 背景

用户 2026-12-09 定目标：**1.0 保本只关注链路通，质量是 2.0 的事**。要求「从直播列表开始，到下载、切片剪辑、上传，全部做好」，解决 N 个视频批量上传，且**发布时间不堆一起**（一天一个，中午或晚上）。

四个定案（用户原话提炼）：

1. 直播列表**自动抓**，复用登录态（用户：「有登录态不难的」）。
2. 封面 **1.0 做**（脚本化串进流程）。
3. 选片人工确认 **1.0 保留**，2.0 改「发布后人工审计」或约不介入。
4. 批量上传人工量 **1.0 可接受**（每视频点一次发布），**2.0 不可接受**（要更自动化）。

---

## 决策

### 决策 1：编排层 = 薄批处理脚本，人工关口仍是断点（更新 ADR-006 决策 2）

ADR-006 决策 2 原结论「**编排由人做，不写编排层**」，理由是「下载要复用本机 cookie、上传必须 HITL，两头都有人工关口，一条命令跑全流程语义不成立」。

**修正**：保留 ADR-006 反对的「复杂编排框架」（顺序不进 config、不进代码、不引入 DAG/状态机），但新增一个**薄批处理脚本** `run_batch.py`，只做「按固定顺序调各 step/script + 跑到人工关口停下」。人工关口仍是断点，批处理脚本在断点处输出「该你了，做什么」，等人工完成后从下一段继续。

**为什么现在推翻**：1.0 要串流程，若仍要求「人用 shell `&&` 手串」，N 个视频时人就成了调度器，重复且易错。批处理脚本的价值是**把「人记得住顺序」变成「脚本记得住顺序」**，不承担任何业务逻辑。

**边界（不越界）**：
- 脚本只做 `subprocess` 顺序调用，**不解析业务数据、不重试、不决策**。
- 人工关口（预选确认、上传点发布）在脚本里是**显式断点 + 提示**，不是自动跳过。
- 顺序不进 `config.toml`，硬编码在脚本里（或一个只读清单），要改顺序改脚本本身。

### 决策 2：直播列表 = CDP 脚本全自动抓取（取证已完成，2026-12-09 更新）

回放 URL 的签名在 URL 查询参数里（RES-002 §3，裸请求 200 不需 cookie），但**列表页本身**在 Seller Center（JS 渲染 + 登录态）。纯 httpx 爬列表要 cookie + 签名 + TLS 指纹，RES-002 §4 已判定「纯 httpx + 导出 cookie ≠ 能拿到接口响应」。

**取证结论（RES-007 §5，2026-12-09 18:27 现场验证）**：扩展模式缺 JS 执行 + 网络抓包，「拿回放 URL」做不成；**CDP 方案全链路验证通过**。因此固化方式定为 **CDP 脚本**（不是原定的「AI 会话驱动浏览器」）：

- **CDP 层**：脚本连 `localhost:9222`（Chrome 带 `--remote-debugging-port` + 复制 profile 启动），用 `Runtime.evaluate` 读列表页场次ID，用 `Network` domain 抓大屏页的回放 m3u8 URL。
- **本地工具层**：`scripts/list_replays.py` 落 `data/live_list.json`（每行 `{replay_id, m3u8_url, title, started_at}`），供 `download_replay.py` 批量消费。

**⚠️ 回放是 HLS 流（.m3u8 + .ts），不是 mp4 直链**：主清单带 `download=true` 可无 header 直下，986 分片 × ≈4s ≈ 65 分钟，无加密，分片签名 `x-expires=1828189115`（2027-12）长期有效、裸 GET 200。

**下载实现定案（2026-12-09 20:04 更新，取代上面「两案择一」）**：**解析 m3u8 逐片下 ts + 断点续传**。原「ffmpeg 一把梭」被推翻 —— 实测 65min ≈ 2GB 全程 ~77 分钟（本机吞吐 ~0.44MB/s），首跑即中断作废 1.24GB（`moov` 封尾在最后，`-c copy` 产物被杀即全废）。逐片下 ts 已验证可行：断点重跑按已完成片 index 跳过，无需每次重抓 m3u8（主清单 `l=` 实测 76 分钟仍 200，T26 关闭）；逐片还能并发下拉高吞吐。

**登录态复用**：不导出 cookie（RES-002 §4 已判定此路越来越堵），Chrome 用 `--user-data-dir=~/chrome-automation`（ditto 复制 profile）启动，CDP 直连复用登录态。

### 决策 3：封面 1.0 脚本化（封装开拍 chat 出图）

封面生成当前是手动（e2e 里 03 手搓）。1.0 封装成 `scripts/run_cover.py`：

- 输入：款号 + `copy.json` 的文案（title/description 提炼钩子）。
- 调用：开拍 `chat` 出图（RES-006 已实测，15 豆/次），复用既有提示词模板。
- 输出：`data/sessions/<id>/clips/_packaged/<key>.cover.jpg`（`scale=1080:1920`）。
- 提示词遵循 ADR-017 与 RES-006 §7 的合规红线（功效黑名单、纹样寓意松绑边界）。

### 决策 4：上传错峰定时 = 每天最多 1 个，中午/晚上交替

上传准备时为 N 条视频分配 `scheduled_at`：

- **频率**：每天最多 1 个（用户：「一天一个」）。
- **时间槽**：中午 12:00、晚上 20:00 两个槽位**交替**（用户：「或者中午，或者晚上」）。
- **起点**：从「今天」的下一个可用槽位开始，依次往后排。
- 槽位与频率进 `config.toml` `[steps.upload]`（`schedule_slots = ["12:00", "20:00"]`、`max_per_day = 1`），改值不改代码。

> **决策 4 演进（2026-12-15 用户改口径，按 mode 区分）**：
>
> | mode | 发布时间策略 |
> |---|---|
> | **recheck** | **立即发布**（不定时）。recheck 本来就是「停在点发布前，人点发布」，人点 = 立即，定时无意义 |
> | **auto** | **默认 19:00（晚上 7 点）+ 多批次自动顺延 N+1、N+2 天**，避免同一天发太多 |
>
> - **auto 时间槽**从「12:00 / 20:00 交替」改为**固定 19:00**；多批次 = 依次顺延到 N+1、N+2 天（不是同一天错峰，是**跨天错峰**）。
> - **config 落点**：`schedule_slots` 改为 `["19:00"]`，顺延语义 = `max_per_day = 1` + 跨天顺延（`scheduled_at` 按「今天起下一个可用日期的 19:00」排）。
> - ⚠️ **实现依赖 T49**（定时发布的 TimePicker 滚轮机制未通，[T49](../../README.md) / RES-042 §4）—— auto 顺延的「定时发布」动作依赖它，**T49 未通前 auto 顺延只能排期、发不出去**。
> - **2026-12-16 用户定：多款批次自动预约（auto 顺延）→ 3.0**，2.0 只保留单条 `--at` 定时（recheck 立即发布、不定时）。auto 顺延的完整实现随 3.0 + T49 一起做。
> - **2026-12-20 补：跨次排期避撞（读账本历史预约）**。原实现 `occupied` 只来自「同一次 `run_batch` 里上一场的报告」（`run_batch._write_occupied`），**跨多次运行会撞车**——昨天排的槽位，今天新排时账本 `scheduled_at` 不被读取，会从 now 重新起排撞上已约槽位。补全：`run_upload_prepare` 排期前读账本里 `scheduled_at` 落在**未来**（> now）的记录（naive 时间按 +08:00 解释，口径对齐 `reconcile_upload._is_scheduled_in_future`），转成 occupied 与 `--occupied` 文件合并传入。**边界（本轮不做）**：「当天已发过（scheduled_at 已过 / SUCCEEDED）→ 当天再排一条」的**跨次超频**不防——它需改 `assign_schedule_slots` 算法（加「某天已满」输入），非「避槽位」能解，留待用户定。

### 决策 5：人工关口清单（1.0 vs 2.0）

| 关口 | 1.0 | 2.0 |
|---|---|---|
| 直播列表抓取 | CDP 脚本全自动（人只需已登录） | 同 1.0（或官方 API，T23） |
| 预选名单确认 | **人工确认**（ADR-013 决策 5） | 发布后人工审计 / 约不介入 |
| 上传选文件 | **人工**（AI 点不动文件选择器，Chrome 限制已实测） | 探索 CDP set file input 绕过 |
| 上传点发布 | **人工**（放行权在人，ADR-015 决策 3） | AI 质检通过即放行（放行条件由人预定义） |

### 决策 6：烧帧 1.0 跳过

`burn.py` 产物音画不同步 0.5s（滤镜链缺 `loop`，封面没烧进去，已被 probe 校验 bug 掩盖）。1.0 上传用**原片 + 单独指定封面**（用户已拍板），烧帧修复进 2.0。理由：烧帧是质量项（封面进视频流），非链路必要环节，符合「1.0 保本只看链路通」。

### 决策 7：下载入口双形态（本地文件跳过 / 直播回放按日期单选）

环节 1 的输入源两种，二选一（用户 2026-12-09 定）。下载仍是「第一个 step」，形态 A 用「本地文件登记」替代「下载」这一步。

| 形态 | 入口 | 行为 |
|---|---|---|
| **A 本地文件（跳过下载）** | `ingest_local.py --local <路径/文件名> --session <id>` | 把本地 mp4 软链（默认，省盘）或拷贝到 `raw/<id>.mp4`，幂等；之后 `run_batch --resume-from segment` 继续。**路径+文件名、session 均显式给出，不猜文件名** |
| **B 直播回放（按日期单选）** | `list_replays.py --date <日期>` | 抓列表按 `started_at` 日期过滤；**1 场直选，多场列编号交用户单选**；选定后抓 m3u8 + 打印下载命令（**下载走 `download_replay.py`，与抓列表解耦**——下载是几十分钟长任务），下载完再进 `run_batch` |

- **多回放单选**（用户 2026-12-09 定）：1.0 流程单场串行；多场批量 = 循环跑多场，与错峰定时一起归 2.0。
- 两种入口都落到 `raw/<id>.mp4`，从切片（segment）起后续环节无感。

### 决策 8：串流程链路补全三个分析环节 + session key 语义统一（2026-12-09 更新）

`run_batch.py` 首版（03 实现）从 `cut` 直接跳到 `preselect`，漏了「chat_analysis → merge → resegment」三个中间环节，导致 preselect 撞「缺 `dense.json`」。这是决策 1 的链路图与 ADR-013 决策 7（按段分析 → 合并 → 按 dense 重切）之间的方案断层。

**补的三个环节**（都是 0 豆，成本边界不变）：
1. `run_chat_analysis.py` —— 逐段跑开拍 chat 内容分析（0 豆），产出 `analysis_segNN.json`（相对秒）。
2. `merge_chat_analysis.py` —— 合并各段 + 时间轴平移，产出 `analysis.json`（全场绝对秒）。
3. `resegment_by_styles.py` —— 按 `selling_point_dense_range` 从 raw 重切，产出 `dense.json` + `clips/<id>/_dense/*/`。

**session key 语义统一**：全链路唯一 key = `raw/<id>.mp4` 的文件名 stem `id`，贯穿 `segments/<id>/`、`clips/<id>/`、`ledger` 所有落点。
- **直播回放路线**：`id` = 平台回放 ID（19 位 room_id），`download_replay.py --replay-id <id>` 落盘 `raw/<id>.mp4`。
- **本地文件路线**：`id` = 用户显式给的 `--session`（如 `YYYYMMDD`），`ingest_local.py --session <id>` 落盘 `raw/<id>.mp4`。

**⚠️ run_batch 参数陷阱**：`--session` 必须等于 `raw/` 文件名 stem。下载路线下 `--session` 与 `--replay` 是**同一个值**（19 位 room_id）；若两者不一致，segment/cut 用目录推断出的 `_replay_id`（= 文件名 stem）会与 preselect 读的 `--session` 目录错位，直接断层。

---

### 决策 9：session 身份显式传递（方案 A）+ 归档纪律（方案 C）；目录重构（方案 B）留 2.0（2026-12-10 更新）

**问题**（03 发现，2026-12-10）：`run_step.py` 没有 `--session` 参数，`segment`/`cut` 的 `replay_id` 靠「目录唯一候选」推断（ADR-006 设计），一旦 `data/raw/` 或 `data/segments/` 同时存在两场就硬失败，而 `run_batch` 明明知道 `--session` 却传不下去。
> **✅ 2.0 已解决**（2026-12-11，commit `64354ba`）：方案 A（显式传参）+ 方案 B（目录内聚）一并落地 —— `run_step.py` 加 `--session`，4 个步骤的目录推断函数全部删除，落点改为 `data/sessions/<id>/`。

| 方案 | 做法 | 定性 |
|---|---|---|
| A 显式传参 | `run_step.py` 加 `--session`，`segment`/`cut` 的 `run()` 接受可选 `replay_id`，有则用、无则回退推断 | 身份显式化，向后兼容 |
| B 每场独立 root | `data/sessions/<id>/raw`、`segments/`… 内聚 | 数据内聚化，目录大改 |
| C 归档旧场 | 每场跑完挪 `raw/segments/clips` 到 `archive/<id>/` | 操作纪律 |

**决策：1.0 用 A（+ C 归档纪律）；B 留 2.0。**（用户 2026-12-10 拍板）

理由：
1. A 与 B 是**正交改进**、非对立：A 解决「身份传递」（隐式→显式），B 解决「数据布局」（平铺→内聚），可先后做。
2. B 的收益（多场并行不干扰、归档/删除原子性）在 1.0 单场串行下**用不上**（多场批量已归 2.0，见决策 4）。
3. B 改动量大：路径布局渗透 **20 文件 28 处引用**，且 `Workspace` 无 session 字段、需加维度改构造 —— 今晚做不完且高风险。
4. B 属「为 2.0 提前重构」，违反「不过度前置」。
5. A 是机制不是纪律：显式传参治「run_batch 知道 session 却传不下去」的真 bug，向后兼容不破 04 测试。

**2.0 做 B 的额外收益**：`Workspace` 的 `tenant_id`（V1 恒 `default`，ADR-003 预留）可顺势升为多场前缀，一次做对。

---

## 串流程链路（1.0 定稿）

```
【入口二选一】
A. 本地文件：ingest_local.py --local <路径/文件名> --session <id> → raw/<id>.mp4
B. 直播回放：list_replays.py --date <日期>（1 场直选 / 多场单选）→ download_replay.py --replay-id <id> → raw/<id>.mp4
        ↓ 两种入口都落到 raw/<id>.mp4，后续无感（id = 文件名 stem，贯穿全程）
segment        → segments/<id>/plan.json
cut            → clips/<id>/_pending/<起>-<止>/clip_NN.mp4
chat_analysis  → segments/<id>/analysis_segNN.json   （开拍 chat 0 豆）
merge          → segments/<id>/analysis.json          （时间轴平移，本地 0 豆）
resegment      → segments/<id>/dense.json + clips/<id>/_dense/*/clip_NN.mp4  （本地 0 豆）
preselect      → segments/<id>/preselect.json
   └─【人工关口】确认名单
copy           → copy.json
package        → _packaged/
cover          → cover.jpg
upload_prepare → 上传清单
   └─【人工关口】点发布（每视频一次）
```

## 验证方式

- 端到端：给一份 2–3 场的回放清单，串到「上传准备」产出 N 条带错峰 `scheduled_at` 的清单。
- 上传：1 条走完点发布，确认账本落 `submitted_unverified` + 错峰时间正确。
- 封面：`run_cover.py` 对 1 款产出 1080×1920 封面，合规词表零命中。

## 代价与已知风险

- **回放 URL 已确认是 HLS 流**（RES-007 §5 实测）：m3u8 + ts 分片，非 mp4。`download_replay.py` 必须改下载路线（ffmpeg 拉流合并 / 解析 m3u8 逐片下），否则拉不到货。
- ~~m3u8 主清单 `l=` 时间戳疑似短期有效（T26）~~ **已关闭**：实测 76 分钟仍 200，非短期。但为稳妥，断点重跑若主清单 403（跨天失效），仍需重新抓 URL —— 该职责归 `list_replays.py`，`fetch_hls` 只认「给定 m3u8 能否下」。
- **错峰时长**：N 条 = N 天（每天 1 个）。若一场直播要发 5 条，就是 5 天。用户须接受这个速度；不接受则 `max_per_day` 上调。
- **封面 15 豆 × N**：批量时成本线性涨，1.0 调试阶段用户已明确「豆消耗不用 care」。
