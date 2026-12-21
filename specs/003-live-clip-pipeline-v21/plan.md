# 003 — 直播切片流水线 2.1 实施计划

**状态**：收尾中 —— 底座 / 包 A / 包 D / B-1·B-2·B-3·B-4·B-5 / 包 E（original + dense）已实现并验收；包 B（品类异常）+ 包 C（表达资产）属 P1 沉淀型、延 2.1.x；S-1 人审候选降级待 2.2 benchmark 补验（2026-12-21）
**日期**：2026-12-17
**本文件讲 how**。what/why 见 [spec.md](spec.md)；决策论证见 [docs/adr](../../docs/README.md)；未决项台账见 [docs/README.md](../../docs/README.md)。

---

## 1. 目标与范围

**做什么**：把 2.0 里「靠人写死、靠人补」的静态规则资产，变成能自收集问题、提候选、经确认后积累、可回退的资产；同时补 2 个成片缺陷，新增 original / dense 两档风格。

**交付包**（spec §4 + §8 优先级，用户 2026-12-17 拍板）：

| 批次 | 包 | 一句话 | 设计定案 |
|---|---|---|---|
| P0 | 统一底座 | 台账 + apply CLI + collector | [ADR-046](../../docs/adr/046-asset-ledger-audit-trail.md) / [ADR-047](../../docs/adr/047-candidate-confirm-interaction.md) |
| P0 | 包 A 术语闭环 | term / asr_mapping / selling_class 自动迭代 | [ADR-049](../../docs/adr/049-asset-inventory-and-tiering.md) |
| P0 | 包 D 账号配置 | `[accounts.<name>]` 收敛，账号 = 平台+地区、品类固定 | [ADR-048](../../docs/adr/048-account-config-consolidation.md) |
| P0 | 包 E 风格 | original 基线 + dense 新风格 | spec §4.5（dense 技术方案待取证） |
| P0 | B-1 / B-2 | 分辨率硬淘汰 + 成片 <15s dropped | spec §4.6（方案已定死，prompt 已交 03） |
| P1 | 包 B 品类异常 | 仅收集 + 归因二分 | [ADR-049](../../docs/adr/049-asset-inventory-and-tiering.md) |
| P1 | 包 C 表达资产 | 资产化 + 候选清单 | [ADR-049](../../docs/adr/049-asset-inventory-and-tiering.md) |

**不做什么**（Non-Goals，spec §5）：多平台 / 多语言 / 多账号矩阵 / 多款合集 / 效果驱动自动调权 / 风格扩展 / 文案封面随风格变异 —— 全部 3.0。

**验收标准**：spec §6 S-1~S-7。

- **S-5（盘点闭环）已达成**：12 项资产全枚举 + 四档标定，落 [docs/assets-inventory.md](../../docs/assets-inventory.md)。
- **S-1（词库不退化）需先量基线**：spec 已标 ⚠️「基线当前未量」，实现前先跑一场取未命中词数 / 错字数基线落盘，否则不可验收。
- **S-6（dense）依赖取证**：句切分 / 核心句判定技术方案未定，见附录 A。

**执行载体原则（[STD-010](../../docs/standards/010-carrier-independence.md)，强制）**：所有能力（含人工确认/审批/标注）必须能脱离 AI 对话界面、用 CLI 独立运行；AI 只是驱动 CLI 的可选便利。新增「需要人参与」的能力先问「没有 AI 界面，人怎么完成这一步？」，答不出 = 设计违规。

## 2. 业务架构（资产迭代闭环）

2.1 的核心不是「加功能」，是给静态资产套一个**可复用的迭代闭环**。三类资产（术语 / 品类 / 表达）共用同一套五步机制；账号配置与排序权重/放行条件**不走闭环**（保持人工，见 §6 包 D / ADR-049）。

```
收集（各步骤落盘收集产物，零 LLM）
  → 候选（collector 聚合散落产物 + 提建议动作 + 依据）
  → 确认（apply CLI：confirm / reject / edit，唯一写入口）
  → 生效（apply 原子改资产本体 + 台账 append 记录）
  → 回退（git revert + 台账 append「回退」记录）
```

五步机制各落一条 ADR 决策：

| 步 | 定案 | 依据 |
|---|---|---|
| 审计底座（台账） | `data/assets/ledger.jsonl` append-only，**台账 ≠ 资产本体**（只记语义不记 diff，回退靠 git） | ADR-046 |
| 确认交互 | `apply` CLI 为唯一写入口，**不绑定驱动方式**（人终端直接敲；AI 代敲只是可选） | ADR-047 |
| 候选生成 | collector 零 LLM 聚合 + 各资产类型的建议动作/依据生成规则 | ADR-047 决策 7 + 待实现 |
| 生效 | 读本体自然生效，**无「待生效」开关** | ADR-047 决策 6 |
| 回退 | git revert + 台账回退记录 | ADR-046 决策 3 |

**三类资产套用**（四档归位见 ADR-049）：

| 资产 | 闭环形态 |
|---|---|
| 术语（term / asr_mapping / selling_class） | **自动迭代**：收集 → 候选（含建议动作+依据）→ 人确认 → 生效 |
| 品类（category_field） | **仅收集**：只报异常 + 归因二分（框架缺 / 执行错），不自动提方案、不自动改框架 |
| 表达（expression 钩子/标题/开场） | **自动迭代**；但**排序权重保持人工**（效果驱动调权 Out） |

## 3. 技术架构（模块边界）

沿用 002 分层（CLI 薄壳 → 步骤层 → 原语层 → 横切），2.1 新增能力落在**原语层 + 步骤层 + CLI 薄壳**，不新增分层。

### 3.1 新增/改造模块

| 模块 | 落点 | 一句话职责 | 依据 |
|---|---|---|---|
| 资产台账 | `src/liveclip/assets/ledger.py` | JSONL append-only 读写（全局跨场） | ADR-046 |
| 候选收集 collector | `src/liveclip/assets/collector.py` | 聚合散落收集产物 + 指纹去重 + 补 candidate_id（零 LLM） | ADR-047 决策 7 |
| apply CLI | `scripts/apply.py` | 唯一写入口，`list` / `confirm` / `reject` / `edit` | ADR-047 |
| 分辨率预筛 | `src/liveclip/resolution.py`（原语）+ `prescreen.py` 内核 P4 | 逐关键帧采样、时长加权取众数 = 主流分辨率，段高度低于主流即硬淘汰 | B-1 |
| 成片时长校验 | `src/liveclip/package.py` | 出片后 `probe` 实测时长 <15s → dropped（不记账不产出、跳过继续） | B-2 |
| 账号配置 | `src/liveclip/core/config.py`（`AccountConfig` dataclass） | `[accounts.<name>]` 收敛 + `--account` 激活 + 缺段报错 | ADR-048 |
| 品类异常收集 | `src/liveclip/cover.py` 旁挂收集 | 字段缺失/低置信/不适配档位的异常清单（仅收集） | 包 B |
| 表达资产化 | 待实现 | 钩子/标题/开场词抽成可查看可改的清单（迭代前置动作） | 包 C / ADR-049 决策 5 注② |

### 3.2 绞杀者约束（继承 002，不因 2.1 放宽）

新能力并行替换、可独立开关（`config.toml` 各 `[steps.*].enabled`）；preselect 线保留 1.0 兜底不删（ADR-044 决策 6）。

## 4. 技术栈选型

| 用途 | 选型 | 说明 |
|---|---|---|
| 台账 | JSONL append-only（文件） | 复用款账本先例（ADR-008），**不引入 sqlite**（单人单机，文件够用，少迁移负担） |
| 候选收集 | 纯本地零 LLM | collector 只聚合 + 去重 |
| 候选依据生成 | 复用 MiniMax-M3.1-Flash + low（仅当某类资产候选需 LLM 判「是否错词」时） | 待实现时按资产类型定，优先纯规则 |
| 分辨率采样 | ffmpeg 逐关键帧探测 | 复用现有 `core/probe.py` 能力扩展 |
| 新增第三方依赖 | **无** | 依赖准入 STD-001：不加新依赖 |

## 5. 领域模型与存储

### 5.1 目录结构（在 002 基础上新增）

```
data/assets/ledger.jsonl                     # 资产台账（全局跨场，append-only）
data/assets/candidates/<session>/candidates.json  # 每场候选清单（确认后归档）
docs/assets-inventory.md                     # 资产盘点清单（长期维护，S-5 验收物）
```

资产本体**保持现状不变**：词库 = STD-005 md、品类框架 = cover.py 常量、表达 = config.toml + prompt、账号配置 = config.toml。台账只记变更、不复制本体（ADR-046 决策 1）。

### 5.2 台账 schema（ADR-046/047）

- **候选清单**（`candidates.json`）：`candidate_id`（`<asset_type>:<fingerprint>`，附短序号人类可引用）、`asset_type`、`fingerprint`、`word`、`action`、`evidence`、`source`、`status`。
- **台账**（`ledger.jsonl`）：每条 = 一次变更（生效/拒绝/回退），含 asset_type + 指纹 + 语义（改了什么/为什么/依据）+ 谁确认 + 何时。
- **asset_type 枚举**（ADR-047 决策 3）：`term / asr_mapping / selling_class / category_field / expression`，只覆盖「可迭代」资产；「保持人工」的（排序权重/放行条件/账号配置）不进 asset_type 但进盘点清单。

### 5.3 账号配置 schema（ADR-048）

`[accounts.<name>]` 每账号一段，字段：`platform`（身份标识，2.1 只 tiktok）、`hashtag_base`、`location`、`location_expect`、`schedule_slots`、`max_per_day`、`style`、`glossary`（指针）；`language` 字段级预留 3.0。默认值只在 `AccountConfig` dataclass 定义处（STD-002）。

## 6. 关键步骤结论

### 6.1 统一底座

- **台账**：审计层、不复制资产本体（避免 ADR-037 双轨漂移）；回退靠 git、台账只记语义；生效走 apply 原子「改本体 + 记台账」，禁止绕过直接改文件。详见 [ADR-046](../../docs/adr/046-asset-ledger-audit-trail.md)。
- **apply CLI**：唯一写入口，三态 `confirm` / `reject` / `edit`；`candidate_id` 人类可引用（短序号 + 按内容）；`apply list` 渲染人类可读清单；不重复推荐靠台账指纹去重、reject 可显式恢复；生效 = 读本体自然生效、无「待生效」开关。**不绑定驱动方式**（STD-010）。详见 [ADR-047](../../docs/adr/047-candidate-confirm-interaction.md)。
- **collector**：每场收尾零 LLM 聚合散落候选（首期源 = `scoring/unmatched_words.json`），后续包 B/C 往同一清单追加。

### 6.2 包 A（术语闭环，自动迭代）

- **三类子循环**：`term`（术语+禁词+换款词）、`asr_mapping`（错词→正词，有对错）、`selling_class`（卖点分类，有模糊性 ⇒ 依据要求更高、低置信标「待查」）——**卖点分类显式单列，不并进 term**。
- 候选生成规则（`action`/`evidence` 怎么判、要不要 LLM）待实现时按资产类型定，优先纯规则。
- 生效后同一份词库一致消费（ASR 纠错 / 文案 / 封面 / 字幕）。新增术语必须有依据（STD-005 规则）。

### 6.3 包 B（品类异常，仅收集）

- 每场产出「品类/属性异常清单」+ **归因二分**（框架缺字段/缺档位 vs 执行判错）。
- 系统**不自行改框架**（spec §4.2 边界），框架调整走人 + 留档可回退。

### 6.4 包 C（表达资产，资产化 + 候选）

- 前置动作：钩子/标题/开场词从 prompt 抽成「可查看可改的清单」（资产化），才能迭代（ADR-049 决策 5 注②）。
- 每场产出表达候选清单（被选/未选中原因可见），人确认后沉淀。
- **排序权重保持人工**（效果驱动自动调权 Out，spec §4.3）。

### 6.5 包 D（账号配置，保持人工）

- **账号 = 平台 × 地区，品类固定**（香云纱女装）；`platform` 是身份标识 + 分发点 + 未实现报错，**不写抽象层**（下载/上传三平台是三套独立代码，配置隔离挡不住机制差异）。
- 7 迁入 `[accounts.<name>]`（hashtag_base/location/location_expect/schedule_slots/max_per_day/style/glossary）、4 不迁（mode=运行模式/language=语言维度/account 名=key/纯技术参数）。
- 激活 = CLI `--account`（现成入口零新增，唯一真源）+ `default_account` 兜底；**缺段硬报错不静默串号**；字段缺 = 安全默认值 + 换账号检查清单列必配项。
- 2.1 breaking 迁走旧字段；glossary 是资产指针不复制本体；不推翻 ADR-037。详见 [ADR-048](../../docs/adr/048-account-config-consolidation.md)。

### 6.6 包 E（风格，original 基线 + dense）

**已定案（spec §4.5，无技术未决）**：

- 风格 = 每场单选参数（`original` 默认 / `dense` 显式指定才出），二选一、不同时出两版。
- dense 可数特征：一句一卖点、句间直接跳接、目标 15–45s、组内挑 3–6 个独立卖点句（每卖点 1 句）、不短于 15s、无半句断头/吃字/错字。
- 凑不满 15s ⇒ 标「不适用」不产出（与 B-2「成片 <15s dropped」一致）。
- 风格标识落盘（`original`/`dense`）；不适用如实标，不硬套。
- 边界：只剪主播原话、不改写台词、不删限定语致夸大/绝对化；文案/封面不随风格变。

**dense 取证结论（2026-12-18，Q-2.1-5/6 已关）**：

- 核心句判定 = **纯规则复用 scoring 卖点命中**，精确率 100% / 召回 87.5%，**不需要新增 LLM**。
- **「句 = 气口」**（用户 2026-12-18 定）：ASR 句本就是按停顿（气口）切的自然单位，**沿用、不重定义**；dense 只做筛选——含卖点气口（高信息）挑、闲聊气口（低信息）丢。取证 2 的「一句多卖点」在此定义下是**特性非问题**（一个气口连着讲多卖点 → 整段用、覆盖多卖点）；「一句一卖点」读作「每卖点最多挑一次、不重复展开」。
- smartedit 缩水 = **语义删减**（删「正常音量的句尾/句首分句」），**非去沉默、非能量删减**。三条证据：① 素材几乎无静音（A 素材 −45dB 仅 0.19s、−50dB 0s，无可删）；② 成片零静音是「删完后」的结果、非原因；③ 被删段「走明线的好处呢，就是说便宜」音量 −16.4dB ≈ 保留段 −15.9/−16.7dB，是正常音量语音。缩水率实测宽分布 18.7%–92%（92% 见 spec B-2 记录）。
- 证据：`data/spike/dense/FINDINGS.md` + `data/spike/dense/retest/FINDINGS.md`。

**dense 设计决策（2026-12-18，用户拍板按建议值、后续可调）**：

- **dense 挑句逻辑（句 = 气口，2026-12-19 修订为密度过滤）**：组内筛「含卖点 + 非半截句（有句末标点）+ **卖点密度达标**」的气口 → **凑 ≥1 个 + 拼到 ≥18s 为主判据** → 按原序 concat。气口数降为次要（取证 2 证「一句多卖点」是常态，硬凑 3 个独立气口是旧时代遗留）。
  - **取消「单气口 ≤15s」上限**——它本意是「防拼接超 45s」，却误杀了超长高信息气口（取证 2 的「一句多卖点」气口常 >15s）；正确判据是控制「拼接总时长 ≤ 目标」，不是「单气口 ≤15s」。
  - **改为「气口级卖点密度过滤」**（用户 2026-12-19 定）：密度 = `该气口命中的 distinct 卖点数 / 气口时长`；密度 < **0.10**（平均 10s 不足 1 卖点）→ 过滤。实测低密度组（0.034–0.093）正是出碎片的组（group36 0.69s / group17 2.35s / group18 7.7s），密度过滤让它们整组不出片而非出碎片；高密度组（0.146–0.383）保留。
  - **组边界吸附**（2026-12-19 补）：跨组边界的气口不再硬 clamp 成碎片，改为 `组内交集时长 / 气口时长 ≥ 0.5` 则**整段用**（保留完整气口），否则丢弃。解决「线的处理」4.11s 跨组末端被 clamp 成 0.69s 的碎片（14 处）。
  - **极小值 0.10 按建议值先试**，后续依完整场次数据调。
- **缩水余量**：挑句后拼到 ≥18s 再喂 smartedit（预留 ~20% 语义删减），避免「目标 15–45s」下限被常态缩水打穿。
- **放弃 style 判据**：完整场次真跑后，若 **dropped 率 >30% 或卖点句保留率 <2/3** ⇒ 放弃/换 style。⚠️ 这是**批量生产后**的监控判据，开发阶段用 3–5 组抽样验形态、不跑全场统计。
- **dense 验收新增「卖点句完整性校验」**：成片后核对挑的 ≥1 个卖点句是否仍被保留（不能只看时长 ≥15s —— 语义删减会删语音，时长够但卖点句被砍也是废片）。
- **⚠️ 卖点句保留率测量口径（2026-12-19 修订）**：不能用 `match_level` 字面匹配——它把 ASR 同音错字（压皱→压轴、拼缝→屏缝、重缎→单中缎）误判成「卖点句被删」，导致三个成功组字面保留率 2/4、3/6、0/3 全部 <2/3、**误触发「放弃 style」**（人工核对内容实为 4/4、6/6、3/3 全在）。**改为 char n-gram 重叠（推荐，最便宜、不依赖 LLM）或同音宽松匹配**；「放弃 style 判据」里的「卖点句保留率」按此口径计。
- **省豆补丁（2026-12-19 补）**：dense 挑句后总时长 <15s 直接跳过（对齐 B-2 `min_final_duration_seconds=15`），防「挑句产出必 dropped 的组」白花 smartedit 豆。
- **确认流程风格无关（用户 2026-12-19 定）**：`match` 关口（剪辑前的款号人工确认，ADR-044 决策 4）**风格无关**，original/dense 共用同一关口；**dense 不引入任何新的确认流程**，风格只在 `trim15concat` 内部分支。

**⚠️ dense 定义修订（2026-12-19，推翻「气口整段用」→「卖点锚定子句精剪」）**：

- **推翻依据**：用户看 g8 成片（41s 单气口含 6 卖点，`@854.500.mp4`）后反馈——「卖点全在、切点顺、无问题，但距离理想 dense 有差距」。理想 dense = **一句一个卖点、跳跃、有悬念**；现状 = 气口整段温和放，卖点全在但**不跳跃、没节奏**（g8 就是极端 case）。
- **两档定案（用户 2026-12-19 定）**：**original = 原汁原味，dense = 跳跃紧凑，就两档，无中间态**。dense 的核心改动 = 把「气口整段用」改成「**卖点锚定子句精剪 + 硬切快接**」。
  - 卖点锚定：每个卖点词定位到**承载它的那一句/子句**，砍掉铺垫；
  - 硬切快接：卖点片段之间不留过渡、直接跳接。
- **技术发现：字级时间戳已在手，只是被丢弃了**。`asr.py` 的 `_align_char_timestamps()` 已能把 FunASR 逐字时间戳对齐到文本字符（实测 8/8 chunk 全等），但 `Sentence.to_dict()` 只落句级 `start/end`、**字级时间戳被丢弃** ⇒ 取证**无需重跑 ASR 模型**，只需在精剪处拿到字级时间戳即可做到「卖点词 → 字 → 字级时间戳 → 最短子句区间」。
- **实现路径（全本地、零新增 LLM）**：卖点词复用 A-2b 已产出的 `selling_points`（不再走 LLM）→ 句内**两级匹配**定位到字（严格子串 → 宽松按助词切分，复用 RES-023「四锦角踝的面料 vs 四锦角踝的一个面料」经验）→ 卖点词前后延伸到最近标点/停顿 = 最短子句 → 子句间 ffmpeg concat 硬切。锚定/精剪/硬切三步都是确定性计算，无一步需语义理解。
- **约束（需如实）**：① 跳跃感上限受素材卖点分布限制（g8 就是反例——6 卖点全挤在一个气口，卖点扎堆跳不起来；能跳的是卖点分散在多气口且每气口只讲一点的素材）；② 剪辑只能造「节奏悬念」（快切、句尾留钩），造不了「内容悬念」（取决于主播话术本身有无钩子），最多做到「最炸卖点提前 + 结尾留钩」的伪悬念。
- **取证结论（2026-12-19 已闭环，用户认可「看起来没啥问题」）**：
  - 精剪取证（`prompt-03-dense-sellpoint-precut-spike`）：6 卖点全锚到（strict 4 / loose 2 / miss 0），66.98s 素材 → **18.53s 精剪**（3 子句硬切拼接），字级时间戳锚定可行；探针 `archive/spikes/spike_dense_precut.py` + 产物 `data/spike/dense/precut/`。
  - 出片验证（`prompt-03-dense-precut-submit`）：18.53s 精剪喂 smartedit → **15.418s 成片**（缩水 16.8%，贴线未 dropped），模板与旧版一致。
  - 两条教训：① **精剪输出不能太短**（18.5s 输入缩水后贴 15s 下限 0.4s）⇒ 正式实现要抬输出下限留缩水余量；② ASR 同音（重缎→中缎/中断、丰实→松实、女→你）是字面匹配固有盲区，内容核对需人眼、AI 兜不了。

**正式实现设计决策（2026-12-19，02 定，交 03 施工）**：

1. **字级时间戳落盘**：`asr.py::Sentence` 增加字级时间戳字段并落盘 `transcript.json`（向后兼容——下游只读旧字段不受影响；读旧 transcript 无字级时间戳时退化为句级锚定）。精剪步骤读 transcript 拿字级时间戳，**不重跑 ASR**。
2. **dense 挑句逻辑重写**：`trim15concat.py::_dense_pick_sentences` 从「气口整段用 + 密度过滤 + 吸附」改成「**卖点锚定子句精剪**」——卖点词两级匹配定位到字 → 核心区间前后延伸到最近标点/停顿 → 子句 → 多卖点同子句合并 → 原序硬切 concat。**取代关系**（都是「气口整段」时代遗留）：密度过滤被「输出时长下限」取代；组边界吸附被「子句边界 + 组区间 clamp」取代。
3. **两级匹配 + 同音容错**：一级严格子串（卖点词在校正后文本直接匹配）；二级宽松（按助词/虚词切分卖点词逐片段匹配 + 同音容错，拼音或同音字表，实现 03 定）。
4. **精剪输出下限（缩水余量）**：`_DENSE_TARGET_SECONDS` 18 → **20s**（实测缩水 16.8%~35.4%，20s 留 ~25% 余量）；**建议值**、后续依完整场次数据调。⚠️ 见下方「口径修正」——20s 是**目标标注**、非硬门槛。
5. **卖点排序**：按原序（不做悬念排序）；「最炸卖点提前 + 结尾留钩」留 3.0 可选增强。
6. **卖点数量**：组内卖点全集（非 Top3），与现状一致。

**实现验收（2026-12-19，03 完成，commit `e41a83d`）**：

- **验收全绿**：① g8 复现 6/6 卖点锚到、3 子句总 19.32s（vs 取证 18.48s，差异 = 整场 ASR vs clip 局部 ASR 的变体，内容等价）；② original 回归 3 组成片 md5 逐字节一致零退化；③ 旧 transcript 无字级时间戳 → 退化为句级锚定不 crash；④ ruff/mypy 绿、既有单测 83 passed。取证 `data/spike/dense/precut-impl/FINDINGS.md`。
- **⚠️ 口径修正（03 指出 prompt 笔误，02 认）**：prompt 任务 2 第 7 条「≥20s 才出片」与任务 4「15s 不动」冲突。**定案（自洽读法）**：硬门槛 = `_DENSE_MIN_OUT_SECONDS=15.0`（对齐 B-2 成片下限）；`_DENSE_TARGET_SECONDS=20.0` **仅作 `short_of_target` 标注阈值**（<20s 仍产出并标注，非硬门槛）。g8 19.32s 因此正确产出。
- **实现口径（03 报，02 认可）**：① 同音容错用**同音字表**（重↔中、丰↔松、女↔你、缎↔断锻段）而非 pypinyin——零新依赖；② 子句停顿 `>300ms` 在**解码音频轴毫秒整数域**比较（不在容器轴比较，防时间轴因子 1.005 把恰好 300ms 放大成 301.5ms 误判边界）。
- **子句总时长无上限（02 定，先不设）**：卖点锚定子句拼接天然短（g8 41s 气口 → 19.3s 精剪），45s 是**目标非硬约束**（与「时长 30-60s 是目标非硬约束」同口径）。**待完整场次数据**：若 dense 组超 45s 比例高再设上限/裁剪。
- **注释已补（02 直改，2026-12-19）**：`src/liveclip/core/config.py:790`、`scripts/run_step.py:132`、`scripts/run_batch.py:198` **三处**注释「dense=含卖点气口整段」旧定义已改为「dense=卖点锚定子句精剪 + 硬切快接」（original 注释「Top3×15s 滑窗」是 2.0 现状描述、无误不动；第三处 run_batch.py 是 02 自查补漏，原「注释待补」只记了两处）。
- **单测交 04**：`char_timestamps` 落盘 / 两级匹配 / 子句延伸 / 合并 / 吸附 / 旧 transcript 退化，统一补（用户定最后）。

**dense 架构定位（2026-12-19，用户定调，纠正上一轮端到端砍链路的错误）**：

- **步骤不变、只变参数（架构定调）**：dense 与 original **共用同一条 recut 步骤链**（`recut_candidates → subcopy → scoring → match → trim15concat → package → cover`），步骤一个不变；变的只是**参数**——`trim15concat` 的 `style` 分支、`scoring` 的打分逻辑（如时长维度）、词库、各类阈值。这与 ADR-044 决策 1「主链路共用」、§6.6「确认流程风格无关」一脉相承。
- **上一轮错误（02 认）**：`prompt-03-dense-full-e2e.md` 把 `scoring` + `match` 从 dense 端到端里砍掉，理由是「match 是款号确认、风格无关、2.0 已验证」。错在把 match 的两个职责混为一谈——它既做**选片（按打分取 Top N，`MatchConfig.top_n=7`）**，又做款号匹配；只盯着「款号确认」就整步砍掉，把「选片」也一起丢了。结果「7 组全送剪辑」是「挑句层 15s 卡完正好剩 7 组」的巧合，**不是** match 选片选出的 Top 7。用户点破：**无论阈值多少、候选多少组，送剪辑的都该先评分筛 Top 5–7**。
- **正确做法**：dense 端到端走**完整 recut 线**（`run_batch.py --line recut --style dense`）——scoring 打分 40 组 → match 取 Top 7 → trim15 `--style dense` 只剪这 7 组 → package。不管 dense 挑句产出多少组，match 都只取 Top 7 送剪辑。上一轮 56 豆验证的是「dense 挑句→成片」段，选片段确实漏了。
- **连带问题已坐实（2026-12-19 full-pipeline 端到端数据）**：scoring「时长适配」维度按 original 设计（`30–60s=10，<20s=4`），dense 精剪后成片天然 8–27s。完整链路端到端跑出 **0 成片**——scoring 选 Top7 全是长组（25–54s，因时长维度奖励长组），这 7 组做 dense 精剪后 6/7 组 <15s 被挑句层地板卡掉，唯一过地板的 g04（15.3s）缩水后 14.3s 又撞成片层 drop。**数据坐实**：`组时长 vs 精剪时长 pearson=0.265`（弱相关，「长组≠卖点句密」），精剪时长分布最高 27.7s、≥20s 仅 4 组、**≥30s 为 0 组** ⇒ original「30–60s 理想区间」对 dense 彻底失效。

**dense 选片打分 A/B 方案（2026-12-19，用户拍板先试 A）**：

- **问题定性**：这是「打分维度」问题，不是「阈值」问题。阈值只是地板，真正该做的是 scoring 对 dense 用**对的时长口径**打分 → match 取 Top N。
- **A 方案（用户拍板先试）**：scoring「时长适配」维度对 dense 从「组时长」换成「**dense 精剪预估时长**」（= 卖点锚定子句总时长 `subclause_total_s`）。纯本地可算——卖点词在 `analysis_llm.json`、ASR 句在 transcript、复用 trim15 同一套锚定规则，scoring 阶段就能算准，不用真剪、不用 LLM。**时长维度分段需为 dense 重定**（原 30–60s 失效）：精剪 <15s=0（挑句层会跳）、15–18s 低分（缩水后贴线）、18–30s 满分、>30s 轻微递减。
- **B 方案（兜底，A 不行再换）**：dense 直接删掉「时长适配」这维，10% 权重重新分摊到其余 7 维。更简单，但少了「时长够不够」硬约束，可能选出「卖点多但全是 1s 碎句」的组。
- **先纯对比取证、不走剪辑（用户 2026-12-19 定）**：零豆零剪辑零 LLM，一个 spike 脚本读 `quality_score.json`（40 组现成 `dim_scores`+`final_score`）+ `stage1_stats.json`（40 组 `subclause_total_s`），只把 `duration_fit` 换源重算、其余 7 维复用，重排 Top7，对比两套选片（重叠几组 / A 版是否选中上一轮精剪够长的组）。判据：A 版 Top7 的 `subclause_total_s` 是否普遍 ≥15s（能过挑句层地板）。**有效再落 scoring 正式改造**。
- **词库更新是独立并行线（不混做）**：词库提升「锚定精度/字面保留」（ASR 纠错 loose→strict / A-2b 卖点提取 / S-1 闭环 122 未命中候选），**不解决**「选片反相关 → 0 成片」。纯对比取证阶段不需词库；词库更新等 S-1 候选（`data/spike/dense/full-e2e/s1_baseline.json`）人审完再走。

**纯对比取证结论 + A 定案（2026-12-19，用户拍板「按 A 推进」）**：

- **A 有效**：A 版 Top7 里 `subclause_total_s ≥15s` 组数 **1/7 → 5/7**，对分段鲁棒（换 3 套分段 Top7 重叠 6–7/7）。取证 `data/spike/dense/scoring-ab/FINDINGS.md`（03 完成，commit `770e237`）。
- **B 已证伪（02 旗舰预判 + 数据证实）**：删 `duration_fit` 维（10% 权重 7 维重归一化）后，Top7 里 ≥15s 组数 = **1/7，与现状相同**，还混进 g06（组时长 13.9s 超短组）。原因两条：①「精剪够 15s」是硬约束，删时长维度 = 无维度兜它；② `selling_density` / `unit_switch` 本就是「除以组时长」，删时长维度后天然奖励更短组。**定案：不落 B，A 推进。**
- **A 残留 2 组（g26/g31 <15s）非问题**：scoring 职责 = 相对排序（选 5/7 够长已够好），「精剪够 15s」的硬兜底在**挑句层地板**（零豆本地计算），g26/g31 在挑句层被零豆拦掉、不白花豆。

**A 落正式改造方案（2026-12-19，02 定，交 03）**：

1. **抽公共模块**：把 trim15 的「卖点锚定子句精剪 → 子句总时长」纯计算逻辑（`_load_dense_sentences` 字级时间戳 / `_match_word` 两级匹配+同音 / `_extend_subclause` 子句边界 / 合并重叠）抽成公共函数，scoring 与 trim15 **共用同一套规则**（预估 = 实剪，DRY + STD-010 载体无关）。
2. **scoring 加 style 分支**：`score_duration_fit` 输入按 style 分支——dense 用「精剪预估时长 + dense 分段（<15=0 / 15–18=4 / 18–30=10 / >30 递减）」，original 用「组时长 + 30–60s 分段」不变。
3. **style 传递同构**：`run_batch --style` 透传 scoring（现只透传 trim15），scoring 也支持 `--style`、不传读 config（与 trim15 同构）。
4. **dense 分段配置化**：config.toml `[steps.scoring]` 加 dense 时长分段参数，不写死。
5. **验收（零豆）**：重跑 scoring，验证 dense 组 Top7 里 ≥15s 组数 1/7 → 5/7（对齐纯对比取证）；**original 零退化**（original 打分路径不动，分值/md5 不变）。

**A 改造实现验收（2026-12-19，03 完成，commit `f770db8`，验收全绿）**：

- **dense Top7 达标**：重跑 scoring `--style dense`，Top7 里 ≥15s 组数 = **5/7**（g04/g09/g08/g07/g03）；且 40 组 `final_score` 与纯对比取证 default 变体**逐组全等（0 差异）**、`dense_estimate_seconds` 与 stage1_stats `subclause_total_s` **完全相等（差 0）** ⇒ 抽公共模块后「scoring 预估」与「trim15 实剪」同一套规则，预估准。
- **original 零退化**：重跑 scoring（config 默认 `style="original"`），40 条 scores **deep equal**、`scoring_report.md` **字节相同**、`unmatched_words.json` 同（122）⇒「步骤不变只变参数」守住。
- **trim15 行为不变**：fixture 重跑 `trim15concat --style dense`，`trim_report.json` 重构前后 **deep equal**，g8 = 3 子句 19.318s、6/6 卖点、bytes 11309566 不变。
- **静态/单测**：ruff/mypy 绿，`pytest` **140 passed**。取证 `data/spike/dense/scoring-a-impl/FINDINGS.md`。
- **落点**：`src/liveclip/dense_anchor.py`（公共模块）+ `scoring.py`（`score_duration_fit_dense` + style 分支）+ `config.toml`（`style` + 7 个 `dense_duration_*`）+ `run_batch/run_step`（`--style` 透传 scoring）。

### 6.7 缺陷修复（B-1 / B-2 / B-3 / B-4）

- **B-1 分辨率硬淘汰**：prescreen 新增第 5 信号「分辨率」作硬淘汰判据 P4 —— 逐关键帧采样、**时长加权取众数** = 主流分辨率；段编码高度低于主流高度即淘汰并留痕（沿用 N-13 可强制保留）。**放弃拉伸**（低分辨率拉伸糊 + 变形）。落点：`resolution.py` 原语 + prescreen 内核 + 编排层。
- **B-2 成片 <3s dropped（2026-12-20 修正，原 15s）**：package 出片后 `probe` 实测时长 <3s → dropped，不记账不产出、**跳过继续下一条**（不中断整批）。**修正理由**：15s 太严——dense 精剪天然短，g04 精剪 15.3s 缩水后 14.6s **三次撞 15s 地板被 drop**（内容完整、只差 0.4s）；用户定「剪辑好的除非完全不可用尽量不 drop、要卡在剪辑前卡」。**成片侧只兜「完全不可用」废片**（0.5s 那种连一个卖点都说不完的），probe 失败/编码损坏另走 failed、不在此列。下限 = 3.0s。
- **语义边界（修订）**：B-2 下限是**成片侧**判据（现 3s，只兜废片），与**剪辑前**的素材侧判据（粗切段 15s、密集区间 20s、dense 挑句层 15s）各自独立、不合并——「卡」的职责在**剪辑前**（挑句层 15s 省豆），成片侧只兜极端废片。
- 完整方案见 `prompts/prompt-03-bugfix-resolution-duration.md`（已交 03，实现中）。
- **B-3 时间轴漂移修复**：容器 PTS 轴 vs ASR 解码轴 0.5% 漂移（ts 分片边界台阶式累积）→ C′ 逐片 offset 映射 + 封面 `-loop 1`。详见 [ADR-050](../../docs/adr/050-timeline-unification-drift-fix.md)，已实现验收。
- **B-4 多款号 sku 不拦截（2026-12-19 定案，撤销原「止血」）**：dense 组可跨多款号，match 的 llm 档对跨款号组产出**斜杠 sku**（如 `101-CMC26001/CMC26002`）。原判「斜杠 sku 触发 smartedit 渲染失败」**已证伪**——smartedit 契约不收 sku（仅 `--video-file / --enable-quick-cut / --lang / --template-material-id`），sku 只进本地台账；且账本 `edited.json` 已有 2 条斜杠 sku 成功成片（`@572.900`、`@2592.300`，1.0 真实产出）。g5 失败（`rendering_video 65%`，复现 2 次）真因未解，嫌疑 = g5 素材内容或随机模板，与 sku 无关。**定案：不拦截**，斜杠 sku 照常出片记账（1.0 口径）；账本多款表达沿用斜杠分隔（对应 P-25），多条款共享 video_id 留 3.0。**扩展余地**：未来若要账本款号唯一，在 package 阶段 `_load_items_from_recut` 读 sku 后加拦截即可，触发条件 = 下游选品/上架依赖单一款号时。
- **B-5 库外组放行出片（2026-12-20 定案）**：match 判 `out_of_library`（款号库里无此款）的组，**照常出片**、款号记「待确认」占位、事后补款号。**根因与边界**：smartedit 契约不收 sku（出片本不需要款号），sku 只进本地台账（跨场去重 + 下游选品）；package 原逻辑 `_matched_skus` 只认 `confirmed`，把 `out_of_library`（库里真没有、人标也标不出）和 `manual_pending`（还没标、人标完就有）**混为一谈一起卡** ⇒ 库外优质组（g07/g09/g08，精剪 19–27s）被「库里没货」的数据问题卡死、白剪。**定案：只放行 `out_of_library`**（sku 记「待确认」），`manual_pending` 维持人工关口（ADR-047）不绕过。补款号两条路：① 补库后重跑 match 回绑；② `--set-sku` 人工补台账（ADR-013）。**代价**（已知、接受）：库外片款号挂账待补期间，跨场同款去重暂时失效、下游选品拿不到款号。

**2026-12-20 补：cover 侧 `run_cover._matched_skus` 同步对称放行**（confirmed 记款号、`out_of_library` 记「待确认」、`manual_pending` 跳过），消除 package/cover 两处 `_matched_skus` 的口径漂移。⚠️ 定位是**口径一致性**，非「让库外组出封面」——cover 的 sku 用于查商品图，「待确认」查不到图 ⇒ `--vision` 仍跳过、默认（开拍）模式走切片帧兜底（库外组缺商品图属 T45 范畴，另行处理）。

**2026-12-20 补：`keep_top_n` 截断纳入库外组** —— match 过滤落地后，`_build_dedup` 的 `keep_top_n` 截断候选集 = `dedup["kept"]`（只含 confirmed），`out_of_library` 组游离在 kept/dropped 之外 ⇒ 库外组一多即突破出片上限。修复：截断候选集扩为 `confirmed 去重保留 ∪ out_of_library`，统一按 `final_score` 截 `keep_top_n`，超出进 `dropped`。

**2026-12-20 定：`keep_top_n = 5`**（原 7）。理由：库外组 = 款号待补的**正式候选**（出片本不需款号，款号只服务跨场去重 + 下游选品），与 confirmed 一视同仁进「打分排序取 Top N」，不设「放行/不放行」二元开关；若过滤+去重后跑出来太少，大概率是直播质量 / 词库 / 代码 bug，不应放宽到 7 去掩盖。

**2026-12-20 定：subcopy 的 basis 校验改「按句吸附」**（e2e-full-recheck 暴露）。**根因**：`build_style_inputs` 筛素材句用「与组区间有重叠即可」（`> 0.0`），允许句子的 start/end 横跨组边界；但 `check_style_copy` 第一道校验要求「basis 严格落在组区间 ±0.5s」——两口径自相矛盾，dense 组聚类边界与素材句边界错位 2~28s ⇒ subcopy 20/27（74%）失败、失败组不入 copy.json。**定案**：basis 合法范围从「组区间（`material.start/end`）」改为「**素材句范围**（`material.sentences` 的 min start ~ max end）」，对齐真实素材句；第二道「能在素材句找到对应句」（`_basis_matches_material`）保留，防编造红线不破。落点：`copy.py::check_style_copy`（ADR-016 决策 4 演进）。

**2026-12-20 定：package/cover 条目源解耦 copy.json + 卖点词兜底标题**（e2e-full-recheck 暴露）。**根因**：dense 线出片由 scoring+match+trim15 决定，文案只是发布标题；但 `run_package._load_items_from_recut` 与 `run_cover._load_copy` 条目源 = copy.json，把「文案清单」当成「成片清单」⇒ subcopy 失败 → copy.json 缺组 → 有精剪成片但无文案的组（g8/g9/g11）被漏掉 → package 0 候选。**定案**：① 条目源改为 `trimmed/` 精剪成片 + match 款号（遍历主体 = trimmed/ 目录的 `groupXX_精剪.mp4`，款号 `_matched_skus` 回绑、dedup dropped 跳过）；② copy.json 降级为**可选标题源**——有文案用文案，无文案用 `trim_report.json` 的 `selling_points_hit` 前 N 词拼接兜底标题（≤40 字、hashtags 用固定格不含特有词）。出片不再被文案阻塞。落点：`scripts/run_package.py` + `scripts/run_cover.py`（ADR-044 决策 1 演进）。

---

## 附录 A. 当前未决项

**完整台账见 [docs/README.md](../../docs/README.md)**（唯一权威位置）。2.1 相关的真未决项：

- **Q-2.1-5 / Q-2.1-6（dense 技术方案）**：✅ 已取证（2026-12-18）——核心句判定=纯规则复用 scoring（无需 LLM）；smartedit 缩水=语义删减（非去沉默/非能量删减）。设计决策见 §6.6（句切分机制 = 卖点锚定子句精剪，已随包 E 实现）。
- **Q-2.1-1（盘点分工）**：✅ 已由 ADR-049 关闭。
- **S-1 基线**：✅ 基线已落盘（`data/spike/dense/full-e2e/s1_baseline.json`，122 未命中词）；「人审候选 + 对比基线」降级待 2.2 benchmark 补验（2026-12-21 用户定）。

## 附录 B. 实施顺序（单一来源）

1. **B-1 / B-2 / B-3 修复** —— ✅ 已实现验收（B-1 分辨率硬淘汰 / B-2 成片 <3s dropped / B-3 时间轴漂移逐片 offset 映射，见 §6.7 + ADR-050）。
2. **底座 + 包 A + 包 D**（P0 主链路）—— ✅ 已实现（12-18 台账/collector/apply + 包 A 术语闭环 + 包 D 账号配置；12-19 词库迭代首跑落 23 词）。
3. **dense 取证**（Q-2.1-5/6）—— ✅ 已完成（2026-12-18），结论与决策见 §6.6。
4. **包 E dense 实现** —— ✅ 已实现验收（12-19 commit `e41a83d` 卖点锚定子句精剪 + `f770db8` 打分 A 方案；12-20 库外组放行 / keep_top_n=5 / subcopy 吸附 / package 解耦；12-21 trim15 地板 10s + publish 取整）。
5. **包 B + 包 C**（P1 沉淀型）—— ⏸ 延 2.1.x（不阻塞 2.1 收尾）。
