# 003 — 直播切片流水线 2.1 实施计划

**状态**：设计中 —— 底座 / 包 A/B/C/D / B-1/B-2 已定案；包 E（dense）句切分与核心句判定**待取证**（Q-2.1-5/6），取证后补 ADR-050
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

### 6.7 缺陷修复（B-1 / B-2 / B-3 / B-4）

- **B-1 分辨率硬淘汰**：prescreen 新增第 5 信号「分辨率」作硬淘汰判据 P4 —— 逐关键帧采样、**时长加权取众数** = 主流分辨率；段编码高度低于主流高度即淘汰并留痕（沿用 N-13 可强制保留）。**放弃拉伸**（低分辨率拉伸糊 + 变形）。落点：`resolution.py` 原语 + prescreen 内核 + 编排层。
- **B-2 成片 <15s dropped**：package 出片后 `probe` 实测时长 <15s → dropped，不记账不产出、**跳过继续下一条**（不中断整批）。
- **语义边界**：B-2 的 15s 是**成片侧**判据，与粗切段 15s、密集区间 20s 两个**素材侧**判据各自独立、不合并。
- 完整方案见 `prompts/prompt-03-bugfix-resolution-duration.md`（已交 03，实现中）。
- **B-3 时间轴漂移修复**：容器 PTS 轴 vs ASR 解码轴 0.5% 漂移（ts 分片边界台阶式累积）→ C′ 逐片 offset 映射 + 封面 `-loop 1`。详见 [ADR-050](../../docs/adr/050-timeline-unification-drift-fix.md)，已实现验收。
- **B-4 多款号 sku 不拦截（2026-12-19 定案，撤销原「止血」）**：dense 组可跨多款号，match 的 llm 档对跨款号组产出**斜杠 sku**（如 `101-CMC26001/CMC26002`）。原判「斜杠 sku 触发 smartedit 渲染失败」**已证伪**——smartedit 契约不收 sku（仅 `--video-file / --enable-quick-cut / --lang / --template-material-id`），sku 只进本地台账；且账本 `edited.json` 已有 2 条斜杠 sku 成功成片（`@572.900`、`@2592.300`，1.0 真实产出）。g5 失败（`rendering_video 65%`，复现 2 次）真因未解，嫌疑 = g5 素材内容或随机模板，与 sku 无关。**定案：不拦截**，斜杠 sku 照常出片记账（1.0 口径）；账本多款表达沿用斜杠分隔（对应 P-25），多条款共享 video_id 留 3.0。**扩展余地**：未来若要账本款号唯一，在 package 阶段 `_load_items_from_recut` 读 sku 后加拦截即可，触发条件 = 下游选品/上架依赖单一款号时。

---

## 附录 A. 当前未决项

**完整台账见 [docs/README.md](../../docs/README.md)**（唯一权威位置）。2.1 相关的真未决项：

- **Q-2.1-5 / Q-2.1-6（dense 技术方案）**：✅ 已取证（2026-12-18）——核心句判定=纯规则复用 scoring（无需 LLM）；smartedit 缩水=语义删减（非去沉默/非能量删减）。设计决策见 §6.6。句切分机制待包 E 实现时定，不单独补 ADR。
- **Q-2.1-1（盘点分工）**：✅ 已由 ADR-049 关闭。
- **S-1 基线**：实现包 A 前先量一次基线（单场未命中词数 / 错字数）落盘。

## 附录 B. 实施顺序（单一来源）

1. **B-1 / B-2 修复** —— 🔄 03 实现中（prompt 已交，`release/v2.1` 分支）。
2. **底座 + 包 A + 包 D**（P0 主链路）—— 定案，待 03 接。
3. **dense 取证**（Q-2.1-5/6）—— ✅ 已完成（2026-12-18），结论与决策见 §6.6。
4. **包 E dense 实现** —— 依赖 §6.6 设计决策（缩水余量 / 放弃判据 / 卖点句完整性校验）。
5. **包 B + 包 C**（P1 沉淀型）—— 排期紧可延 2.1.x。
