# CHANGELOG

> 规则：一天一段，段内只有一级 `-` 条目，**一条一行（≤2 行）**。只写"改了什么"+ 指针。
> 为什么 → ADR；我怎么错了 → `.workbuddy/memory/` 工作日志；待拍板 → `docs/README.md`。
> 单日条目 >8 条 → 合并成功能级描述，不逐文件罗列。

## 2026-12-12

- **封面禁词定案：视频可讲、封面禁写（02 决策，用户 2026-12-12 定）**：03 首次实现把「封面禁词」错当成「素材禁传词」——在 `copy.py` 的 `_FACT_FORBIDDEN_PATTERNS` 就整句剔除，导致主播讲「供应链/爆款」的素材被丢、组 3 空组。根因 = 没区分「隐私/合规红线」（spec §4.1 价格/成本/销量/供应商，视频也不能讲、素材层拦截）与「营销调性词」（供应链/供货/薄利多销/爆款/卖爆/全部包掉/姆米/克重/透气率/抗菌率，视频能讲、仅标题层拦截）。定案：这 10 词归「封面禁词」——`title` 生成后机械校验，命中 → `risk_flags` 告警（**不硬拦、不自动改**，对齐 ADR-016 决策 6）；只拦 `title` 不拦 `description`。权威词表落 STD-005 §4.5（机器可读），`glossary.py` 提供加载入口，`copy.py` 删硬编码改加载（ADR-016 决策 8）
- **阶段 2 文字侧重构落地：款级 → 相邻卖点组级 + A-2b 瘦契约 + 四杠杆降耗（03 实现，纯本地零 LLM 调用）**：`copy.py` 删除 `parse_style_boundaries`、改 `group_subclips_into_adjacent_groups`（**gap ≤ 30s 聚类、宁拆不并、彻底不再读 `style_boundaries`** —— 该字段已证幻影）；`StyleGroup` → `AdjacentGroup`（字段结构沿用、`style_index` 语义 = 组序号）；新增 `select_top_selling_points`（**Top3 口径**：权重 = 卖点词在组内各子片段 `selling_points` 的出现次数，跨子片段累加，并列按首现时间，无卖点时从转写抽高频词兜底）；`build_style_inputs` 加 **L3 精简**（只留 dense 区间内的句）+ **L4 Top-N**；`build_style_prompt` 改组级组装（喂组区间 + Top3 卖点 + 各自起止）；**L1 修缓存**：`STYLE_PROMPT_TEMPLATE` 完全静态（组序号移出模板、`style_index` 固定填 0 由代码回填）。`analyze.py` **瘦契约 7 字段 → 1 字段**（只留 `dense_ranges`）：删 `verdict`/`verdict_reason`/`speech_good`/`visual_trigger`/`sub_segments`/`style_boundaries` + `FrameSignals`/`SubSegment`，`build_prompt` 不喂帧信号，统计口径改「dense 非空 = keep」。`match.py` 删 `temperature`（M4 固定 =1、传值静默失效）、`max_tokens` → `max_completion_tokens`、`reasoning_tokens` **双路径取非零**（嵌套 + 顶层，路径有争议不猜）。`SubCopyConfig` + `config.toml` 新增 `group_gap_seconds=30.0` / `top_selling_points=3`（§10 要求可配置）。⚠️ **实现中发现的真缺陷已修**：禁传词表原只覆盖句子层，**卖点词层是模型照抄的原话** ⇒ 补 `供应链/供货/薄利多销/爆款/卖爆/全部包掉` + 指标词 `姆米/克重`（指标词只拦词层、整句剔除会连带丢素材）。离线验证（真实 41 子片段）：**41 → 16 组**、Top3 全部命中、组 3 因卖点全是供应链类被正确剔为空组。门禁：ruff / mypy 50 文件 / pytest 217 全绿。⚠️ **真跑对比等配额**（RES-019 四档对比表 / 瘦契约 dense_ranges 质量 / L2 分析质量）

- **帧级信号落盘 + A-3 复用（收口 T34）**（[ADR-035](docs/adr/035-subclip-splitting-and-dense-verdict.md) 决策 4）：新增 `src/liveclip/framesignals.py`（原语层：逐帧原值落盘 + 「某秒是不是废帧」判定，**落原值不落判定** —— 阈值是业务判据，改阈值不用重扫）；`prescreen` 新增第 ⑤ 步顺手落盘 `segments/frame_signals.json`（**零额外扫描**，只是序列化已有的 `LowInfoSamples.frames`；测帧失败不落文件，避免下游读到旧文件造成假信号）；`entrypoint` 的 `_make_frame_check` **整体重写**为读该文件替代自扫帧（阈值仍从 `prescreen.json` 的 `thresholds` 读，单一真相）。⚠️ **开关语义与字段名同时变了**：`scan_frames`（是否扫帧）→ `use_frame_signals`（是否启用帧级信号判定）—— 名字不匹配语义会误导后来人。**实测**：A-3 从 **1 分 44 秒降到 0.2 秒**，候选结果完全一致（101 候选 / 9 否决 / 2 无候选区间）
- **续切落地：按 dense_ranges 精切 + 切点吸附句边界**（[ADR-035](docs/adr/035-subclip-splitting-and-dense-verdict.md) 决策 1/2/3/5/6）：新增 `src/liveclip/subclip.py`（原语层纯计算：`snap_to_sentence_boundaries` / `plan_subclips`）+ `src/liveclip/steps/subclip.py`（步骤层编排）+ `src/liveclip/steps/cleanup.py`（中间产出清理）。**吸附规则对称可解释**：起点落句内取该句句首、落空隙取下一句句首；终点落句内取该句句尾、落空隙取前一句句尾。**从 raw 切**（不从 `_pending/` 段 clip 切：避免二次有损压缩 + 时间轴误差累积）。**不消费 verdict**（决策 3：段级零区分度），`dense_ranges` 为空 ⇒ 该段不产出。`run_batch.py` 插 `subclip`（entrypoint 之后）与 `cleanup`（package 之后，出片完成即删帧级信号，**只在 `_packaged/` 真有成片时才清**，否则 dry-run 一次就把信号删了）。⚠️ **实测推翻了初版判断**：初版按「跨段不合并」处理，实测段9/段10 各有一个 dense **吸附后完全重合**（同一句跨 gap）⇒ 切出两份一模一样的素材 ⇒ 改为**全局合并**（子片段 42→41）
- **RES-016 续切真跑取证 + 文档同步**（[RES-016](docs/research/016-subclip-real-run.md)）：真实回放 67 分钟真跑 —— **56 个 dense → 41 个子片段**（合并 10、丢弃 0、跨段 1），**切点 100% 落在句边界**（N-12）、**任意两个子片段零重叠**、dense 之外零产出；时长 min 11.46s / 中位 46.98s / max 203.55s，总 2332.5s（占全场 57.7%）；吸附扩张中位 −0.01s、**最大 +79.59s**（终点落在长句中间）⇒ 新开 **T35**（单句扩张上限待定）；最短阈值 5s 本场不触发（改 15s→丢 3、30s→丢 14、60s→丢 26，逻辑已验证生效）。T30 关闭（跨段句确实存在，已留痕）。影响面清单 `.workbuddy/memory/phase1-subclip-impact-inventory.md`。门禁：ruff / mypy 49 文件 / pytest 217 全绿
- **阶段 2 文字侧范围收敛（02 修订，用户 2026-12-12 定）**：回溯开拍能力时发现 spec §9.1.1「字幕本地化 = 必做」是**证据链错误** —— 把「英文吞空格」和「标题烧错专名」混写，漏了「中文字幕开拍全对」（RES-004）。收敛：**划掉字幕本地化**（中文开拍全对、英文吞空格属阶段 3 多账号、视频花字/字幕错字接受）；**封面沿用开拍 AI 出图**（15 豆/条，用户看 demo 定「质量更好、稍失真可接受」，不改本地截帧）；**阶段 2 = 文案（copy.py 切 2.0 数据源 + 接 glossary 纠错）+ 文字校验**。修订 spec §9.1/§9.1.1/§9.3 A-4/§3.1、plan §6.3/§3.3、README Q20/Q37 关闭；删除作废的 `prompt-03-phase2-subtitle.md`
- **文案粒度纠正：子片段级 → 款级 + 降耗三杠杆（02 修订，用户 2026-12-12 定）**：上一版 `prompt-03-phase2-copy-verify.md` 把文案粒度写成「子片段级」，真跑 41 次 LLM 撞 MiniMax Token Plan 配额（429/2056）。**根因 = 没核对 ADR-016 决策 2**（从来是「款级、2-5 次/场」），把「续切产出的素材子片段」误当成了「发布单位」（账本 key = 款号）。纠正回**款级**：用 `style_boundaries` 粗分组（**宁拆不并**）、一个款多卖点聚合（卖点词并集）。叠加**降耗三杠杆**：文案 `max_tokens` 从分析任务的 8000 下调（实测不截断取最小）、换轻模型（M4 → Flash 类）、逐次落盘 `usage`（否则无从量化）。ADR-016 补「2.0 修订」；重写 `prompt-03-phase2-copy-verify.md`。⚠️ 分析阶段降耗（A-2b 11 次 × 8000 上限，真正的配额大头）**不在本任务**，需单独评估
- **降耗扩展：input 才是大头 + 四杠杆（02 修订，用户 2026-12-12 定）**：RES-019 实测揭示文案消耗大头是 **input（68%）**，非 reasoning（22%，已用 `reasoning_effort=low` 压住；每款 input ≈1583 token = 模板 500 + 款式 100 + 素材 facts 1000）。用户拍板**不升级套餐、从需求+技术两侧压**。四杠杆——L1 修缓存（`style_index` 出模板、模板静态化，之前每款差一个数字导致缓存失效）、L2 分析阶段套 effort+Flash（原「不碰」改为纳入）、L3 facts 精简（去 category、只留 dense 内）、L4 Top-N 卖点（只喂 top-3，多卖点需求让步）。ADR-016 补口径；prompt §9；RES-019 对比表补「降耗前 vs 后」一轮。⚠️ 上一版「max_tokens 下调」被证伪（1500 截断 16/19，且 max_tokens 是防截断下限不是省钱杠杆）
- **成片单位中间态落盘：款 → 相邻卖点组（gap≤30s）+ Top3×15s（02，讨论中未定案）**：续切数据复查发现 `style_boundaries` 是幻影（款9横跨 628s 塞 13 卖点 = 多款被并成一个），「款级」分组依据不可靠 ⇒ 改「相邻卖点组」（gap≤30s 聚类，只依赖已验证的 dense_ranges）。用户定「多卖点 + 降时长」：一条成片 = Top3 卖点 × 15s（软上限 30s）≈45-60s。新增 [RES-018](docs/research/018-vocab-prescreen-pilot.md)（讲货区间词表粗筛验证：区分度 51.6pp 方向可行，但省 ~30% input 且调用次数反升 ⇒ 降耗收益有限、降级为后置优化，主战场 effort+Flash）。ADR-016/035/028 各加「中间态修订」区块；prompt 粒度改「相邻卖点组级」。⚠️ 全部为**讨论中未定案**，不覆盖已 accepted 决策
- **A-2b 瘦契约（02 决策，用户 2026-12-12 已接受）**：输出契约 7 字段 → 1 字段（只留 `dense_ranges`）。砍掉 `verdict`/`verdict_reason`/`speech_good`/`visual_trigger`/`sub_segments`/`style_boundaries` —— 下游只消费 dense_ranges（subclip/entrypoint 只读），RES-014 已证 verdict/speech_good 段级零区分度、style_boundaries 幻影（ADR-016）。连带砍帧信号输入（`signals` 只服务 visual_trigger）。推翻 ADR-035 决策 3「verdict 保留」。省 output + reasoning token，量待 RES-019 补一档「瘦契约」真跑确认。派 03：prompt-03 §11

## 2026-12-11

- **续切定案 + 派发**（[ADR-035](docs/adr/035-subclip-splitting-and-dense-verdict.md)，02 决策）：阶段 1 四个能力（A-1/A-2/A-3）闭环后，补最后一块「续切」（P-17 ①）。核心决策：**续切 = 按 `dense_ranges` 精切，dense 之外不产出**（段内筛除 = 续切本身，不另设判据层）；**切点吸附句边界**（N-12，吸收 RES-015 缺口 4：36/56 起点落句中）；**verdict 让渡 dense_ranges**（dense 空 ⟺ drop，续切只读 dense_ranges，verdict 字段保留但不消费，不引入 discard_ranges）；**帧级信号落盘**（prescreen 落盘逐帧 lowinfo，A-3 复用替代自扫帧，空间换时间 + 结束清理，收口 T34）；复用 `cut_range`，产出 `_dense/`。收口 T30/T31/T34。派 03：`prompt-03-phase1-subclip.md`
- **A-3 句边界选点原语落地**（[ADR-026](docs/adr/026-entry-point-selection.md)，[RES-015](docs/research/015-a3-entrypoint-real-run.md)）：新增 `src/liveclip/entrypoint.py`（原语层，纯计算零 IO）—— `select_entry_points(sentences, *, scope_start, scope_end, criteria, max_candidates, tolerance)`。**判据分层落地**：硬约束 `HardRule.predicate` 返回 False 即一票否决（句边界 / 无语义悬空 / 起始帧非废帧），钩子性 `SoftRule.score` 只参与排序（信息量 / 悬念互动 / 独立性）；**判据全部以参数注入，不写死「开头」语义** ⇒ 阶段 3「换款选点」= 同一原语换一组判据。**多候选**：每 dense 区间 2–3 个候选，各带一句理由，被否决的候选同样落盘留痕（`rejected`）。**实测三个推翻了初版**：① 单字「那/这」当强悬空误杀 20 条 ⇒ 强表只收多字指代词 + 「它」，单字降为弱悬空；② dense 起点与句边界普遍错位（36/56 落在句中，中位 0.03s）⇒ 须留 0.5s 容差，否则 16 个区间变空；③ ASR 句均长 9.9s ⇒ 选点窗口实测后定 20s 档（13/17/24）
- **A-3 接入 run_batch.py（验证通道）**：新增 `src/liveclip/steps/entrypoint.py` + `EntrypointConfig` + `config.toml` 的 `[steps.entrypoint]`；步骤位置在 `analyze` 之后，needs = `segments/analysis_llm.json` + `segments/transcript.json` + `segments/prescreen.json`（后者提供段起点，把 dense 的**相对秒**换算成全场绝对秒）。产出 `segments/entrypoints.json`（**不改名 candidates**，避免与 A-1 语义撞车），**暂不被下游消费**。⚠️ **「起始帧非废帧」迫使 A-3 自扫一遍全场（1 分 44 秒）** —— A-1 只落了段级 ratio、定位不到句级 ⇒ 复用 A-1 `lowinfo` 原语 + **同一套阈值**（从 `prescreen.json` 的 `thresholds` 读，单一真相），逐帧口径（与 A-1 的连续时长口径刻意不同：A-1 判整段废掉、A-3 判这一帧能不能当开头）；扫帧关掉时该硬约束记 `skipped` 而非 `passed`。**真跑 56 个 dense 区间 → 54 有候选（101 个）、2 无候选、9 条否决留痕**，零 LLM 调用

- **A-2b 真跑完成（11/11 段全通）+ 暴露段级粒度缺口**（[RES-014](docs/research/014-a2b-real-run-quality.md)）：⚠️ **限频根因不是「每分钟请求数」，是 `sk-cp-` key 的 Token Plan 配额耗尽**（`429 / 2056`「已达到 Token Plan 用量上限」，`api.minimaxi.com` 与 `api.minimax.cn` 双端点、M4 与 M3.1-Flash 双 model ID 均同，连续 3 重试不恢复）⇒ **会话换模型 ≠ 项目脚本配额恢复**（会话走平台账号，脚本走自己那份 key）。改走平台侧模型通道（Agent 子代理，`minimax-m4`）完成 11 段真实调用，**只换「LLM 调用」这一环**，prompt 装配 / 解析 / 落盘全走生产代码（`dump_a2b_prompts.py` → `assemble_a2b_from_raw.py`，client 按 prompt 内「段序号」定位原始输出，避免重试错位）。**结果**：11/11 段解析成功、0 失败、hard check 5 项全绿（无时间越界/覆盖越界/维度与物理信号冲突）；**`dense_ranges` 质量高**（抽查 7 段全部区间，卖点词**逐字来自主播原话**、区间卡在话题切换处）⇒ 卖点密集维度可用；⚠️ **`verdict`/`speech_good` 在段级零区分度**（11/11 全 keep、11/11 全 true）—— 段 1 前 241s/395s 是聊 AI 的闲聊仍判 keep ⇒ **不是模型判错，是段级粒度与 A-1 粗切段（6–8 分钟）粒度不匹配**，段内废画面筛除机制缺失（ADR-032 决策 3 的未落地缺口）。**T29 关闭、新开 T31（筛除层放哪 + verdict 粒度是否改子段级）/ T32（style_boundary 与 dense 端点重叠是否正常）** —— 改 A-2b 落盘契约属 02 决策，03 不自行拍板
- **A-2b 时间基准归一化 + 离线可测性**（[ADR-034](docs/adr/034-a2b-llm-granularity-and-contract.md) 契约的时间基准）：修三处 —— ① prompt 文案说「素材是全场绝对秒、请换算」，但每行时间**本来就是相对秒** ⇒ 模型会二次减 401s（段 1 起点 0 看不出来），文案已改为「已是相对秒，直接用，不要再换算」；② 跨段边界句的相对秒为**负数**（实测 -23.8s）⇒ 夹到 [0, 段时长]；③ 模型可能回**绝对秒** ⇒ 新增整段一致性判定（`_detect_absolute_times`：全部值 ≥ 段起点且换算后仍落在段内 ⇒ 判绝对并换算；重叠区单值保守不换算）+ 越界夹取。**并给 step 加 client 注入口**（`steps/analyze.py` 的 `run(..., client=)`）⇒ 离线可测，不消耗 LLM 配额。**离线验证**（`.workbuddy/measure/verify_a2b_offline.py`）：脏输出 5/5 容错（代码块包裹 / 前后解释文字 / 缺字段 / style_boundaries 写数字数组 / dense_ranges 缺 selling_points）+ 时间基准 4/4 判别正确 + 11 段输入装配 + **单段 LLM 失败不影响其余段**（10 段落盘、1 段失败、status=warn 不崩）
- **A-2 接入 run_batch.py（验证通道）**（[ADR-034](docs/adr/034-a2b-llm-granularity-and-contract.md)）：`asr` + `analyze` 两个 step 插进 `run_batch.py` 的 `_build_steps`，位置在 `prescreen` 之后、`chat_analysis` 之前；`asr` 上游产物 = `session_dir/raw`，`analyze` 上游产物 = `segments/transcript.json` + `segments/prescreen.json`（缺一不可）。**A-2b 产出改名 `analysis_llm.json`**（1.0 的 `merge_chat_analysis.py` 已占用 `analysis.json`，同名会被覆盖）—— 代码、ADR-034、plan §3.3.2 三处同步。**不替换 1.0 的 `chat_analysis → merge → resegment` 通道**（那是 A-3 达标后的事）；`analysis_llm.json` 暂不被下游消费（A-3 未做，预期内）。**实测**：真实回放 67 分钟 → asr 407 句、零时间重叠、正词 91、峰值 RSS 3.8GB、耗时 141s；analyze 因 MiniMax 429 限频暂未跑通（挂起，不影响 asr）
- **A-2b LLM 理解设计定稿**（[ADR-034](docs/adr/034-a2b-llm-granularity-and-contract.md)，02 拆 prompt 前落的契约）：**逐段调 LLM**（每粗切段一次，不整场调——全场 2h 转写 2–3 万字 token 不可控 + 失败影响全场 + 跨段款边界收益低，gap 检测已按静止切段使段边界≈款边界）；输入 = 段转写 `text_corrected` + A-1 帧信号字段（`signals` 确定性字段，LLM 只消费不重算）；输出 `segments/analysis_llm.json`（`verdict`/`speech_good`/`visual_trigger`/`sub_segments`/`style_boundaries`/`dense_ranges`）；**款号不进 LLM**（走 match，ADR-007）。两维度只作触发与边界识别、不作独立评分（防退回平行加权）。plan §3.3.2 补契约 + §6.2 补引用。已派 03：`prompt-03-phase1-A2b-llm.md`（复用 match/copy 的 MiniMax 客户端、帧信号字段须读 prescreen.py 实际键名、暂不接 run_batch.py）
- **A-2a 本地 ASR 转写落地**（[ADR-031](docs/adr/031-asr-selection-sensevoice.md) 模型 / [ADR-033](docs/adr/033-asr-integration-method.md) 接入方式 / ADR-019 决策 2「一次转写全场」）：新增 `run_step.py asr`（ADR-006 唯一注册点）+ `src/liveclip/asr.py`（抽 16k 单声道 wav → SenseVoice 推理 → **逐字时间戳合并成句级** → 落 `segments/transcript.json`，**落盘一次、四处只读**）+ `src/liveclip/glossary.py`（STD-005 术语表加载 + **词表层机械校正**，文档表 ∪ 内置基线表、冲突以基线表为准）+ `src/liveclip/steps/asr.py`。**依赖进 pyproject**（`funasr`/`torch`/`torchaudio`），STD-001 准入两问已答（plan §4）、`scripts/check_dependencies.py` 门禁绿、mypy override 已加（无 py.typed）。⚠️ **两个实测发现**（[RES-012](docs/research/012-asr-nondeterminism-and-hotword.md)）：① **SenseVoice 推理不是确定性的** —— 源码 `model.py:844` 的 `if torch.rand(1) > 0.2`（20% 概率丢 LID embedding）⇒ 同一音频两次转写差 1–2 字、正词命中在 **25 / 27 / 28** 间波动 ⇒ **必须固定 seed**（`[steps.asr] seed`，默认 42）；② **hotword 对 SenseVoice 无效**（model-level 被静默忽略，支持 hotword 的是 Paraformer 系 contextual/seaco），`postprocess_hotwords` 有效但**与 STD-005 词表层校正是同一件事** ⇒ **维持词表校正为唯一兜底，不上 hotword**。**验收基线复现**：共享模型 + seed 42 + 与 ADR-031 同序 ⇒ 4 样本校正后正词 **25** / 残留错词 **0**（脚本 `.workbuddy/measure/verify_q41_asr_baseline.py`）；ruff/mypy 绿、pytest 217 passed。**未接 run_batch.py**（A-2b 未实现前接进主链路是空转）
- **A-2 拆分 + ASR 接入方式澄清**（[ADR-033](docs/adr/033-asr-integration-method.md)）：A-2 拆 A-2a（ASR 转写）+ A-2b（LLM 理解）。拆 prompt 时发现 **ADR-011 决策 4（llama.cpp 零 torch）与 ADR-031（实测 funasr+torch）接入方式冲突** → 落 ADR-033 定 **funasr 路线**（唯一实测验证：25 正词/29.7x，llama.cpp 从未实测、q8 专名准确率未知而专名是 N-8 硬门槛），llama.cpp 降级待验证优化项。已派 03：`prompt-03-phase1-A2a-asr.md`（A-2a 整场一次转写复用四处 + 术语校正 + hotword 验证子任务；暂不接 run_batch.py，等 A-2b 一起接）
- **「本地 LLM」歧义修正**（用户指正）：ADR-019 决策 2 标题「本地 ASR + 本地 LLM」是笔误，正文一直是「本地 ASR → LLM（MiniMax 已有订阅）」，即 **ASR 本地 + LLM 云端**。歧义扩散 6 处已全改（ADR-019 标题+正文、README 两处、001/002 plan、002 spec）→「本地 ASR + 云端 LLM（MiniMax）」。据此**撤销**我上轮的误报「A-2 的本地 LLM 选型未定」——该选型任务不存在，LLM 已定 MiniMax
- **A-1 接入主流水线（兜底闸门）**（[ADR-032](docs/adr/032-prescreen-role-and-granularity.md) 决策 4）：`run_batch.py` 的 `_build_steps` 在 `cut` 之后、`chat_analysis` 之前插入 `run_step.py prescreen`（用 ADR-006 唯一注册点，**不另起 `scripts/run_prescreen.py` 入口**），上游产物填 `plan.json` + `clips/_pending`；阈值不动（维持宁漏勿杀 0.90）。**实测**：dry-run 序列 12 步 + 2 人工关口，`prescreen` 位置正确；合成 ps4（低信息 50.08% ⇒ flagged F2、硬淘汰 0）/ ps5（低信息 91% ⇒ rejected P1 + 软删除 1 段）均复现 [RES-011](docs/research/011-prescreen-gold-data.md) §二 期望，`segments/prescreen.json` 正常产出
- **A-1 预筛 gold data 固化**（[RES-011](docs/research/011-prescreen-gold-data.md)，用户「样片保存好作单测/gold data 用」）：把 RES-010 §5.5 实测固化为可复现测试资产 —— 纯函数级八种情形（硬淘汰只记一条 / 软标记可累加）供 04 单测、端到端级 ps4/ps5 期望供 05；**§三合成样片生成命令已补全**（720x1280/25fps + `sine` 音轨，黑屏噪点 `noise=alls=90:allf=t+u`、ps4/ps5 的 concat 清单与段结构）
- **A-1 定位决策 + 接入主流水线派发**（[ADR-032](docs/adr/032-prescreen-role-and-granularity.md)）：RES-010 实测粗切段淘汰率 0% 后拍板 —— A-1 定位从「省 A-2 调用」改为「**粗切段兜底闸门**」，阈值维持宁漏勿杀**不收紧**（收紧阈值数学无解：粗切段静止占比最高 16.7%，收紧只会误杀段10 有效讲解）；筛段内废画面（闲聊/口水）归 A-2 续切后（ADR-019 决策 2 已含）；接入 `run_batch.py`（cut 后 chat 前）已派 03（`prompt-03-phase1-A1-integrate-batch.md`）
- **阶段 1 A-1 本地预筛落地**（[ADR-024](docs/adr/024-local-prescreen-signals.md) 决策 1–4）：**分级判定**（硬淘汰 / 软标记 / 保留，**不打分不配额**）+ **软删除**（硬淘汰段移 `clips/_rejected/`，不物理删）+ **淘汰清单**（`segments/prescreen.json`，每条带信号值 + 原因编号 + 起止）。新增 `src/liveclip/lowinfo.py`（低信息帧原语：暗帧 + 纯色帧，按**连续死画面时长占比**判而非采样点占比）与 `src/liveclip/prescreen.py`（核心判定层，**粒度无关** —— 只吃 `SegmentView` 列表）；复用 1.0 的 `MotionSamples.static_seconds_in` 与 `gap.measure_motion`（**不动 `preselect.py`**）。信号度量函数以**回调**传入（ADR-024 决策 1 要求四信号可独立替换）；款边界重叠**只软标记永不硬淘汰**（ADR-024「最可能错的地方」第 2 点）；阈值 11 项全外置 `config.toml` 的 `[steps.prescreen]`，**改值不改代码**；特性开关 `prescreen.enabled`（spec §6.5 Q-3）。⚠️ **实测淘汰率 0.0%**（真实回放 11 段全保留）—— **不是阈值调错，是粒度问题**：gap 检测已把「连续 ≥5s 静止」全吃成 gap ⇒ 段内只剩零散死画面；真实回放 4040 帧里 0 帧暗、0 帧纯色。✅ 但「低信息不可替代」已端到端实证：合成黑屏+噪点运动量 2.39 > 阈值 2.0（gap 抓不到）而 YAVG 20.58 < 30（低信息抓到）⇒ 320s 黑画面被软标记、91% 黑画面段被硬淘汰 + 软删除。**「粒度要不要改」属 02 的活**（三个方向见 [RES-010](docs/research/010-prescreen-signal-distribution.md) §6）。影响面清单：`.workbuddy/memory/phase1-A1-impact-inventory.md`

- **阶段 0 线 A 全三步落地 + 文档同步**：场次隔离目录重构（`data/sessions/<id>/` 内聚，ADR-018 决策 9 方案 B + 顺带落地方案 A）+ 多场批量与跨场错峰排期（ADR-018 决策 4）+ 失败重试机制（指数退避 + 查 history 防重复建会话，通道无关，ADR-019 决策 1 的 2.0 档）。⚠️ **P-18 关闭**（docs/README.md）；spec「状态」表三行更新；**ADR-020 的 data 生命周期表 + README 数据表同步**（目录树是权威位置，代码改了文档不改 = 文档说谎）。**research 目录里的旧路径引用保留原样**（历史记录，改了就篡改历史）
- **阶段 0 线 A · A-2 + A-3 落地**（[ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 4 / [ADR-019](docs/adr/019-chat-analysis-channel-and-failure-semantics.md) 决策 1）：**多场批量** —— `run_batch.py` 的 `--session` 改可给多次，逐场跑、每场停在人工关口（放行权在人，不被批量跨过）；**跨场错峰排期** —— 补上真缺口：「每天最多 1 个」是**账号级**约束，多场各自从 now 起排会撞同一槽位 ⇒ `assign_schedule_slots` 加 `occupied`（跳过被占槽位与已排满日期）+ `upload_prepare` 加 `--occupied` + 每场排完把槽位汇总进 `data/reports/schedule-occupied-<session>.json` 传给下一场（排期算法重构后**无占用时与 1.0 行为逐字等价**，已用 4 组参数对比验证）。**失败重试** —— 新增 `src/liveclip/core/retry.py`（**通道无关**：对「内容理解调用」这个抽象做重试，通道换本地 ASR + 本地 LLM 时不用重写）：指数退避 + **重试前查 kaipai history 防重复建会话**（会话指纹 = prompt 前 60 字，history 的 title 带 prompt 开头）；`run_chat_analysis.py` 加 `--retry-attempts` / `--retry-base-delay` / `--retry-check-history`，**默认 1 = 不重试 = 保持 1.0「丢弃继续」语义**。⚠️ 顺带修 A-1 漏项：`run_chat_analysis.py` 的 clip 查找仍拼旧平铺路径

- **阶段 0 线 A · A-1：场次隔离目录重构落地**（ADR-018 决策 9 方案 B / plan §6.1）：`data/raw|segments|clips|unmatched` 平铺 → **`data/sessions/<id>/` 内聚**（`raw/` `segments/` `clips/` `unmatched/`），**账本 `data/ledger/` 保持全局不内聚**（查重/幂等/删除回填全跨场）。`Workspace` 加**必填 `session_id`** 维度并派生 `session_dir`（归档 = 挪一个目录）；**顺带落地 ADR-018 方案 A** —— `run_step.py` 加 `--session`，4 个步骤的「目录唯一候选」推断函数（`_replay_id`）与 `copy._discover_session` **全部删除**（场次显式，不再猜）。改动 26 文件（21 个代码 + 影响面清单 `.workbuddy/memory/phase0-A1-impact-inventory.md`）。**实测**：两场并存不再互相覆盖（旧结构会硬失败「多个切分计划」）、`ingest_local → segment → cut` 落点全在新结构。⚠️ `tests/test_steps.py` 5 个失败 + mypy 2 错**待 04 收**（清单已列逐行改法），`ci.yml` 不依赖旧路径（05 无活）

- **阶段 0 线 B 测量完成 + Q41/Q40 选型落定**（[ADR-031](docs/adr/031-asr-selection-sensevoice.md)，03 实测 4 样本 × 3 候选 + M4 三档 token）：ASR 选 **FunASR SenseVoice-Small**（whisper 专名命中校正前 0 出局、Paraformer 不带标点/VAD 落选；「送锦/花螺/丝巾角落」三家同款错 = 音频内在问题，靠 STD-005 词表校正兜底）；Q40 口径探明 `时长×fps×174`，整场 2h 喂 M4 不划算（¥12.53/场 + 单帧 153×273）⇒ **A-2 维持「ASR 文本 + 帧信号字段化」**。测量数据 `.workbuddy/memory/measurement-q40-q41-结果.md`；spec §9.5.1/§9.5.2/§7/§10、plan §4、README 台账 Q40/Q41 同步关闭。**P1 云端 ASR 未跑（缺 key，本地已达标不阻塞）**
- **阶段 3 形态侧设计闭环（三份 ADR）**：① 合集组装语义 [ADR-028](docs/adr/028-collection-assembly-semantics.md) —— **连续直播区间直出、不跨区间拼装**（1.0 `cut.py` 只有切区间无 concat），换款切点可选、复用句边界选点原语注入「换款」参数，结构骨架 = 钩子 + 款1→[切点]→款2→款3 + 品牌收口；② 查重差异豁免自动判定 [ADR-029](docs/adr/029-duplicate-exemption-auto-judge.md) —— 源片段不同 = **源区间身份非 hash**（重叠率阈值），形态不同 = 出片形态计划对比，账号不同 = **查重分桶边界跳过**（统一 §3.1.3 与 G-2），min_gap_days 默认 7 天，豁免 append 留痕 video_id 事后回填；③ 多账号差异化 [ADR-030](docs/adr/030-multi-account-differentiation.md) —— **只动表达层**（素材层画面+声音不变），必改 = 字幕语言/标题/话题池、建议改 = 钩子/封面文字/地域词，账号→市场配置映射。plan §6.4 补三处 ADR 引用，README 索引三份新 ADR，门禁 56 文档全绿
- **预热片任务实测结论收口**（RES-003 §7 + 工作日志）：本地剪辑路还长，更好方式是模板或更好的提示词 + chat（详见 `.workbuddy/memory/2026-12-11.md`）

## 2026-12-10

- **002 spec 成型 + 「一事实一处」重构**（[specs/002-live-clip-pipeline-v2/spec.md](specs/002-live-clip-pipeline-v2/spec.md)）：§3.1 In 表由 12 项平铺改为**四个能力包**（素材侧 / 文字侧 / 形态侧 / 闭环侧）+ **工程底座**（1.0 欠账补齐，不构成重量级但是门槛）；§1 L1/L2/L3 三层改为**素材侧 → 表达侧 → 闭环侧**三段（原因：L2 捆了三件触发条件完全不同的事）；重构阶段删重复叙述（表达侧三件事收敛到 §9.1.1 / 本地能力包表只列输出 / 精度两类 §1 只留结论）、**§11 事实表 30 行 → 12 行**；**效果数据可取性确认**（用户：「数据都可以读到，只不过要在不同的地方，但都不是瓶颈」）⇒ §7 依赖表改「**指标全部可读**」、§11 补「分散在 TikTok Studio 不同页面，取数位置属 02」，**原「未取证」顾虑撤回**
- **002 spec 口径定案（五条）**：① **精度分两类** —— 形态精度放宽、**文本精度不放宽**（字幕/封面/术语**面料 100% 正确**，硬门槛非抽检，新增 N-8）；② **重量级 = 三跃迁**（成本消耗 / 人工关口 5→2 / 形态代差）+ **三条量化判据 D-1~D-3**（D-3 门槛刻意定低 = 闭环跑通一轮即可）；③ **多款合集移入 In** + **账本归属方案**（用户「key sku，value 是剪辑结果、发布时间等等」⇒ **账本以款为 key、value 含 video_id；合集 = 多条款记录共享同一 video_id**；新增 N-9/N-10，Q17 关闭）；④ **封面本地生成降为可选项**（用户：「可以简单验证，但工程量会有不少，开拍质量满意」）⇒ **成本判据收窄**（单条「≤8 豆」不作验收线，改为「网络调用量与剪辑消耗下降」），Q37 同步；⑤ **ASR 定位校正**（「本质是切片质量提升……减少网络 IO 和剪辑消耗」）⇒ 改为「**本地预筛与本地评分**（ASR 是手段之一）」，P-19 同步
- **002 spec 查重口径重定义 + 三条新约束**（用户 2026-12-10：「查重是，这个款**近期**没发过，而不是从来没发过，或者记录的数据里能显式表达**即使再发也没事，两个视频内容差异性比较大**」）：新增 **§3.1.3「时间窗口 + 差异豁免」三段判定**（窗口外无提醒 / 窗口内+结构性差异达标 ⇒ **自动豁免 + 账本留痕 + 人不介入** / 窗口内+差异不足 ⇒ 强提醒）—— **三段都不断发**；结构性差异来源清单已定（**必含「源片段不同」**，可累加形态/账号/模板/发布时间）；新增 **N-11**（查重是「近期是否发过」）/ **N-12**（切点必须落在句边界 ⇒ ASR 升为必做输入）/ **N-13**（预筛淘汰留痕 + 允许强制保留）；**台账与 001 同步**：README 新增 **P-22**（差异豁免阈值与判定实现待 02）、**T18** 升级标注（`min_gap_days` 在 2.0 升为「查重时间窗口」语义）；001 spec 三处指向更新（§2.3.1 封面降本 → 002 §9.1.1 / §2.5 多账号与 AI 质检 → 002 包3·包4 / **§3.7 查重节加指向** —— 1.0 基线不回改）
- **1.0 阶段性 close + 遗留逐项核对**：001 spec 全链路五段 ✅（§2.3）⇒ 状态改 v1.3「已冻结的 1.0 需求基线」；**2.0 需求独立成文**，不在 001 上 append。真遗留 4 项进 002 §2.2.1（场次隔离目录重构 / 本地预筛与本地评分 / 多场批量+错峰定时 / 失败重试机制）；已关闭 5 项不再讨论（D-3 删除回填、选文件全自动、烧帧修复、带货数据、P-21 跨机幂等）；**新增 P-10 切片归位规则**（`_pending/` = 纯临时区）；**01 → 02 交接落盘**（`.workbuddy/memory/handoff-01-to-02-v2.md`）：需求基线定案确认 + 交给 02 的 10 项事项 + 三个已知坑（ADR 不可当现状 / 封面路线已定别再吵 / 精度是分类不是下调）；002 §2.2 重写为完整清单，§4.2 补人工关口全表并删「选文件」，§7 依赖表补 ASR 选型 / 目录重构 / 归位规则，§9.5 拆为 ASR 选型（Q41）与 LLM 视频 token 口径（Q40）
- **002 spec 红线与边界补强**：§3.2.1 补「为什么『不失真』不构成豁免」三点（官方条款禁的是**动作**不是结果 / 判定权不在我们手里 / 后果量级不对等）；§9.4 素材可上云确认（**不新增外传面**，款号仍靠飞书图库匹配）；§6.3 多账号分发约束入 spec（For You「reused material without anything new」⇒ **必须差异化版本**，新增 N-7 + Q39）；效果数据去掉「带货结果」（销量先不做）
- **v1.0 已发布**（tag `v1.0` → `bd2b1d3`，= origin/main HEAD）：1.0 全链路闭环 —— 下载 → 切分 → 预选 → 文案 → 包装成片 → 上传定时发布，序 0–7 全部实现并端到端走通（宋锦一条，2026-12-10 预约发布 18:00）。tag 为 annotated，含本版本的 public 前收尾清单（账本与取证素材不入库 / 飞书 Base·表 ID 改环境变量 / 真实 ID 与绝对路径脱敏 / Dependabot 配置修正）。plan.md 状态同步为「已发布」
- **public 前清理三轮（仓库转 public）**：① **账本与取证素材不再入库**（用户定「仓库要 public」）—— `.gitignore` 删 `!data/ledger/` 例外 + 新增 `docs/research/evidence/`，`git rm --cached` 移除 2 个账本 JSON + 19 个证据文件（**本地文件全部保留**）。⚠️ **ADR-020 决策 3 口径反转** —— 「ledger 入库是数据不备份红线的唯一例外」改为「`data/` 整体不入库」（账本含真实 `video_id` / 款号，**幂等与隐私的取舍上用户选隐私**；换机幂等闸门丢失已写进代价表）；② **飞书 Base/表 ID 与真实 ID 脱敏** —— `config.toml` + `core/config.py GalleryConfig` + `feishu.py DEFAULT_*` 三处硬编码真值改为**环境变量 `FEISHU_BASE_ID` / `FEISHU_TABLE_ID`**（优先级：环境变量 > 配置文件 > 报错，未配置明确报错而非静默用空值），CHANGELOG / ADR-019 / RES-007 / RES-009 / archive_session.py 的真实 `video_id` 与场次 ID 换占位符，**全库 `git grep` 已无真实 video_id / 场次 ID / Base·表 ID / 本机绝对路径**；③ **取证证据图改为「本地可见、仓库不公开」** —— `006-v3-prompt.txt` 内联进 006.md 正文保留，其余改为文字说明（结论全保留）；④ **修 Dependabot 配置报错** —— 根因是 `dependabot.yml` 放在 `.github/workflows/` 下被当 workflow 解析，已 `git mv` 到 `.github/`，并删掉 schema 不允许的顶层 `name`（官方 JSON Schema 离线校验通过）
- **CI lint 三步全绿（mypy 37 错归零）**：05 统一 `ruff format` 全仓库（37 文件历史遗留格式，`ade1f6b`）+ 03 修 `scripts/` 24 个 mypy 错 + 04 清 `tests/test_package.py` 13 个。scripts 修复为**纯类型修正、零运行时行为变更** —— 裸 `dict` 补 `dict[str, Any]`、`json.loads` 加 `cast`、`# type: ignore` 失效注释删除、`run_preselect` 的 `_load_motion` 收窄为 `MotionSamples`；**两处非类型问题**：`run_chat_analysis` 用 `seen.add()` 返回值做去重判据（`func-returns-value`，语义侥幸正确但写法不成立）改为显式 `if t not in seen`、`run_package` 重复的 `if items is None` 死代码（`unreachable`，2026-12-08 引入）删除 —— **两处均非真 bug，行为不变**

## 2026-12-09

- **本地预筛淘汰定为 2.0 功能点**（README P-17，用户 2026-12-09 定）：0 豆 chat 全量逐段调用（11 段×67min）是「薅羊毛」，有被开拍风控/封口子的风险。方案 = 把 preselect 的本地信号（运动量/空镜/时长）前置到 chat_analysis 之前先淘汰一批；与「并发」二选一时选预筛（并发只摊薄时间、不减少调用量，多路调用反而加剧风控）
- **新建 2.0 需求 spec**（[specs/002-live-clip-pipeline-v2/spec.md](specs/002-live-clip-pipeline-v2/spec.md)）：主线 = **效果数据回流 → 分析角色 → 表达层模板化 → 预选择自动排序**；新增「人工介入率下降」业务成功线（**先定分母口径，暂不定死目标值**）；**形态策略（讲解/图文/混合）明确划入 3.0**（§8 预告）—— 需 2.0 积累效果数据才有判据
- **新建 RES-008 TikTok AI 内容政策取证**（[docs/research/008-tiktok-ai-content-policy.md](docs/research/008-tiktok-ai-content-policy.md)）：官方一手。🔴 **禁止项**：改变商品尺寸颜色材质形状 / **静态商品动态化** / 场景夸大 ⇒ **「商品图 → AI 生成视频」= 货不对板**，2.0 明确不做（合规红线，非取舍项）。⚠️ **口径纠正：开启「AI 生成内容」标签不会限流、不影响分发**；未披露才有删除/账号限制风险
- **001 spec 三处过期口径修正**：§2.1 交付定义 N 悬空 → **每场 3–5 条**（用户定「超过 5 条意义不大，高质量讲解 5 条就差不多」）+ 指出它是**质量杠杆**（从 10+ 款里挑比从 2 条里挑宽松得多）；§2.3.1 配额**性质从「预算硬约束」改为「供给上限」**（产能不再是约束，套餐/加购可解）+ 月需求 120 → **36–60 条** + 三次口径演变表；§2.3.1 人工介入口径补「**价值判断已上移到选品**」（用户：「筛选的款都是好卖的，这个是我的选品产出」）⇒ 人工只判内容质量
- **README 台账**：新增 Q35（款号能否进平台可见文案 —— 阻塞归因自动化）/ Q36（人工介入率分母）/ Q37（封面最终路线）/ Q38（多账号本地化层级）；Q30 与 ADR-013 索引行的配额口径同步为现行值（**标注 ADR-013 正文待 02 同步**）
- **spec 纳入文案环节 2.6 + 配额重算 + 三处口径清理**（[ADR-016](docs/adr/016-copy-generation.md) / Q30 / [ADR-015](docs/adr/015-uploader-semi-auto.md)）：§2.1 交付定义加「每条成片带可用文案」；§2.2 加环节 2.6、§2.3 加 V1a-3、§3.3 加环节 2.6 判据（依据落在该款区间 + 语言跟口播）+ 环节 4/5 文案拦截；§3.1 补「机械项 ≠ 质量」；§4.1 补「每条主张须有依据」与「合规只标注不静默改写、纹样寓意不算违规」；**配额按 23 豆/条重算**（8+15）⇒ 月度 82→**28 条**、每场 5→**2 条**、缺口 46%→**77%**；§3.2 补上传环节「警告 + 停剩余」特例；§3.9 删已证伪的「开拍封面/标题直接可用」改判为独立付费环节（15 豆/条）
- **RES-006 封面路线定案**：开拍出图 + 本地写文案（v3 已选用，用户「能过及格线」）；**提示词精细度是决定性变量**（模糊提示词完全不出文字）；⚠️ 实测 **15 豆/次**，非 CLI 报的 8（余额 1156→1063）
- 🔴 **口径纠正**：**宋锦马面裙**（非香云纱半身裙）；花型**织造，非印染非刺绣**（写「刺绣」= 工艺虚标）；文案红线 = **寓意可写**（须引主播原话、不得变功效承诺）+ 宗教王室词与功效词仍禁（`cooling`/`quick-dry`/`antibacterial`/`UV`）
- **封面接入 = 烧首帧**（用户拍板）：ffmpeg **替换**前 0.5s、保持 HEVC、时长音频不变；新增 [ADR-014](docs/adr/014-cover-burn-first-frame.md)，ADR-012 决策 4 加射程边界
- **上传器 = 半自动 + 不写浏览器代码**：本地工具 + AI 会话两层、五个人机交接点、**发布按钮由人点**（V1 人机混合，迭代再减人工）；**幂等身份取开拍原片 hash**、新增 `SUBMITTED_UNVERIFIED` 参与拦截 —— [ADR-015](docs/adr/015-uploader-semi-auto.md)，plan §3.3/§5.2/§6.7 同步
- **文案生成新增为环节 2.6**（预选择后、包装前）：LLM + 营销写手人设出 title/description/hashtags，**每条主张须带 basis（segment 起止秒）**、送 LLM 不含款号；**纹样寓意松绑**（须引原话）、**语言跟随口播 VO** —— [ADR-016](docs/adr/016-copy-generation.md)
- **台标「我的城市我的家」不处理**（用户「模板的问题，先放过」）—— 烧首帧已让封面干净，根因在环节 3 选模板
- **环节 4 落地**：`_packaged/` 写同名 `.json`（`MediaMeta` 迁至 `meta.py`），款号取台账 sku、时长实测成片、**文案留空**（无来源）；新增 `evidence/006/`（12 图 + 提示词）
- `package.py` 三处「开拍 AI 封面直接可用」错误注释已改为实测结论；**`spec.md` §3.3/§3.9 同一错误已于本日一并修正**（封面 = 独立付费环节 15 豆/条）
- **环节 4 判据降级**：「款号为空」从**硬失败**改为**警告**（「匹配未落地，审核时需人工补」）—— 与 §3.3 环节 2「匹配关闭时款号为空不算失败」/ ADR-007 一致；**来源回放 ID 仍硬失败**。⚠️ **spec §3.3 环节 4 表格 + §2.2 环节 4 表述两处待 01 同步**
- **D-4 修复**：审核结论同键**不再拒绝写入** —— 改为追加一条带 `corrects`（时间戳+hash+内容指纹）指向旧记录的**更正记录**，旧记录逐字节未改写；`get()` 返回**最新一条**；`save()` 只追加新记录不重写旧记录（spec §3.5）；`record_review.py` 退出码 0 = 追加更正成功
- **D-3 落地**：新增 `ledger/deleted.jsonl`（append-only JSONL）+ `scripts/record_deletion.py`（只追加不校验幂等，同条可删多次）；**「发过但已删」≠「发过」** —— R5 与 `already_uploaded()` 均已联动读取删除账
- **D-2 改造**：已上传过从**硬拒绝**（抛 `UploadBlocked`）改为**可判定结果 + 强提醒**（`upload_warning()`）；`plan_upload_batch` 拆出 `warned` 列表（不混入 `blocked`），保留 `allow_reupload` 显式开关 —— **默认行为仍是不上传**（spec §3.5，P-7）
- 新增 `scripts/write_meta.py`（给上轮已落盘成片补写元数据）+ `src/liveclip/meta.py` / `hashing.py`（消除重复实现）
- 测试 180 → **203**（+23）；ruff + mypy(30) + 文档门禁全绿；**全程 0 豆**（余额 1156 未变）
- **环节 2.6 文案生成落地**（[ADR-016](docs/adr/016-copy-generation.md)）：新增 `src/liveclip/copy.py` + `scripts/run_copy.py`，产出 `segments/<id>/copy.json`（title/description/hashtags + basis + risk_flags）；**送 LLM 的 payload 不含款号**，含价格/成本/供应商的**素材整段剔除**（spec §4.1 拦截点在代码里）；**合规命中只标注不改写**；实测 20261207 5 款全部中文文案（title/description/hashtags），basis 与 segment.summary 逐条对得上
- **文案语言判定链四级**（ADR-016 决策 3b）：`smartedit lang` → `analysis._source` → **转写文本本身**（`summary` 含中文 ⇒ zh，否则 en）→ config 显式值；**四级全落空即停该款报「VO 语言无法确定」，不猜**（无兜底语言）
- **环节 5 本地工具落地**（[ADR-014](docs/adr/014-cover-burn-first-frame.md) / [ADR-015](docs/adr/015-uploader-semi-auto.md)）：新增 `src/liveclip/burn.py`（封面烧首帧，替换前 0.5s、保持 HEVC、时长不变）+ `scripts/run_upload_prepare.py`（步骤 1–3 纯本地）；实测烧帧 36.223s → 36.223s、HEVC + aac 未重编码、0s 是封面卡 / 0.6s 已切回原片
- **`upload.py` 幂等改造**（ADR-015 决策 5/6）：`clip_sha256` → **`source_sha256`**（开拍原片 hash，款号降为普通字段）、键改 `(source_sha256, account)`、新增 `SUBMITTED_UNVERIFIED` **参与重复拦截**（文案「可能已发布，先去后台确认，不要直接重发」）；`DeletionRecord` 补 `source_sha256` + 删除账读取**两个 hash 都收**（烧帧后成片 hash ≠ 原片 hash，只认一个会让删除回填解除不了拦截）
- **台账补记 `raw_clip_path`**（包装时记下开拍原片路径）—— `_raw/` 文件名与台账 key 无关，原片 ↔ key 的映射必须落盘，否则幂等身份算错（重复发布不可逆）
- ⚠️ **`tests/test_upload.py` 13 条断言待授权修改**（字段改名 + 键语义 + 批次内查重判据）—— 建议见 `.workbuddy/memory/proposal-upload-test-assertions.md`，**未获授权前一行未动**；其余 190 条测试全绿
- **断点下载提前到 1.0**（用户 2026-12-09 20:04 拍板，原 P-16 从 V2 上移）：ffmpeg 一把梭实测中断作废 1.24GB，证伪「本地能扛」；定案「解析 m3u8 逐片下 ts + 断点续传 + 并发」—— [ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 2；**T26 关闭**（主清单 `l=` 76 分钟仍 200，非短期有效）
- **下载链路全通 + 入口三缺口落地**（commit 232fd93）：`fetch_hls` 逐片断点续传实测通过（986 片 → 1.74GB / 67.3min / 960x1920，SIGINT 重跑跳过已下片）；补 `--date` 单选 + `ingest_local.py` 软链入口 + `_save_parts_meta` 原子写 —— [ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 7
- **下载入口双形态**（[ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 7）：本地文件 `ingest_local.py`（显式路径+文件名+session，软链登记跳过下载）/ 直播回放 `list_replays.py --date` 按日期单选（多场列编号交用户选）
- **串流程链路补全三个分析环节**（[ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 8）：`run_batch.py` 首版漏了 `chat_analysis → merge → resegment`，preselect 撞「缺 dense.json」；定案补全 + session key 语义统一（session = raw 文件名 stem，下载路线 = 19 位 room_id）
- **回读选择器探明 + T22 关闭**（[RES-005](docs/research/005-tiktok-upload-probe.md) §4.7）：`/tiktokstudio/content` 实测——每条作品 `<a href="/@<账号>/video/<19位ID>">`、链接文本 = 标题+描述+hashtags 拼接、搜索框 `input[placeholder="搜索作品描述"]` 可辅助定位；**新发现账号已手动发布 7 条视频、`upload.json` 仍空**（D-3 镜像缺口，首发前须人工核对不重复）

## 2026-12-08（晚）

- **spec 对齐实现现状**：§2.2 环节表改为七环节（含 2.2 内容分析 / 2.3 dense 重切）+ 三套切片粒度表；§2.3 分段交付改为真实进度；§2.3.1 补 R6 与 `dur_penalty` 失效；§3.3 判据表按 2.2 / 2.3 / 3 重写，删已废的「标题覆盖矩形」判据
- **§2.7 定案（用户 2026-12-08）**：待审**不建目录**（成片留 `_packaged/`，账本标记）—— 审核结论由 **AI 录入 + 回显确认**，记错走 append 更正；质检三段演进（全检 → 抽检 → 免检），**升级条件不定死**；**V1 只跑大账号**，账本 `account` 字段预留；两处实现偏差 D-1 / D-2 移入 §2.7.1（归 03/04）
- **§2.5 灰区新增 AI 质检 role**（用户提出）—— 不进 V1 的三条理由：无基线 / 同源偏差无法自检 / 抽检数据是校准前提；§2.6 与 §3.6 补「介入变少不等于红线松动」
- **上传可逆 → 质检演进从三段改四段**（用户 2026-12-08 定：「上传也可逆……不合格我会删除的」）：新增**远期「AI 质检通过即自动放行」**，人退到「定义放行条件 + 后台事后删除」。§1 / §2.6 / §3.4 / §3.5 / §3.6 / §3.9 / §4.1 同步；**新增 D-3「平台侧删除必须回填账本」**（自动放行的前置条件，不回填则查重失效 + AI 质检失去校准数据）；§4.1 明确「可逆只覆盖视频本身，不覆盖限流/封号」
- **ADR-012 决策 4 修订：画面后处理从「链路必经」降级为「例外工具」**（用户定：「剪辑交给开拍，万不得已才后处理」）—— 根因是 02 把条件动作写成默认动作，03 照做导致画蛇添足。STD-006 §2.1 同步降级；STD-007 派任务模板新增「画面后处理禁令」（约束入口在派活方）
- **T19 关闭**：`chat` 逐段分析 9 段共 16 分钟 / 0 豆，单次 1.5–2.3 min ⇒ 一场约 18 分钟
- **环节 3 试水：提交 1 条 smartedit（款07 宋锦 50s）—— 扣 8 豆**（余额 1164 → 1156）
- 成片 1080×1920 / 36.2s / quick-cut 精简 28% / 中英字幕正常；**开拍原片直接可用**
- **⚠️ 改为默认不对画面做任何处理**（用户 2026-12-08 定：「不要对画面处理」）：
  `package_clip` 新增 `apply_overlay` 开关，默认 False —— 开拍的 AI 封面与 ASR 标题本就挺好，
  本地 drawtext 覆盖反而会压住模板装饰。新增 `--apply-overlay` 显式开关（默认关）
- `TitleOverlay.draw_box` 默认 False（无黑底条）；保留能力，需要时显式开
- 台账写入含 `sku`（101-25C23）⇒ R5 跨场去重可用；记账时机 = 成功后（失败不记账）
- 新增 `extract_frames()` + `--frames` —— 抽帧**只用于核对覆盖矩形**，不替用户决策
- `run_package.py` 新增 `--items` / `--style-index` / `--sku` —— 逐条试跑用（防并发/防多提交）
- 测试 178 → 180；ruff + mypy(28) + 文档门禁全绿
- **git flow 定案（用户 2026-12-08 22:00）**：main 只进不出（禁直接 commit/push），单人使用也守；细则落 `docs/standards/008-git-workflow.md`，授权边界上提用户级 MEMORY.md
- **STD-008 重写**：初稿（21:45，`008-git-merge-authorization.md`）把项目分支名混进通用规范且未入库 → 改为 `008-git-workflow.md`，只写操作细则，项目分支模型挪 workspace MEMORY.md；新增 §4 GitHub 分支保护配置路径（**待用户执行**）
- **CHANGELOG 去重**：本文件曾整份内容重复入库（`str.replace` 执行两次，同 config.toml 重复键的第三个同型 bug）

## 2026-12-08（下午）

- 环节 2.5 预选择落地（ADR-013 决策 6 六步算法）：`preselect.py` 纯本地零外部调用，R1–R5 每条剔除带原因编号
- 环节 3 包装落地（ADR-012）：`package.py` smartedit→下载→标题覆盖→**成功后**才记账；矩形可配置、模板随机、dry-run 默认不扣费
- 新增 `scripts/run_preselect.py` / `scripts/run_package.py` 两个 CLI 薄壳；`config.toml` 增 `[steps.preselect]` / `[steps.package]`
- **spec / plan / ADR 三处同步**：spec 增 §2.3.1（环节 2.5 预选择）+ §3.3 判据表加 2.5/3.5 两行；
  plan 增 §6.3.5 / §6.3.6、目录结构、§5.2 台账表、§2 数据流图补付费路径；
  ADR-013 增决策 2.5（补款号）与 2.6（降权）
- **spec / plan / ADR 三处同步**：spec 增 §2.3.1（环节 2.5 预选择）+ §3.3 判据表加 2.5/3.5 两行；
  plan 增 §6.3.5 / §6.3.6、目录结构、§5.2 台账表、§2 数据流图补付费路径；
  ADR-013 增决策 2.5（补款号）与 2.6（降权）
- 修掉两处真 bug：R2 连续静止按**墙钟**算（原实现收下 `min_run_seconds` 却没用，3s 静止会误判空镜）；`plan.json` 不带 `clip_path` 导致 CLI 找不到切片（改为按落盘约定反推并以磁盘存在为准）
- 测试 105 → 173；ruff + mypy(28) + 文档门禁全绿
- **按用户 2026-12-08 新决策落地两项**：① 匹配失败的入选段交互补款号（`--fill-sku`）；② 「上次选中的款」下次降权（台账记 `selected_count`，打分减 `weight_repeat × 系数`）
- **校准 R5 判据**：原实现按台账 key（时间戳）判，只能防「同一段重跑」，跨场同款一个都拦不住。按 ADR-013 决策 6 Step 2 原文改为**按 SKU 判**（同 SKU 跨场记录累加）—— 这也让人工补款号真正变得有用
- **按 ADR-013 校准两处实现**：「款在镜头时长」改为**款边界跨度**（ADR 决策 3 信号表原文）；台账 key 改为**一律**用「场次ID+款起始时间戳」（原实现款号已知时会改用款号，跨场去重会失效）
- 台账条目补 ``sku`` 空位 + 新增 ``--set-sku`` / ``--list-ledger``：ADR-013 说「SKU 由人工补」，但没给落点，等于没法补

## 2026-12-08

- 仓库结构清理：删 `live-clip-pipeline/`（零 commit 的死平行仓库，140MB）、合并重复的 `raw/` 到 `data/raw/`（812MB）、`poc/` → `archive/poc/` 并删可再生大件（459MB → 644K）
- `tests_draft/` 的 3 个测试归位 `tests/`（68 → 105 项全过）；解除对应 gitignore
- 路径规范化：所有 CLI `--root` 默认 `data`，`raw/` 相关 docstring / 注释 / ADR 引用统一为 `data/raw/` 与 `archive/poc/`
- README 目录结构重写：区分「代码与文档（入 git）」与「数据（不入 git）」，列出 `data/` 子目录的产生者
- 切片质量抽检：边界全对（9 个缺口无错位），但**段内含多款** —— 空档检测切不出「主播不离开、连续换衣」的边界，登记 **P-11**
- 查清「款号已确认但切片仍在 `_pending/`」：plan 附录B（匹配在切片后）与 §6.3（已确认款进 `<sku>/`）内部冲突，登记 **P-10** 待拍板
- 提交 `35e03ed`：环节 2 全量落地（95 文件 / +7417 行），ruff + mypy(47) + 105 测试 + 文档门禁全绿

## 2026-12-07

- 环节 2 落地：新增 `gap.py`（信号→组合→切分三层）+ `cut.py`（精确切片）+ `steps/` 注册表与 `segment`/`cut`/`download` 三步
- 新增横切四件 `config.py`/`workspace.py`/`errors.py`/`outcome.py`（STD-002 / STD-004）+ `config.toml`（阈值全外置）
- ADR-011 决策 2 假设已实测验证（T19）：`raw/20261207.mp4` 1fps 全场扫描 + 58 帧目视标注，**段层面零漏检**；阈值 2.0 实测依据写入 `config.toml` 注释
- `segment.py` 改向：款边界改由空档检测得出（ADR-011 决策 1），款号字段允许为空；人工款清单录入入口降为兼容层保留（既有测试断言依赖）
- 真实回放端到端跑通：切出 10 段 + 9 段缺口，款覆盖 97.1%，各段时长与计划误差 ≤0.1s
- 文档体系重构：三层目录（standards / research / adr）+ `docs/README.md` 索引；spec 411→257 行、plan 704→309 行、ADR 层 1246→778 行
- ADR 层重整：001→STD-001 退休；006→ADR-006/008+STD-002；007→ADR-007/009；004 调研段→RES-002；ADR-005 降为兜底
- 新增 ADR-007（LLM n×m 匹配，实测 4/4）与 ADR-009（帧预筛为必需前置）
- ADR-004 增补大文件下载：分片 + 独立重试，403 时拿新 URL 续旧文件
- 新增 ADR-011：款边界识别走可配置空档检测（场景检测实测失效）；plan §6.2 与 spec §3.3 判据同步
- spec 层决策：目标改「尽量不重复出片」+ `min_gap_days` 强提醒；账本统一 JSONL；低分混合剪辑不做、Step 1 不装 embedding、上传幂等改「强提醒 + 用户选择」；测试三项搁置
- 新增 STD-003 领域概念定义（款=款式编号 / 色 / 码 / SKU=商品编码 / 账本 / 待审）；关闭 G-1 / G-2；据此把 spec / plan / ADR 共 98 处 "SKU" 正名为"款"，保留字段字面与文件名
- 新增 skill `spec-adr-authoring`：门禁砍到 4 项客观检查（断链 / 空文件 / 孤儿 / ADR 状态）+ SKILL §9 十项 review checklist；**ADR 粒度规则由「超过 3 条就拆」改为决策族判据**（数子节是代理指标，实测 9 份里 7 份超规）
- 首次全量自查（10 项）并修复：判据冲突（plan 验收第 4 条 vs `match.mode=off`）、未决项三套编号统一到 README 台账、RES-001 压缩 495→166、spec 迁出 60 行 how（→RES-003 / STD-001 / plan §5.2）、ADR-010→STD-004 闭合补丁链

## 2026-12-06

- 立项：Step 1 下载 + 切片 / Step 2 成片 + 待审 + 上传
- 新增 ADR-002 打分闸门、ADR-003 多租户预留、ADR-004 下载路线（12 项手工验证为实施前置）
- 新增 ADR-005 视觉 embedding 选型（12-07 被 ADR-007 取代）、ADR-006 步骤抽象
- 新增 RES-001 视觉 embedding 调研（21 个来源）
- 关闭 T12 / T13：飞书 `照片` 字段均为商品图；裁剪收益有限，降为非阻塞
