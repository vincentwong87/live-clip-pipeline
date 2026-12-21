# ADR-048 — 账号配置收敛（账号 = 平台+地区，品类固定；`[accounts.<name>]` 结构 + 换账号检查清单）

**状态**：accepted
**日期**：2026-12-17
**关联**：spec 003 §4.4（包 D 可迁移配置边界）｜[ADR-037](037-lexicon-merge-and-config-externalization.md)（运行参数 → config.toml / 知识数据 → md，本 ADR 不推翻）｜[ADR-017](017-hashtag-strategy.md)（hashtag 固定格先例）｜[ADR-046](046-asset-ledger-audit-trail.md)（台账不复制资产本体，glossary 字段只是指针）｜[STD-010](../standards/010-carrier-independence.md)（执行载体无关）

## 背景

spec 003 §4.4 包 D 要求三件事：① 账号级配置集中（换账号只改配置、不改代码、不碰词库本体）；② 换账号检查清单（缺配有明确默认值或明确报错，**不静默用错账号的配置**）；③ 结构预留语言/平台维度。

**「账号」语义先定死（2026-12-17 用户拍板）**：账号 = **平台 × 地区** 两个正交维度（「TikTok 新加坡店」与「抖音国内店」是两个账号）；**品类固定不变**（香云纱女装），故 `[accounts.<name>]` 不含品类维度，`glossary` 只是指向唯一一套词库的指针。平台维度作「身份标识」进结构、2.1 只实现 tiktok（决策 7）；语言维度仍 3.0 预留（决策 5）。

现状是「账号级策略散落三处、没有一个账号实体」：

| 账号级字段 | 2.0 位置 | 现状 |
|---|---|---|
| hashtag 固定格 | `[hashtag].base`（顶层） | 注释自己写着「多账号时再扩 `[accounts.<name>]` 结构」 |
| 发布位置 + 期望文本 | `[steps.upload].location` / `location_expect` | 已写死「滨海湾」，「换账号改这里」靠人记 |
| 错峰时间槽 + 每天上限 | `[steps.upload].schedule_slots` / `max_per_day` | 代码注释自证「`max_per_day` 是**账号级**约束，不是场次级」 |
| 语言 + 额外 tag | `[steps.copy/subcopy].language` / `hashtag_extra_languages` | 语言维度（3.0） |

而 `account` 本身只是**一个字符串**：所有 CLI（`run_publish` / `run_upload_prepare` / `record_upload` / `reconcile_upload` / `run_batch`）都接受 `--account`，但它只充当**幂等键的一半** `(source_sha256, account)`，背后没有「账号配置」实体。⇒ 换账号时「要改哪些地方」没有清单，全靠人记得。

## 决策

### 1. 账号配置实体 = `[accounts.<name>]` 每账号一段（dataclass `AccountConfig`）

```toml
# config.toml
default_account = "tiktok_xys"     # 缺省账号指针（决策 3）

[accounts.tiktok_xys]              # 账号名 = 段 key（bare key）
platform = "tiktok"                # 平台身份标识（决策 7：2.1 只实现 tiktok，非 tiktok 报未实现）
hashtag_base = ["香云纱", "丝绸", "新加坡", "马来西亚"]
location = "滨海湾"
location_expect = "滨海湾"
schedule_slots = ["12:00", "20:00"]
max_per_day = 1
glossary = "docs/standards/005-fabric-glossary.md"   # 词库选用指针（品类固定 ⇒ 唯一一套）
# language = "zh"                  # 预留，2.1 不启用（决策 5）
```

**默认值只在 `AccountConfig` dataclass 定义处**（STD-002），`[accounts.<name>]` 段省略字段即用默认。账号名作为 TOML key：英文/数字/下划线用 bare key，含中文或特殊字符用引号 `["香云纱店"]`（TOML 合法）。

### 2. 收敛清单：6 迁入、5 不迁

**迁入 `[accounts.<name>]`（账号级策略，6 个）**：

| 字段 | 2.0 位置 | 迁入后 |
|---|---|---|
| `hashtag_base` | `[hashtag].base` | `[accounts.<name>].hashtag_base` |
| `location` | `[steps.upload].location` | `[accounts.<name>].location` |
| `location_expect` | `[steps.upload].location_expect` | `[accounts.<name>].location_expect` |
| `schedule_slots` | `[steps.upload].schedule_slots` | `[accounts.<name>].schedule_slots` |
| `max_per_day` | `[steps.upload].max_per_day` | `[accounts.<name>].max_per_day` |
| `glossary` | （2.0 在 `[steps.asr].glossary_path` / `[steps.subcopy].glossary_path` 各写一遍同一路径） | `[accounts.<name>].glossary`（唯一真源，删步骤级两处） |

**不迁（留原处）**：

- `mode`（`[steps.upload]`，recheck/auto）—— **运行模式**，是「这一次怎么发」的运行态（CLI 级覆盖），**不是账号策略**。
- `style`（包 E 新增，original/dense）—— **本次需求的选择**，是「这一次怎么剪」的剪辑风格，与账号（平台×地区）无关，落 `[steps.trim15concat].style`（修订见下）。
- `language` / `hashtag_extra_languages`（`[steps.copy/subcopy]`）—— **语言维度**，spec 决策 3 明说 2.1 只启用账号维度、语言 3.0。
- `account` 字段本身 —— **消失**，账号名变成 `[accounts]` 的 key（幂等键仍用这个 key）。
- 纯技术参数（`cover_seconds` / `duration_tolerance` / `allow_reupload` / `cover_image_suffix`）—— 与账号无关。

**修订（2026-12-18 用户拍板）：`style` 移出账号级。** 原方案把 `style`（original/dense 剪辑风格）归入 `[accounts.<name>]`，理由是「2.1 启用账号维度」——站不住。style 是**「这一次怎么剪」的需求选择**，与「账号 = 平台×地区」无本质关系（SG/TH 账号都可能想试 dense）。归账号级的后果：剪辑步骤 `trim15concat` 要绕道 AccountConfig 读风格，换风格得改账号段或换账号，语义别扭。**修正**：`style` 落 `[steps.trim15concat].style`（默认 original），CLI `--style original|dense` 覆盖（运行态，STD-002 §1.1）。`AccountConfig` 删除 style 字段。**与 `mode` 同构**：mode 是「这次怎么发」、style 是「这次怎么剪」，都是运行态，非账号策略。

### 3. 激活机制：CLI `--account` 为唯一真源 + `default_account` 兜底，缺段报错

- **`--account <name>` 升级语义**：从「幂等键字符串」升级为「账号配置 key」——传入后，账号级策略（hashtag/location/排期/glossary）全部从 `[accounts.<name>]` 读。入口现成、零新增（STD-010：执行载体无关）。
- **缺省指针**：CLI 不传 `--account` 时读顶层 `default_account`。
- **缺段硬报错**：`--account <name>` 但 `[accounts.<name>]` 不存在 → **明确报错「未配置账号 <name>」**，绝不静默回退到别的账号。这是「不静默用错账号的配置」的第一道机制。

**修订（2026-12-18 用户拍板）：账本回填类 CLI 的 `--account` 不升级语义、不绑段**。原「所有 CLI 已有 `--account`」的说法不精确——6 个带 `--account` 的 CLI 分两类：

| 类别 | CLI | `--account` 语义 | 本 ADR 处理 |
|---|---|---|---|
| **激活类**（消费账号级策略） | `run_publish` / `run_upload_prepare` | 账号配置 key | 升级语义 + 缺段硬报错 |
| **账本回填类**（不消费策略） | `record_upload` / `record_deletion` / `reconcile_upload` | 「这条片属于哪个账号」的幂等键 | **保持原样**，不绑段、不做缺段报错 |
| **转发类**（自己不消费，只把 `--account` 转给 upload） | `run_batch` | 透传 | 不自己绑段；转发到 upload 后由激活类接管（缺段报错在 upload 触发） |

**理由**：账本回填不激活任何账号策略，绑段只会让 2.0 历史账本里不匹配段名的 account 值在回填时全部报错（而这些 CLI 根本不用账号策略）。「不静默用错账号」的风险在真正激活策略的上传/发布侧，不在回填侧。

### 4. 缺配语义：字段缺 = 默认值；「换账号检查清单」列出必配项

`[accounts.<name>]` 内字段缺失 → 用 `AccountConfig` 默认值（安全默认，见下）。但「换账号检查清单」（包 D 产出物之一）必须**显式列出**哪些字段建议显式配，并注明缺省的默认值是什么：

| 字段 | 缺省默认 | 换账号时 |
|---|---|---|
| `hashtag_base` | `[]`（不拼固定格） | **强建议显式配**（新账号 hashtag 几乎必填） |
| `location` / `location_expect` | `""`（不填位置） | 建议显式配（位置是账号级策略） |
| `schedule_slots` / `max_per_day` | `("12:00","20:00")` / `1` | 默认可接受，想错峰再改 |
| `glossary` | STD-005 路径（内置基线） | 2.1 只有一套词库，无需改 |

**关键语义澄清**：`hashtag_base=[]`、`location=""` 是**合法语义**（「不拼固定格」「不填位置」），不是「用错账号的配置」。真正的「用错」风险是「换账号忘了改、串到旧账号的值」，而 `[accounts.<name>]` 结构**本身**就消除了这个风险——每账号物理隔离一段，切换靠 `--account` 选段，不存在「忘改」的路径。

### 5. 结构预留：`language` 字段级预留；`platform` 启用为身份标识（见决策 7）

- **`language` 预留**（3.0 多语言）：`AccountConfig` 预留 `language` 字段位，2.1 不启用（注释标注）。语言与地区强绑定（新加坡=中+英、马来=马+中+英），但「语言内容生成」是另一码事，留 3.0。
- **`platform` 启用**（2.1 就作为身份标识进结构，见决策 7），不再归「预留」。
- **不做子层** `[accounts.<name>.<platform>]`——平台作为字段而非子层，避免为一个未实现的维度设计层级结构（过度前置）。

### 6. 迁移 = 2.1 breaking 迁走旧字段；glossary 是资产指针不复制本体

- **2.1 是 release/V2.1 分支**（非 2.0 补丁），可直接 breaking：删 `[hashtag]` 顶层段、`[steps.upload]` 里的 `location`/`location_expect`/`schedule_slots`/`max_per_day`/`account`，代码里的 `load_hashtag_config` 与 `load_step_config` 的 hashtag 注入逻辑改为「从 `[accounts.<active>]` 读」。迁移说明写进 CHANGELOG + 换账号操作说明。
- **`glossary` 是「资产指针」**，指向 md 词库本体的**路径**，不复制内容（对齐 ADR-046「台账/配置不复制资产本体」）。2.1 只有一套词库（STD-005），`glossary` 字段实际是个「预留可换」的指针；3.0 多套词库时，换账号换 `glossary` 路径即可，词库本体与迭代闭环（包 A）完全不受影响。
- **`glossary` 立即收敛为唯一真源（2026-12-18 用户拍板修订，取代上一条的「预留可换」口径）**：删 `[steps.asr].glossary_path` / `[steps.subcopy].glossary_path` 两处步骤级字段，改由 `load_step_config` 从 `[accounts.<active>].glossary` 注入（与 `hashtag_base` 同构）。**理由**：同一份词库路径若在「账号级 + 步骤级」各写一份，就是双轨——改词库路径时两处不同步即静默割裂（asr 纠偏读旧路径、subcopy 纠错读新路径）；收敛到账号级一处真相后，asr / subcopy 读同一个值，3.0 换账号换 `glossary` 路径即一处生效。步骤级 `glossary_path` dataclass 字段保留为注入目标（默认空 = 用内置基线表），正常走账号级注入覆盖。
- **不推翻 ADR-037**：本 ADR 是在 ADR-037 的「运行参数 → config.toml」口径下，把「账号级策略」这个子集进一步按账号隔离组织。仍是「配置方便人改」，不涉及知识数据（md）。

### 7. 账号语义 = 平台 + 地区，品类固定；`platform` 是身份标识 + 分发点，不写抽象层

**三件事（2026-12-17 用户拍板）**：

1. **账号 = 平台 × 地区**：`[accounts.<name>]` 承载这两个维度的参数（地区参数 = location/地域 hashtag/时区/排期；平台 = `platform` 身份标识）。
2. **品类固定（香云纱女装）**：`glossary` 是指向唯一一套词库的指针，结构不含品类维度。多品类是「资产重建」（另一个项目），不是「换账号」，彻底与账号配置解耦。
3. **其他平台「代码已支持」的精确边界 = 字段 + 分发点 + 未实现报错，不是抽象层**：

   - `platform` 字段进 `AccountConfig`，记录「这个账号在哪个平台」；
   - 代码里留**一个明确的分发点**：`platform == "tiktok"` 走现有实现，其他值 → **抛「该平台未实现」**（明确报错，不静默、不假装支持）；
   - **明确不做**平台抽象层（下载器/发布器接口、factory 模式）——现在只有一个平台，为「不存在的第二个平台」设计接口 = 为一个没人用的抽象付复杂度成本（违反 YAGNI）。抖音/视频号的真实实现形态（大概率接 social-auto-upload，而非 liveclip 重写发布器）3.0 才定，现在写接口大概率设计错。

**为什么平台不能用配置隔离**：下载（TikTok `fetch_hls` vs 抖音 vs 视频号）与上传（TikTok Studio vs CDP vs iframe）是三套独立代码，差异**穿透每一层**，`platform` 字段只能「标识 + 分发 + 报错」，挡不住机制差异。真正的多平台支持是 3.0 的代码工程，2.1 只做到「结构能表达、跑起来会报未实现」。

## 后果

**正**：换账号（同品类同平台，换地区）= 加一段 `[accounts.<新账号>]` + 传 `--account 新账号`，代码/prompt 零改动；「要配哪些项」有清单；缺段报错、不静默串号；`platform` 字段让结构能表达「抖音账号」的存在（跑起来报未实现），未来接第二条路时不用重构账号结构；品类固定，多品类资产重建彻底与账号解耦。

**负**：2.0 → 2.1 是一次 breaking 迁移（删旧字段），跑 2.0 的旧 config.toml 会报未知字段；`default_account` 是新增的顶层概念，需在 config 顶部显式声明；`platform` 字段 2.1 实际只有 tiktok 一个合法值，其他值只会报错——这是「预留」的诚实代价（不能假装支持）。

**中性**：`[accounts.<name>]` 单层结构在 3.0 多账号矩阵（几十个账号）下会变长，但那是 3.0 的问题，届时再考虑「账号分组/继承」不迟（现在过度设计会背一个没人用的复杂度）。
