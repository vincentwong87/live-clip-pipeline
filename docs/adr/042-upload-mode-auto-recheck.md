# ADR-042 — 发布自动化：CDP 落代码 + mode 区分（auto / recheck）

**状态**：accepted（2026-12-14）
**日期**：2026-12-14
**决策者**：用户（2026-12-14 定「发布也自动化，mode=auto 自动发 / mode=recheck 人工确认」）
**关联**：[ADR-015](015-uploader-semi-auto.md)（决策 1、决策 3 被本 ADR 取代）、[STD-009](../standards/009-tiktok-publish-sop.md)（全机制唯一权威）、[RES-009](../research/009-file-input-cdp-injection.md)（选文件注入实测）、[ADR-018](018-pipeline-orchestration.md) 决策 5（2.0 发布要更自动化）
**影响范围**：`upload.py`（或新增 `uploader.py`）；新增 `scripts/reconcile_upload.py`（对账回填，决策 6）；`src/liveclip/publish.py` + `scripts/run_publish.py`（决策 7：hashtag 失败重试 + 退化 recheck）；`config.toml` `[steps.upload]`；ADR-015 决策 1/3 的 supersede 标注

---

## 背景

1.0（ADR-015）把发布做成「半自动」：选文件 + 点发布由人做，填表在 AI 会话里做，**不写浏览器自动化代码**。当时两条硬前提：

1. 「CDP 合成点击过不了 user activation，连选文件都做不了」（RES-005 §3.1）
2. 「用户级红线排除自建 CDP」

这两条在 2026-12-10 都失效了：

1. [RES-009](../research/009-file-input-cdp-injection.md) 实测 `DOM.setFileInputFiles` 绕过 user activation，选文件全自动（宋锦 29.48MB 注入成功）；且「不走自建 CDP」红线**放宽**（复用用户已有 9222 端口，用户 2026-12-10 拍板）
2. [STD-009](../standards/009-tiktok-publish-sop.md) 已把「选文件→填表→定时→点发布」的**全部机制**探明成文（Draft.js 填值 / hashtag 真实点击 / 定时弹层 / `--confirm` 才点发布）

**但 ADR-015 决策 1/3 没跟着回填翻转** —— RES-009 放宽红线后，「全自动上传器」的活派给了 03（RES-009 §6），可 ADR-015 决策 1 仍压着「不写浏览器自动化代码」，两个文档打架，03 无从下手，「机制已探明 + 代码悬空」持续至今。本 ADR 补上这个欠账。

2.0 目标（ADR-018 决策 5）本就要「上传点发布：1.0 人工 → 2.0 AI 质检通过即放行」。

## 决策

### 决策 1：选文件 + 填表 + 定时 → CDP 自动化落代码（翻转 ADR-015 决策 1）

「不写浏览器自动化代码」作废。选文件、填描述、hashtag 点选、定时发布四个「每个视频都重复」的动作，全部落成正式脚本（`uploader.py` 或并入现有 `upload.py`），复用用户已有 9222 端口。

- 机制细节以 [STD-009](../standards/009-tiktok-publish-sop.md) 为唯一权威，代码照它实现，**不再重新调研**。
- 一次性动作（AI 生成内容开关、首次使用模态框）仍归人手动点（STD-009 §4）。
- 不脱浏览器直调业务 API（ADR-015 决策 7 仍成立，V2 评估官方 API）。

### 决策 2：点发布 → mode 区分（翻转 ADR-015 决策 3）

| mode | 点发布谁做 | 语义 |
|---|---|---|
| **recheck**（默认） | 人 | 选文件→填表→定时后**停在点发布前**，回显表单给人看；人确认后点发布（或回一句「发」） |
| **auto** | AI | 选文件→填表→定时→**AI 点发布**→回读回填，全自动 |

两个 mode 的「选文件→填表→定时→回读回填」**完全同构**，唯一差异是「点发布」这一下谁点。这与 STD-009 §2.5 的「`--confirm` 才点」一致：`recheck` = 要求确认，`auto` = 人预先授权跳过确认。

### 决策 3：放行权仍在人，auto 是「预设授权」不是「AI 自作主张」

mode=auto 不是 AI 自己决定「这条能发」，而是**人预先设定 `mode=auto` 这一动作 = 授予这批自动发布的放行权**。「放行条件定义权始终在人」（spec §2.6）不破 —— 放行条件 = 「人设了 auto」+「P0–P3 机械校验通过」。

### 决策 4：auto 的兜底（不裸发）

auto 模式下，P4 点发布前必须满足（沿用 ADR-015 已有判据，不新增）：

1. 填表后回读验证：title/hashtag 与载荷逐字一致、hashtag 是 tag 结构（ADR-015 决策 4）
2. title 非空硬校验（ADR-015 决策 4）
3. 发布前截图留档（ADR-015 §验证方式）

回读失败 → `SUBMITTED_UNVERIFIED`（ADR-015 决策 6），人看后台，**零自动重试**。

### 决策 5：回读回填语义沿用 ADR-015 决策 6/8

定时发布的回读（预约即分配 `platform_video_id`、标题话题可验证、`SUCCEEDED` 参与拦截）与「立即发布」同判据，**不新增状态**。auto / recheck 两 mode 共用同一套回读回填。

### 决策 6：recheck 是「批量预填 → 人点发布 → 对账回填」三段式，补对账回填步骤（2026-12-14 补）

recheck 模式的真实运行语义（对决策 2 的澄清，非翻转）：

- AI 顺序跑完所有就绪条目，每条「选文件→填表→定时→停在点发布前」后继续下一条，**跑完即退出**，不逐条等人、不轮询 tab。
- N 个款 = N 个 tab（默认保留，`--close-tab` 可关），由**人逐个点发布**。

两个断点（本决策补）：

1. 人点发布后 AI 已退出，账本停在 `PENDING`，没有「回填 `platform_video_id` + `SUCCEEDED`」这一步。
2. 幂等 `already_uploaded` 只拦 `SUCCEEDED`/`SUBMITTED_UNVERIFIED`，**不拦 `PENDING`** ⇒ 若不对账，下次重跑会重复预填（recheck 靠人再点才发，但会堆 tab + 重复劳动）；且 `platform_video_id` 缺失使 D-3「平台侧删除回填账本」失去依据（spec 定案 6 的前置条件断）。

**决策**：新增独立「对账回填」命令（`scripts/reconcile_upload.py`，命名交 03），人点完发布后跑一次：

1. 读后台作品列表（T22 已探明：`/tiktokstudio/content` 每条 `<a href="/@<账号>/video/<19位ID>">`，19 位 ID 从 href 提取）；
2. 按款号/标题文案匹配账本 `PENDING` 条目；
3. 匹配上 → 回填 `platform_video_id` + 状态 `SUCCEEDED`；匹配不上 → 保持 `PENDING` 并列出（人没点、或真没发，交人补口述）。

**理由**：回填是「读后台已发布」的**对账性质**，不是「点发布」的写操作，落在「AI 搬数据、人决策」的分工内；T22 已探明作品列表回读，成本低。不采用方案 A（AI 轮询 tab 等人 → 脆弱、效率低）、方案 C（改 auto 全自动 → 放行权交出）。

匹配键方向 = 款号 `style_code`（账本以款为 key，ADR-008 数据契约）；后台作品列表链接文本 = 标题+描述+hashtags 拼接，若款号不在其中则回退标题文案匹配，**唯一性细节交 03 真跑验证**。`record_upload.py` 手动回填保留作兜底。

### 决策 7：hashtag 点选失败 → 重试一次 → 退化为 recheck（2026-12-15 补，T55 容错）

auto 模式「不裸发」（决策 4）在 hashtag 环节的落法，从「fail-stop 抛错终止」升级为「容错退化」：

1. **重试一次**：`add_hashtag` 点选失败（候选找不到 / 点完 mention 不增）→ 自动重试一次 → 仍失败**返回 False**（不 raise 终止），跳过该 hashtag、流程继续走到停在点发布前。
2. **退化为 recheck**：hashtag 没点全（回读 mention 数 ≠ 预期）⇒ **即使 `mode=auto` + `--confirm` 也强制不点发布**，停在点发布前、账本写 `PENDING` 交人。**红线**：绝不「带 hashtag 不对的正文」硬发。

**理由**：T55（候选「存在但点击不生效」，偶发约 1/3）根因是平台侧候选点击竞态，深挖不划算，靠「重试 + 人工兜底」容错。与决策 3「放行权在人」一致 —— auto 放行以「P0–P3 校验通过」为前提，hashtag 点选未全成功即校验不过，自然退回到人。**不再是「整条失败」，而是「部分失败交人」（正文已填，人补 hashtag 再点）。**

**影响**：`add_hashtag`（重试一次 + 失败返回 False）+ `_publish_one`（mention 校验升级为 auto 也强制不点发布）。

## supersede

- **ADR-015 决策 1**（不写浏览器自动化代码）→ 作废，改为 CDP 自动化落代码
- **ADR-015 决策 3**（发布按钮由人点·初期）→ 演进为 mode 区分，第 5 条「可演进」正式落地
- ADR-015 决策 2/4/5/6/7/8 不受影响

## 最可能错的地方

**hashtag 点选的稳定性**（STD-009 §2.3）：真实鼠标点击候选依赖「约 2.5s 候选异步加载」时序，平台改版导致候选选择器/时序变化时，hashtag 退化成纯文本（ADR-015 决策 4 的回读验证会拦住）。发现方式：回读发现 hashtag 不是 tag 结构 → WARNING 并停。

**auto 模式的账号风险**（ADR-015 决策 3 理由 3 仍成立）：AI 连续点发布正是自动化特征。auto 模式**只该在「人明确要批量发」时启用**，日常单条仍走 recheck。auto 不是默认，是显式选择 —— 这正是「mode 是开关」的本意。

**对账回填的匹配唯一性**（决策 6）：后台作品列表的链接文本 = 标题+描述+hashtags 拼接，若标题文案在同类款中不唯一（同款不同片段标题相近），按标题匹配会误回填到别的款。发现方式：匹配结果须回显「款号 ↔ 19 位 ID」让人复核；唯一性存疑时不自动回填、列出来交人定。

## 验证方式

- recheck：跑一次完整「选文件→填表→定时→停在点发布」，回显表单，人确认后回读回填 video_id。
- auto：`--mode auto` 跑一次，AI 点发布，回读回填 video_id。
- 两 mode 都验「回读失败 → SUBMITTED_UNVERIFIED」路径。
- 对账回填（决策 6）：recheck 预填 N 条 → 人点发布 → 跑对账命令，验证 `PENDING` 条目正确回填 `SUCCEEDED` + `platform_video_id`；再验「匹配不上」路径（不自动回填、列出交人）。
- hashtag 退化（决策 7）：故意让某个 hashtag 点选失败 → 验证「重试一次」发生；再验「重试后仍失败 → auto 也不点发布、账本 `PENDING` 交人」。

## 不在本 ADR 范围内

- 官方发布 API（T23）→ V2
- 平台侧删除回填（D-3）→ 已拍板走 A（人工口述 append），见台账
- 文案从哪来（Q29）→ 上游环节，非发布环节
