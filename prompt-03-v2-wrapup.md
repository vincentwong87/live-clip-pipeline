# Prompt：2.0 主链路收尾 —— 技术淘汰拆筐 + 品类自适应 + 遗留落地 + 端到端验证（交 03，执行类，用 Flash 模型）

## 背景（已定案，无需重查）

RES-048 端到端真跑 llm 档已走通到 cover 阶段（前半段全通 + package 3 条 + cover 2 条），但暴露一批问题。02 已完成 review 并拍板（详见 `docs/research/048-recut-line-orchestration.md` §6 遗留 + 本 prompt），**本 prompt 是施工图，你按图执行，不重新决策**。

已拍板结论（不要再来问为什么）：
- 出片候选集 = `match confirmed ∧ dedup kept`，`--max-items` 默认 5 **只卡最终剪辑数**；
- 无人台帧不再硬失败，改**分层判据**（人台首选 → 挂拍/展开次选 → 排除揉皱特写）；
- scoring **正式化**（先拆筐「技术淘汰」→ 超时降级展示，再落 `scoring.py`）；
- 词库覆盖缺口走**持续迭代闭环**（本轮只落「未命中词清单」文件，不补词）；
- **品类跟款号走，但不接飞书**（选品表「品类/名称」字段未维护不可信）——品类 = **LLM 视觉自判**（M4 双图一次调用先判 `category` 再问字段）+ 画面语义 hint + 三档全列兜底，`--category` 参数退役（任务八）。

## 文件范围（白名单：只碰这些，清单外别找；按任务精准读，不全读）

> **这个清单是「边界」，不是「读书单」**：① **清单外一律不碰**——别漫无目的翻代码库/文档目录，任务就圈定在这几个文件里；② **清单内也不是全读**——做哪个任务，就只 grep 定位那个任务对应文件的那几行，`Read` 带 `offset/limit` 只读关键段，读完一个任务再进下一个；③ **别一次打开所有文件**。表里「定位」列就是锚点。

| 任务 | 文件 | 定位（grep 关键词 / 行号） | 读它干嘛 |
|---|---|---|---|
| 一 拆筐 | `scripts/run_recut_candidates.py` | `技术淘汰` / `孤组` / `黑帧` / `duration_over_n` | 质检清单 verdict 判定（孤组 L318、时长超N L432、黑帧静音 L437 附近），改拆筐 |
| 一 | `scripts/probe_scoring.py` | `over_n` / `分数不参与` | over_n 计算 + 降分意图（L662 附近），删降分意图 |
| 一 | `src/liveclip/steps/match.py` | `def _select_groups`（L650） | 取 top_n 处，加硬淘汰过滤 |
| 一 | `docs/adr/035-*.md` | `技术淘汰` | 决策 4 + 2026-12-15 supersede 标注（本决策权威口径） |
| 二 scoring 正式化 | `scripts/probe_scoring.py` | 头部说明（L1–110）+ 主函数 `def ` | 搬迁进 `src/liveclip/steps/scoring.py`，阈值/权重/词库一字不改 |
| 二 | `src/liveclip/steps/__init__.py` | `STEPS` | 注册新 step |
| 二 | `scripts/run_batch.py` | `scoring` / `probe_scoring` | 编排层调用处改为正式 step |
| 二 | `docs/adr/036-*.md` | `阈值` / `权重` | 打分初值口径（红线：不改） |
| 三 max-items | `scripts/run_package.py` | `max_items` / `max-items` | 出片截断处 |
| 三 | `scripts/run_cover.py` | `max_items` / `sku` | 封面过滤逻辑，改「跟成片走」 |
| 四 无人台帧 | `src/liveclip/cover.py` | `TORSO_FRAME_PROMPT` / `locate_torso_frame` | 分层判据 prompt + `frame_type` 返回 |
| 四 | `docs/adr/041-*.md` | `人台` / `廓形` | 人台帧判据口径 |
| 八 品类自适应 | `src/liveclip/cover.py` | `build_vision_prompt` / `extract_visual_attrs` / `fields_for_category` | 三档全列 + M4 自判 `category` |
| 八 | `scripts/run_cover.py` | `--category` / `不给 category 硬失败` | category 参数退役 |
| 八 | `scripts/run_batch.py` | `--category` | 去掉 `--category` 传递 |
| 八 | `docs/adr/041-*.md` | `品类来源` / `LLM 视觉自判` | 决策 2 supersede 口径（权威） |
| 五 切组参数收敛 | `src/liveclip/core/config.py` | `max_group_duration` / `gap_seconds` | 两处 config 类默认值（L642/745 附近） |
| 五 | `src/liveclip/steps/subcopy.py` | `max_group_duration` / `gap_seconds` | config 默认值 |
| 五 | `scripts/run_recut_candidates.py` | `max_group_duration` / `gap_seconds` | CLI 默认值 |
| 六 词库落盘 | `scripts/probe_scoring.py` | `未命中` / `scoring_report` | 未命中词生成处，改独立落盘 `unmatched_words.json` |
| 六 | `docs/standards/005-fabric-glossary.md` | 只读结构 | 词库结构（本轮不补词） |
| 七 端到端验证 | `docs/research/048-*.md` | §5 / §6 | 遗留 + 验收口径 |
| 七 | `scripts/run_batch.py` | `--line` / `match.mode` | 编排入口 + 验证后恢复 manual |

---

## 任务一：🔴 拆筐「技术淘汰」—— 超时降级为展示，故障/孤组保留硬淘汰（最优先）

**背景（02 已拍板，不要再质疑）**：现在的 `verdict="❌技术淘汰"` 是个筐，装了**三类**判据——① 成片时长 > 60s（超时）、② 黑帧/静音故障、③ 孤组（卖点并集 <3）。其中**只有「超时」是伪故障**：它来自句子吸附外扩，往往是卖点密集的好组（本场组 24=63.2s 第2名、组 35=68.4s 第8名），且 2.0 已接 trim15 精剪后「组 ≠ 成片」，组超时根本不会导致成片超时。**黑帧/静音、孤组是真故障，必须保留硬淘汰。** 所以「超时」不再淘汰，降级为纯展示；只有故障/孤组才进硬淘汰。

**改法（三处对齐）**：

1. `run_recut_candidates.py`（质检清单）：
   - 删掉「技术淘汰 1：成片时长 > N」这个淘汰分支（约 432–435 行）；
   - 「超时」降级为**纯展示字段** `duration_over_n`（清单仍标「超 60s」供人看，但**不判淘汰**、不进淘汰 verdict）；
   - 「黑帧/静音故障」verdict 改为 `❌ 故障`；
   - 「孤组」verdict 改为 `❌ 孤组`。
2. `probe_scoring.py`：
   - `over_n` 字段**保留为展示**，但核对并删掉 664–666 行附近「超时…分数不参与最终选片」的降分意图与误导性 note —— **超时组正常参与打分**，靠卖点维度自然排序（密集超时组能排前，稀疏超时组自然沉底）；
   - verdict 透传保持原样（`entry.get("verdict")` 原值带进 `quality_score.json`）。
3. `match.py::_select_groups`：
   - 取 `top_n` 前**先过滤硬淘汰组**：`verdict in ("❌ 故障", "❌ 孤组")` 的组直接剔除（在 `sort` 之前 filter），**不过滤超时组**（超时组已无淘汰 verdict，正常参与排序）；
   - 保证候选不足 `top_n` 时也不会硬取故障/孤组。

**验证（不调 LLM，直接 import 实数据）**：本场 `quality_score.json` 重跑后，组 24/35（超时）**保留原分数、可进 Top7**；故障组/孤组被 `_select_groups` 剔除；质检清单里超时组标 `duration_over_n=true` 且**无「淘汰」verdict**。

---

## 任务二：scoring 正式化（任务一修完后做）

1. 把 `scripts/probe_scoring.py` 的打分逻辑搬进 `src/liveclip/steps/scoring.py`，注册进 `steps/__init__.py` 的 `STEPS`。
2. `run_batch.py` 的 scoring 步改为调用**正式 step**（不再是探针脚本）。
3. `scripts/probe_scoring.py` 退役（删除或标记废弃，不再被编排层调用）。
4. **红线：打分函数初值（阈值/权重/词库）一个字不改** —— 只做「探针 → 正式 step」搬迁 + session 化，不调参、不补词。

---

## 任务三：T68 出片口径 —— `--max-items` 只卡最终剪辑数

1. `--max-items` 默认值从 `0`（不限）改为 `5`，**只作用 `run_package.py` 的最终出片**（提交成片条数），不作用过程（subcopy/scoring/match 全量照跑）。
2. `run_cover.py` 改为**跟着成片走**：只给「package 已出片」的组生成封面（读 `_packaged/<ledger_key>.mp4` 存在才出），**不再独立按 sku 过滤 + `--max-items` 截断**。这样封面口径和成片口径天然一致，根除「封面为没成片的组出图」。
3. `match.top_n` **保持 7，不改**（02 已拍板）。

---

## 任务四：T66 无人台帧 —— 分层判据（只放宽，不加调用）

现状：`run_cover.py` 的 `locate_torso_frame` 抽 6 帧网格 → M4 按 `TORSO_FRAME_PROMPT` 判「人台/模特身上」→ 找不到返回 `None` → `CoverError` 硬失败（本场组 3 因此卡死整批）。

**改法（纯 prompt 层，不新增 LLM 调用、不新增抽帧）**：
1. 改 `TORSO_FRAME_PROMPT` 为**分层判据**：
   - 首选：衣服穿在人台/模特身上（完整、无遮挡）；
   - 次选：完整挂拍帧（衣架挂拍、衣服整体可见、有自然轮廓）、主播双手展开衣服展示版型的帧；
   - 排除：揉皱、手遮挡、局部特写（袖口/领口特写）——**这类不能判廓形，宁可跳过也不选**。
2. M4 返回时**多一个 `frame_type` 枚举字段**（如 `人台 / 挂拍 / 展开 / 其他`），`locate_torso_frame` 一并返回 `(frame, frame_type)`。
3. 下游封面文案消费 `frame_type`：**非人台帧不写「上身效果 / 袖子」这类表述**（这类表述只对「穿在身上的轮廓」成立，挂拍/展开帧写了就是张冠李戴）。
4. 只有「连挂拍/展开都没有、全是揉皱特写」才返回 `None` 失败——但此时**该组跳过、不拖垮整批**（见任务三第 2 点，cover 跟成片走，单条失败不卡批）。

---

## 任务八：🔴 品类自适应 —— `--category` 退役，LLM 视觉自判（02 刚拍板，最优先）

**背景**：`--category 上装` 是**整场一个值**，而一场直播必混上装/下装（本场组 24 香云纱裤=下装、组 15 马面裙=下装、组 3 包臀裙=上装）。整场单一 category 会把下装组按上装字段识别（拿「领型/袖子」问一条裤子）⇒ 封面保真清单写错行。且飞书选品表「品类/名称」字段未维护、不可信，**一律不接**。

**改法（品类来源三层，一次 M4 调用内完成，不加调用次数）**：

1. `cover.py::build_vision_prompt` 改为**三档全列自适应**：
   - prompt 先让 M4 判断「图 B（人台帧/展示帧）上的服装品类」，输出 `category`（`上装`/`连体`/`下装`）；
   - 三档字段清单全列（上装 8 / 连体 10 / 下装 7），每个字段带说明；
   - M4 看图自选品类，**只输出该品类适用字段**（下装不输出 `collar`/`placket`/`sleeve`/`fastening`；上装不输出 `length`/`waist`/`leg`）。
2. `cover.py::extract_visual_attrs` 去掉外部必传 `category`：
   - 签名改为「可选预判 hint」（画面语义/名称的品类词）作**软提示**写进 prompt（「名称像下装，但以你看图为准」），不给 hint 也照常自判；
   - 解析时读 M4 返回的 `category`，用它校验字段归属（下装却输出 `sleeve` ⇒ 标异常交人，不静默）。
3. `scripts/run_cover.py`：删「不给 `--category` 硬失败」逻辑，`--category` 参数**退役**（删 CLI 参数，或改为「强制档调试开关」默认不传=自适应，02 倾向直接删）。
4. `scripts/run_batch.py`：去掉 `--category` 的定义与传递（两处 `cover_argv += ["--category", ...]`）。
5. **兜底**：M4 判不出 `category`（空/非法）时**不硬失败**——三档全列本身就让 M4 自选，判不出说明这组封面本就存疑，按「上装默认字段 + 标注 category 为空交人」处理，不卡批。

**红线**：不增加 M4 调用次数（自判并进现有双图识别一次调用）；不接飞书选品表任何字段；画面语义 hint 若做，从 match 已产出的 `video_description` 取，**不额外调 LLM**。

---

## 任务五：切组参数收敛 config.toml（工程重构）

切组三参数（`gap_seconds` / `max_group_duration` / `min_selling_points`）现在散在**三处**：`run_recut_candidates.py` CLI 默认、`subcopy.py` config 默认、`config.toml`。

**收敛成单一来源 `config.toml`**，三处代码都只读 config，不再各自带默认值。改完用 dry-run 确认三处读同一值（否则组号错位 = 张冠李戴，这是 RES-048 §1.1 记过的隐患）。

---

## 任务六：词库未命中词独立落盘（迭代闭环的输入）

打分脚本现在把「未命中卖点词」只写进 `scoring_report.md` §6 内嵌。**改为额外落盘一份** `scoring/unmatched_words.json`（结构化：`[{word, count}]` 或等价），供后续「review → 补 STD-005 词表」迭代用。本轮**不补词**（词库迭代是持续闭环，02 另行驱动）。

---

## 任务七：端到端 llm 档验证（硬交付项，不可省）

任务一~六 + 任务八全部完成后，`match.mode = llm` **走 `run_batch.py` 端到端真跑一轮**（**不再传 `--category`**），验收：
- match 的 Top7 组号里**不含「故障/孤组」**（任务一生效；超时组允许进入，属正常）；
- 🔑 **品类自适应生效**：本场混装，下装组（组 24 香云纱裤、组 15 马面裙）的封面字段按「下装」分派、**不出现 `collar`/`sleeve` 等上身字段**，上装组按「上装」分派——这是本轮最关键验证点；
- `upload_prepare`【关口2】**能走到**（上一轮卡在 cover，这次应过）；
- 出片 ≤5 条，封面只跟成片走；
- 无人台帧的组跳过、不卡整批。

**注意**：
1. 长任务一律 **background 跑**（沙箱前台 timeout 上限 10 分钟）。
2. **验证跑完，`config.toml` 的 `match.mode` 恢复 `manual`**（生产默认档，本轮验证结束即收尾）。

---

## 全局红线（违反即返工）

1. **不绕过编排层**：端到端必须走 `run_batch.py`，不许手动逐个调脚本兜底。
2. **报错查根因，不重跑糊弄**：任何失败先定位（脚本、退出码、确切信号），不「重跑即好」。
3. **打分初值不改**：阈值/权重/词库一个字不动（任务二红线）。
4. **不碰测试**：单测交 04，你只写实现。
5. **账本不删不改**：`data/ledger/` 是已发事实账。
6. **恢复默认档**：端到端验证后 `match.mode` 恢复 `manual`。
7. **品类不接飞书**：飞书选品表「品类/名称」字段未维护不可信，一律不读不依赖（任务八红线）。

## 单测方向（交 04，你只列清单不写测试）

- 质检清单：超时组标 `duration_over_n=true` 且**无淘汰 verdict**；故障组 `❌ 故障`、孤组 `❌ 孤组`；
- 打分脚本：`over_n=True` 的组**正常参与打分**（`final_score` 与超时无关、不为 0）；
- `match._select_groups`：过滤 `verdict ∈ {❌ 故障, ❌ 孤组}`；候选不足 `top_n` 时不硬取硬淘汰组；超时组可进入；
- `run_package --max-items 5` 只截出片、默认值=5；
- `run_cover` 跟成片走（只给有片组出封面）；
- `locate_torso_frame` 分层判据 + `frame_type` 解析 + 排除揉皱特写；
- `build_vision_prompt` 三档全列 + M4 自判 `category` + 按品类字段校验（下装不输出 `collar`/`sleeve`）；
- `run_cover` / `run_batch` 不再要求/传递 `--category`；
- 切组参数三处读同一 config 值。

## 交付物清单（回来时报告）

- [ ] 任务一：技术淘汰拆筐 + 验证结果（超时组保留分数可进 Top7，故障/孤组被 match 剔除）
- [ ] 任务二：scoring.py 落地（probe 退役），初值未改确认
- [ ] 任务三：max-items 只卡出片 + cover 跟成片走
- [ ] 任务四：分层判据 + frame_type + 封面文案调整
- [ ] 任务五：切组参数收敛（三处读 config.toml）
- [ ] 任务六：unmatched_words.json 落盘
- [ ] 任务八：品类自适应（三档全列 + M4 自判 category + `--category` 退役）
- [ ] 任务七：端到端 llm 档验证结果（Top7 无超时组 / 品类分派正确 / 关口2 走到 / 出片≤5）+ `match.mode` 已恢复 `manual`
- [ ] 遗留问题（若有）
