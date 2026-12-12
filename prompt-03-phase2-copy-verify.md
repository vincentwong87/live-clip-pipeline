# prompt-03-phase2-copy-verify：阶段 2 文字侧 · 文案（相邻卖点组级）+ 文字校验 + 降耗

> 派发对象：03（编码实现 + 真跑取证）
> 模型：Flash（执行任务）
> 状态：**中间态（讨论中，未定案）** —— 粒度从「款级」再改为「相邻卖点组级」，见 §0 与 §2。降耗部分（§3.3/§3.4/§7/§8/§9）不变。

---

## 0. 一句话目标

把文案粒度定为**相邻卖点组级**（gap≤30s 聚类，替代「款」——「款」依赖的 `style_boundaries`
已证幻影，见 ADR-016 中间态修订），
并一次性落实**降耗三杠杆**：reasoning_effort 调档、换轻模型、落盘 usage。

---

## 1. 背景：粒度两轮演变（必须看懂再动手）

第一版 prompt 把文案粒度写成「子片段级」——让 41 个续切子片段各生成一条文案，导致
41 次 LLM 调用、跑到第 16 个就撞 MiniMax Token Plan 配额（429/2056）。错源：把「续切
产出的素材子片段」误当成了「发布单位」。子片段是素材，不是发布单位。

第二版（上一版）纠正回「款级」，用 `style_boundaries` 粗分组。但数据复查（[RES-018](
../docs/research/018-vocab-prescreen-pilot.md) 关联的续切数据）发现 `style_boundaries`
**是幻影**：既漏标（一个「款」横跨 628s 塞 13 个卖点 = 多款被并成一个）、又错标（把
dense 边界当换款点）。所以「款级」的分组依据也不可靠。

**本版（中间态）**：改用「相邻卖点组」——按相邻子片段的 gap≤30s 聚类，只依赖已验证的
dense_ranges + 一个 gap 参数，不依赖 style_boundaries。

**用户 2026-12-12 拍板的口径**（照做，不重议）：
- 一个视频 = 一个**相邻卖点组** = **多个卖点**（不是单卖点）；封面也写多卖点。
- 组识别**宁拆不并**：不小心把一组拆成两组也接受，不强行合并。
- 同一组内卖点讲解不连续是常态（切片本来就按卖点切），不追求连续。
- 跨场次聚合卖点 = 方向，**本期不做**。
- **红线：真正消耗（LLM 调用）的，只有「有限几个」组。**

---

## 2. 已定决策（照做，不重新决策）

1. **粒度 = 相邻卖点组级**（中间态，替代款级）。产出 `copy.json` 按「组」索引，不是子片段索引。
2. **2.0 的「组」来源**：`subclips.json`（41 子片段）+ `analysis_llm.json`（dense_ranges）。
   ⇒ 组要**从子片段按 gap 聚类**（见 §3.1），**不再用 `style_boundaries`**（已证幻影）。
3. **多卖点聚合**：一组覆盖的多个子片段，其卖点词取**并集**（Top3），作为文案 basis 素材。
4. **术语纠错**：glossary 词表层（ADR-027 决策 1/2），生成后错即拦，不变。
5. **封面沿用开拍**，本任务不碰；视频花字错字接受。
6. **验收 = 链路跑通 + 成本对比**，不抽样论证效果（「术语 100%」归评测集）。

---

## 3. 实现要求

### 3.1 相邻卖点组聚类（gap≤30s，宁拆不并）

输入：`subclips.json`（子片段，含起止秒 + 卖点词 + `dense_refs` + `segment_ids`）。

做法：
- 按子片段起止秒排序，**相邻间隔 gap ≤ 30s 归一组**（gap 阈值可配置，先 30s）。
- **宁拆不并**：gap > 30s 就断开，不强行跨 gap 合并。跨粗切段的子片段按时间主体归属。
- 每组内所有子片段的卖点词取**并集**（去重），作为该组文案的 basis 素材。
- ⚠️ **不再用 `style_boundaries`**：数据复查发现它既漏标（款9横跨628s塞13卖点）又错标，
  是幻影。gap 聚类只依赖已验证的 dense_ranges + 一个 gap 参数，更可靠。

### 3.2 多卖点文案（组级 + Top3）

- 一组一条 title/description/hashtags，文案覆盖该组 **top-3 卖点**（卖点词密度排序），
  不是全卖点（降耗 L4，见 §9）。
- basis：每条主张指向该组区间内的具体起止秒 + 原句要点（对齐 ADR-016 决策 4）。
- prompt 模板复用现有 `SUBCOPY_PROMPT_TEMPLATE`，但**改组级语义**：输入从「一个子片段」
  改为「一个组 + 该组 top-3 卖点词的并集 + 对应起止区间」。

### 3.3 降耗三杠杆（一起上，真跑对比）

| 杠杆 | 做法 | 对比口径 |
|---|---|---|
| **reasoning_effort 调档**（主杠杆） | `reasoning_effort` 是 chat/completions 请求体**顶层字段**，五档 `low/medium/high/xhigh/max`，**省略默认 max**。项目代码现在没传 → 一直在最贵的 max 档跑。文案是结构化输出，官方建议 low/medium。做成可配置，真跑试 `low / medium / max` | 选**质量不崩的最省档**（官方实测：max 输出 token 是 low 的 1.5~5.7 倍） |
| **换轻模型** | `MiniMax-M4`（输出 20 元/百万）vs `MiniMax-M3.1-Flash`（输出 4 元/百万，5 倍差），两个都支持 effort 调档。模型 ID 可切换，真跑对比质量 | 换 Flash + effort=low 叠加，单次成本可压到 M4+max 的 ~1/10 |
| **落盘 usage** | `usage` 字段**逐次落盘**（`prompt_tokens` / `completion_tokens` / `total_tokens`）→ `copy_usage.json`。⚠️ MiniMax **实际返回 `reasoning_tokens` 字段**（RES-019 实测确认，见 §8 第 3 件），要单列落盘 | 降耗证据 = 不同 effort 档的 `completion_tokens` + `reasoning_tokens` 总量对比 |

### 3.4 成本对比产物（RES-019 取证）

等 MiniMax 配额恢复后真跑，产出对比表（**主测 effort 档 × 模型，max_tokens 跟随档位设不截断值**）：

| 配置 | 模型 | effort | max_tokens | 调用次数 | completion_tokens 总量 | 质量（人工扫一眼） |
|---|---|---|---|---|---|---|
| 基线 | M4 | max（现状） | 8000 | N | 实测 | 实测 |
| 省档A | M4 | low | 3000 | N | 实测 | 实测 |
| 省档B | Flash | medium | 4000 | N | 实测 | 实测 |
| 省档C | Flash | low | 3000 | N | 实测 | 实测 |

> max_tokens 跟随档位：effort 越低 reasoning 越少，max_tokens 可越小。若某档
> `finish_reason=length` 截断，**调高该档 max_tokens 重跑**，不要当结论。

---

## 4. 边界（不在本任务）

- **跨场次聚合卖点**：用户明确「本期不做」。
- **封面 / 视频花字 / 字幕**：均不在本任务。
- **15s 精剪**：属续切的延伸（ADR-035 中间态修订 2），是**上游素材侧**的活，不在本任务
  （本任务消费的是聚类后的组 + Top3 卖点，假设上游已产出）。

---

## 5. 交付与验收

1. 组级 `copy.json`（按组索引，每组 title 非空、hashtags 2-5 个）。
2. `copy_usage.json`（逐次 usage 落盘）。
3. RES-019 成本对比表（§3.4）。
4. 门禁：ruff / mypy / pytest 全绿。
5. **分开 commit**：文档归文档、代码归代码，不要 `git add -A` 混提交。

## 6. 需要回 02 定（若遇到）

- 相邻组聚类后组数远超预期（比如 >30），先停回报，不要硬跑。
- 调 effort 到最低（low）仍质量崩塌、或 Flash 质量明显崩塌 → 回报，不自己改判定。

---

## 7. 追加指令（2026-12-12 14:28，02 修订 —— 改对比方向 + 纠正 reasoning 口径）

上一版 §7 有两个错误，一并纠正：

1. **「降 max_tokens」是错的方向**：max_tokens 是「防截断下限」，不是「省钱杠杆」。
   真正的杠杆是 `reasoning_effort`（五档，默认 max）——项目代码一直没传，等于全程
   按最贵的 max 档烧思考 token。**改测 effort 档 × 模型**（见 §3.4 新表）。

2. **「补 reasoning_tokens 口径」作废又修正**：MiniMax 的 usage 返回**实际有
   `reasoning_tokens` 字段**（RES-019 实测确认，见 §8 第 3 件），reasoning 是 output 大头，
   要单列对比。

已探明的机制（照此实现，不再重复取证）：
- `reasoning_effort`：chat/completions 顶层字段，五档 `low/medium/high/xhigh/max`，
  **省略默认 max**。M4 和 M3.1-Flash 都支持；M3 忽略。
- thinking 不能关闭（传 `thinking: {type: disabled}` 返回 400），只能调档。
- 官方建议：结构化抽取/打标任务用 low/medium。

**配额恢复后跑 §3.4 的 4 档对比，产出 RES-019。**

---

## 8. 追加实现清单（2026-12-12 14:49，02 追加 —— RES-017 三个坑，随 RES-019 一起改）

依据 `docs/research/017-minimax-api-pitfalls.md`（官方文档核对），下面三件是**实现活**，
跑 RES-019 时顺手改掉，**不单独开任务**：

1. **删掉 `temperature: 0.0`**：M4 固定 temperature=1，传入值**静默失效**（`match.py`
   现在传 0.0 是误导，代码一直以为自己在做确定性输出，实际全程随机采样）。删掉该
   参数。确定性诉求改为「`reasoning_effort=low` 降随机 + 评测集用**语义对比**而非
   逐字对比」——MiniMax 无 `seed` 参数，无法锁死输出。
2. **`max_tokens` → `max_completion_tokens`**：`max_tokens` 已弃用，全程改用
   `max_completion_tokens`（语义相同：生成长度上限含思考 token，切换不改变行为）。
   涉及 `match.py` / `analyze.py` / `copy.py` 三处请求体组装。
3. **保留并落盘 `reasoning_tokens` 字段**（2026-12-12 15:50 修正）：RES-019 真跑
   实测 MiniMax **实际返回**该字段（单条 usage 有 `reasoning_tokens` + `cached_tokens` +
   `reasoning_included_in_output` 标志，如 Flash-low 单款 `reasoning=438` 占 `output=591`
   的 74%）。RES-017「不返回该字段」是基于官方文档示例的**误判，作废**。降耗对比应
   **单列 reasoning_tokens**（它是 output 大头），别删。

> ⚠️ 第 1、2 件改的是 `match.py` 的请求体组装，影响 A-2b 分析、文案**所有** LLM 调用。
> 改完确认只动了参数传递、没动输出 schema，已有分析产物结构不变。

---

## 9. 降耗扩展（2026-12-12 15:50，02 追加 —— 用户拍板：不升级套餐，从需求+技术两侧压）

RES-019 实测揭示：文案阶段消耗大头是 **input（68%）**，不是 reasoning（22%，已用
effort=low 压住）。每款 input ≈1583 token = 模板 ~500（已缓存 409）+ 款式 ~100 + 素材 facts ~1000。

**四杠杆一起上，限频期间先做本地实现，真跑等配额恢复：**

| # | 杠杆 | 侧 | 做法 | 预期 |
|---|---|---|---|---|
| **L1** | 修缓存 | 技术 | 组索引（原 `style_index`）从 `COPY_PROMPT_TEMPLATE` 里**移除**（写死在模板中导致每组模板差一个数字、缓存失效）；模板完全静态，生成后由代码补回组索引 | 各组模板从全价→缓存价 |
| **L2** | 分析阶段降耗 | 技术 | `analyze.py` 同样加 `reasoning_effort` + 模型切换，套 Flash+low | 分析是更大的配额杀手（RES-014），降幅最大 |
| **L3** | facts 精简 | 需求 | 素材 facts 去 `category` 前缀、summary 压缩；**只保留 dense 区间内的 fact**（dense 外不喂） | input 降 ~30% |
| **L4** | Top-N 卖点 | 需求 | 一组只喂 **top-3** 卖点的 facts（按 dense 权重排序），不喂全部卖点 | input 降 ~50% |

**实施顺序**（限频期间先做，真跑等恢复）：

1. **先做 L1 + L3 + L4**（纯本地改 `copy.py`，不调 LLM）：修缓存、精简 facts、Top-N。
   改完 input 预计 1583 → 600~800 token/组。
2. **L2 分析阶段降耗**：改 `analyze.py` 加 effort/模型参数（本地改代码）；**真跑对比
   `dense_ranges` 质量**（L2 的风险点，分析是链路基石）等限频恢复后做。
3. **真跑验证**（限频恢复后）：对比四杠杆叠加后的 input/reasoning/total 总量，以及
   文案质量、dense_ranges 质量是否退化。

**风险点（照做时注意）**：
- **L2 动分析质量**（dense_ranges 是整条链路基石），必须真跑对比、不能拍脑袋降。
- **L3/L4 让 basis 变薄**（少喂卖点 facts），文案覆盖的卖点会变少 —— 这是**用户接受
  的需求让步**（一组文案覆盖 top-3 卖点即可，不要求全卖点）。

**与 §3.4 的关系**：4 档对比表照旧跑（baseline 补跑即可收口）；四杠杆的降耗效果在
§3.4 基础上**再对比一轮**（降耗前 vs 降耗后），token 口径统一 input/completion/reasoning/total。

---

## 10. 中间态提醒（2026-12-12 下午，02 标注）

本 prompt 的「相邻卖点组级」是**讨论中的中间态**，尚未定案（见 ADR-016/035/028 的
「中间态修订」区块）。03 实现时：
- 把「gap 阈值」「Top3」「15s 精剪（上游）」都做成**可配置参数**，不要写死；
- 若遇到「gap 聚类结果异常 / 组数远超预期 / Top3 卖点密度算不出」等，**先回报 02**，
  不要自己拍板改口径。

---

## 11. 追加指令（2026-12-12 下午，02 决策 —— A-2b 瘦契约，纯本地改 analyze.py，不调 LLM）

依据：ADR-034「瘦契约修订」（用户已接受）+ ADR-035「瘦契约修订」（推翻决策 3 verdict 保留）。

### 11.1 目标

A-2b 每次调用输出 7 字段，下游只消费 `dense_ranges` 1 个（subclip / entrypoint 只读它）。
其余 6 字段（verdict / verdict_reason / speech_good / visual_trigger / sub_segments / style_boundaries）
既下游不消费、又 RES-014 已证段级无区分度，是白烧 output + reasoning token。
⇒ **输出契约收敛为 1 字段**，连带砍掉只为 visual_trigger 服务的帧信号输入。

### 11.2 实现要求（纯本地，零 LLM 调用）

改 `src/liveclip/analyze.py`：

1. **输出契约瘦身**：`ANALYZE_PROMPT_TEMPLATE` 删掉 `verdict`/`verdict_reason`/`speech_good`/`visual_trigger`/`sub_segments`/`style_boundaries` 的判定语义与输出模板，只保留 `dense_ranges` —— 输出 JSON 只要求 `{"dense_ranges": [{"start":.., "end":.., "selling_points":[..]}]}`。
2. **输入瘦身**：`build_prompt` 删「画面物理信号」段落（`signals.to_prompt_lines()` 不再调用）—— 帧信号只服务 visual_trigger，砍掉后对「口播讲卖点」判定无用。
3. **数据结构收敛**：`SegmentAnalysis` 只留 `segment_id` + `dense_ranges`，删其余 6 字段。
4. **解析收敛**：`parse_analysis_response` 只解析 `dense_ranges`；`_detect_absolute_times` 的时间收集只来自 dense 的 start/end。
5. **统计口径改**：`run_analyze` 的「保留/丢弃」统计，原来数 `verdict`，改成数「dense_ranges 非空 = keep」（等价关系，ADR-035 决策 3 已定）。
6. **report 打印**：删 verdict / speech_good / visual_trigger 相关打印，改打印 dense 数量。

### 11.3 配套（与 §3.1 一起，style_boundaries 彻底移除）

- `subcopy.py` 的「款粗分组」（读 `style_boundaries`）已在 §3.1 改为 gap 聚类，本任务确认它**不再读 `analysis_llm.json` 的 `style_boundaries`** —— 瘦契约后该字段不存在，读到空会让所有子片段归一组。
- 下游 `subclip.py` / `entrypoint.py` 只读 `dense_ranges`，**不受影响**，无需改。

### 11.4 边界

- **不调 LLM**：本任务是纯本地改代码，不跑真跑。真跑对比（瘦契约 × effort × 模型）等配额恢复后与 RES-019 一起做。
- `FrameSignals` / `SegmentInput.signals` 字段是否删除：自行判断（只要 prompt 不再喂帧信号即可；保留无害，删则更干净）。
- **测试**：本任务改 analyze.py 契约，会连带红 tests 里引用旧契约字段的断言。**不要自己改断言**——整理成 proposal 交 04（项目约定：03 只写实现不碰测试）。

### 11.5 验收

1. `ANALYZE_PROMPT_TEMPLATE` 输出只要求 dense_ranges。
2. `build_prompt` 不含帧信号段落。
3. ruff / mypy 绿；pytest 若红，红的整理成 proposal 交 04，不自己改。
4. 分开 commit：文档归文档、代码归代码。

---

## 12. 追加指令（2026-12-12 傍晚，02 决策 —— 款级实现改造清单 + 分批执行）

### 12.0 一句话

代码库里**已经有一版「款级」实现**（`copy.py` 下半段 L1344 起 + `steps/subcopy.py`），
它就是 `style_boundaries` 证伪后要**推翻**的那版。本任务是**改造已有代码**，不是新增文件。
**所有不依赖限频（零 LLM 调用）的活先干完，真跑对比等配额恢复再跑。**

### 12.1 款级老实现符号清单（改这些，不要新增文件）

> 行号是 2026-12-12 现状，改动后以符号名 grep 为准。

| 文件:符号 | 现状（款级老实现） | 改成 |
|---|---|---|
| `copy.py` `group_subclips_into_styles`（L1634） | 用 `style_boundaries` 把时间轴切款区间，子片段按「中点落哪个区间」归属 | **gap≤30s 聚类**（§3.1）：按子片段起止秒排序，相邻 gap≤30s 归一组，不再读 style_boundaries |
| `copy.py` `parse_style_boundaries`（L1600） | 读 `analysis_llm.json` 的 `style_boundaries` 字段 | **删除**（瘦契约后字段不存在） |
| `copy.py` `StyleGroup`（L1412） | 「款组」语义，字段 `style_index/segment_id/group_index/start/end/selling_points/subclip_indices/cross_segment` | 语义改「相邻卖点组」，字段结构**可复用**（selling_points 已是并集、start/end 已是并集区间），只改 docstring 与命名，不新增字段 |
| `copy.py` `STYLE_PROMPT_TEMPLATE`（L1344） | 「为下面这一款商品写文案」，输出 `style_index/title/description/hashtags/basis` | 「为这一组（多个卖点）写文案」，覆盖 **Top3 卖点**（§12.3），输出字段不变（`style_index` 语义=组序号） |
| `copy.py` `build_style_inputs`（L1747） | 组内全卖点 facts 全喂 | 只喂 **Top3 卖点** facts（L4）+ **L3 精简**（去 category 前缀、summary 压缩、只留 dense 区间内 fact） |
| `copy.py` `build_style_prompt`（L1859） | 款级组装 | 组级组装（喂组区间 + Top3 卖点词的并集 + 对应起止） |
| `steps/subcopy.py` `run`（L76） | 调 `parse_style_boundaries`（L123）+ `group_subclips_into_styles`（L128） | 删 `parse_style_boundaries` 调用，只调 gap 聚类；日志「款粗分组」改「相邻组聚类」 |

### 12.2 常量名纠正

§3.2 / §9 写的 `SUBCOPY_PROMPT_TEMPLATE` / `COPY_PROMPT_TEMPLATE` **实际不存在于 2.0 路径**。
2.0 款级用的模板常量 = **`STYLE_PROMPT_TEMPLATE`**（`copy.py` L1344）。以代码为准，§9 L1 的
「从模板移除组索引」指的就是 `STYLE_PROMPT_TEMPLATE` 里的 `{style_index}`（L1380）。

### 12.3 Top3 卖点口径（照此实现，不回来问）

- 组内每个「卖点词」的**权重 = 它在组内各子片段 `selling_points` 里的出现次数（跨子片段累加）**。
- 按权重降序取前 3；并列按首现时间先后；组内不足 3 个就全取。
- 组内**无任何卖点词**（dense 全空）⇒ random 兜底：从该组转写文本里抽 3 个高频名词。

### 12.4 改动顺序（防中间态）

1. **先** 改 `copy.py` + `subcopy.py`（gap 聚类，彻底不再读 `style_boundaries`）。
2. **再** 砍 `analyze.py`（§11 瘦契约，删 `style_boundaries` 输出）。

两步**同步完成**，不留「analyze 已砍但 copy 还在读 style_boundaries」的中间态
（否则 subcopy 读到空 style_boundaries ⇒ 所有子片段归一组，白跑）。

### 12.5 分批执行（先干完「不依赖限频」）

**【现在干 · 纯本地 · 零 LLM 调用】**
1. `copy.py` + `subcopy.py` 款→组重构（§12.1）+ Top3（§12.3）
2. `analyze.py` 瘦契约（§11）
3. `match.py` 删 `temperature: 0.0` + `max_tokens`→`max_completion_tokens`（§8 第 1/2 件）
4. usage 落盘 `reasoning_tokens`（§8 第 3 件）
5. L1 修缓存 + L3 facts 精简 + L4 Top3（§9；L4 与 §12.3 同源，做一次）

**【等配额 · 真跑 · 现在不跑】**
- RES-019 四档对比表（§3.4）
- 瘦契约真跑对比 dense_ranges 质量（§11.4）
- L2 分析质量真跑对比（§9 步骤 2）

### 12.6 测试红线（沿用 §11.4）

改了 `analyze.py` / `copy.py` / `subcopy.py` 契约会连带红 tests 里的旧契约断言。
**不自己改断言** —— 整理成 proposal 交 04（项目约定：03 只写实现，不碰测试）。

### 12.7 验收

1. §12.5「现在干」5 项全部完成，ruff / mypy 绿。
2. §12.5「等配额」3 项**列出清单、标注「等配额」、不执行**。
3. 分开 commit：文档归文档、代码归代码。

---

## 13. 追加指令（2026-12-12 傍晚，02 决策 —— 封面禁词：视频可讲、封面禁写）

依据：ADR-016 决策 8 + STD-005 §4.5（用户已拍板）。**纯本地改代码 + 词表迁移，零 LLM 调用。**

### 13.1 口径（先看懂再动手）

上一轮实现把「封面禁词」错当「素材禁传词」，导致讲货素材被误删（组 3 空组）。纠正：

| 词类 | 作用层 | 处理 |
|---|---|---|
| **素材禁传**（价格/售价/成本/工本/利润/销量/优惠/折扣/批发/零售价/新币/美元/欧元/元一个/源头厂家/源头工厂/工厂/厂家/供应商/货号/代发） | 素材层 | 整句剔除，不喂 LLM（spec §4.1 **隐私红线**，视频也不能讲，保留现状） |
| **封面禁词**（供应链/供货/薄利多销/爆款/卖爆/全部包掉/姆米/克重/透气率/抗菌率） | 标题层 | 素材**保留**，title 生成后校验 → `risk_flags` 告警（视频能讲，仅封面不能写） |

本质区别：素材禁传 = 隐私/合规（主播讲了供应商/价格，绝不能进任何文案）；封面禁词 =
营销调性/审核（视频里讲没问题，标题写出来 low / 触发审核）。

### 13.2 实现要求（照此改，不回来问）

1. **回退 `copy.py` `_FACT_FORBIDDEN_PATTERNS` 里误加的 6 个营销词**：`供应链` / `供货` /
   `薄利多销` / `爆款` / `卖爆` / `全部包掉`。它们不是隐私红线，视频能讲，不能整句剔除。
   保留原 spec §4.1 红线词（价格/成本/销量/供应商/工厂/厂家/代发/货号/源头厂家…）。
   ⚠️ 连带改 `_fact_is_exposable` 上方注释里的例子「自己的供应链」（L1907 附近）——换成
   仍属隐私红线的例子，并注明「供应链/爆款等营销词不在此剔除，归封面禁词」。
2. **删除 `_METRIC_FORBIDDEN_PATTERNS` 整表 + 其唯一使用点**（`select_top_selling_points`
   里 `if any(pattern in text for pattern in _METRIC_FORBIDDEN_PATTERNS)`，约 L1915）——
   卖点词层不拦裸词（姆米/克重等视频能讲）。带数字的「无源数字」由 prompt 规则 8 +
   title 层封面禁词兜底。
3. **`glossary.py` 加 `load_cover_forbidden()`**（或等价）：解析 STD-005 §4.5 的封面禁词表，
   返回词列表。⚠️ 与现有 `_parse_doc` 的「ASR 错词」解析是**不同用途**——§4.5 是禁词表
   （无「错词→正词」映射），须单独解析或给 `_parse_doc` 加参数区分，**别把 §4.5 的禁词
   当错词喂进 `correct_text`**。
4. **title 校验**：`copy.py` 在 title 生成后（dry-run 与续跑路径都覆盖）机械校验封面禁词，
   命中 → 写 `risk_flags`（**只标注不改写、不硬拦**）。范围 = 只拦 `title`，不拦 `description`。

### 13.3 边界

- **不调 LLM**：纯本地改代码 + 词表迁移，零 LLM 调用，不依赖限频。
- **不硬拦**：命中封面禁词只是告警（`risk_flags`），正常产出，交人复核。
- **测试红线**（沿用 §11.4/§12.6）：改了词表/契约会连带红 tests，**不自己改断言**，
  整理 proposal 交 04（03 只写实现不碰测试）。

### 13.4 验收

1. `_FACT_FORBIDDEN_PATTERNS` 只含 spec §4.1 隐私红线（6 个营销词已移除）。
2. `_METRIC_FORBIDDEN_PATTERNS` 已删除（含使用点）。
3. `glossary.py` 能从 STD-005 §4.5 加载封面禁词。
4. title 命中封面禁词 → `risk_flags` 告警（不硬拦、不自动改）。
5. ruff / mypy 绿；pytest 若红，整理 proposal 交 04。
6. 分开 commit：文档归文档、代码归代码。

---

## 14. 追加指令（2026-12-12 晚，02 决策 —— 配额恢复后真跑取证，**极省版**）

### 14.0 红线（先读，防再撞配额）

配额刚清零，**这次必须极省**。之前多轮撞 429 的根因是 M4+max 档极贵（单组
output 3k–8k + reasoning 3k–7.6k token）。三条铁律：

1. **从最省档起步，逐档上探，测到质量 OK 即停** —— **不铺开测所有组合**。
2. **先小样本验证、再全量** —— 每阶段先跑 1–2 段/组验证质量，OK 才全量，
   杜绝「全量跑完才发现崩」的浪费。
3. **不测已知贵的档** —— M4+max 成本已有数据（`copy_usage.json`），不用重跑。
4. **止损** —— 一旦撞 429 立即停，保留已落盘数据，回报 02，**不重试硬扛**。

### 14.1 测试数据 + 第 0 步备份

数据：`/tmp/a2b_test/sessions/real001`（真实 67 分钟场次，数据齐全）。

**第 0 步先备份（0 LLM，动手前必做）**：`segments/analysis_llm.json`（**旧契约，
dense_ranges 对比基准**）、`segments/copy.json`、`segments/copy_usage.json` ——
备份成 `*.bak-<日期>`，别覆盖。

### 14.2 两个阶段 + 依赖顺序

| 阶段 | 步骤 | LLM 调用 | 说明 |
|---|---|---|---|
| A 分析（A-2b） | `analyze` | 11 段 | 配额杀手 #1，链路基石 |
| B 文案 | `subcopy` | 16 组 | 依赖 A 的 dense_ranges |

**顺序：先 A 后 B。** A 的 dense_ranges 若与旧契约基本一致 → **复用现有
`subclips.json`** 直接进 B；若明显不同 → 重跑 `subclip`（**0 LLM**，纯本地）再进 B。

### 14.3 阶段 A：分析（瘦契约 + L2 降耗）验证

**档位上探顺序（从最省开始）**：① `MiniMax-M3.1-Flash` + `reasoning_effort=low`
→ 崩则 ② `MiniMax-M4` + `low` → 还崩则 ③ `MiniMax-M4` + `medium`。

**执行（先验证后全量）**：
1. 选 **1 段**（dense 区间数最多、卖点词最丰富的段）跑当前档，对比旧契约该段的
   `dense_ranges`（区间数 / 起止 / `selling_points`）。
2. 机械初判（两项都满足 = 通过）：
   - **区间数偏差 ≤ ±20%**（不允许「dense 区间整段消失」）；
   - **卖点词一致率 ≥ 80%**（新旧 selling_points 交集 / 旧并集）。
3. 通过 → 定档，跑完剩余 10 段（**用同一档，全量 11 段**）。
4. 不通过 → **升一档**，重跑**那同一段**验证，不重复全量。

⚠️ effort 降低带来的**轻微差异**（个别卖点词取舍）可接受；「区间消失 / 卖点词大面积
丢失」才判崩。**最终定档结论交 02（人）看对比数据确认**，03 只出数据 + 机械初判。

### 14.4 阶段 B：文案（RES-019）验证

**档位上探**：① `MiniMax-M3.1-Flash` + `low` → 崩则 ② `MiniMax-M4` + `low`。

**执行（先验证后全量）**：
1. 选 **2 组**（卖点最多的组）跑当前档，看成本（`completion_tokens` /
   `reasoning_tokens`）+ 文案质量（title 是否覆盖 top 卖点、有无幻觉）。
2. 质量 OK → 定档，跑完剩余 14 组（**同一档，全量 16 组**）。
3. 崩 → 升档重试那 2 组。

⚠️ `max_tokens` 测试期间先用 8000（**不截断**），拿到真实 output 量后，再定
「不截断的最小值」—— 若某档 `finish_reason=length`，说明截断了，**调大重跑该档，
不当结论**。

### 14.5 对比表（RES-019 数据，交 02 写结论）

| 阶段 | 档 | model | effort | 调用 | input | output | reasoning | 质量 |
|---|---|---|---|---|---|---|---|---|
| 分析 | 基准（旧契约，已跑） | M4 | max | 11 | — | — | — | 基准 |
| 分析 | 瘦契约+降耗 | 实测 | 实测 | 11 | 实测 | 实测 | 实测 | 对比 |
| 文案 | 基线（已跑 8 组） | M4 | max | 8 | — | — | — | 参考 |
| 文案 | 降耗 | 实测 | 实测 | 16 | 实测 | 实测 | 实测 | 对比 |

### 14.6 验收

1. 第 0 步备份完成（旧 analysis_llm.json 等未覆盖）。
2. 每档独立落盘 usage（model / effort / calls / totals 齐全）。
3. 阶段 A 的 dense_ranges 对比数据（区间数偏差 + 卖点词一致率）。
4. 阶段 B 的文案成本 + 质量结论。
5. **全程未撞 429**；若撞，停 + 保留数据 + 回报，不硬扛。

---

## 15. 追加指令（2026-12-12 晚，02 决策 —— A 判据砍单条 + Flash+low 定档 + 端到端验证）

依据：RES-020 §7（用户已拍板）。**A 判据已重新定义，A/B 都定 Flash+low，端到端重跑一次看总 token + 总耗时。**

### 15.1 决策背景（02 已定，不用回来问）

- A 阶段判据 = **真幻觉率 ≤5%**（**单条**，废弃 §14.3「区间数 ±20% + 一致率 ≥80%」）。
- A、B 都定档 `MiniMax-M3.1-Flash` + `reasoning_effort=low`。
- 目标 = 端到端验证全链路（A→subclip→B），产出**总 token + 总耗时**，对比旧 M4+max 链路基线。

### 15.2 执行顺序（三阶段串行，A → subclip → B）

1. **阶段 A**：`analyze` 全量 **11 段**，Flash+low。
   判据 = **全 11 段整体真幻觉率 ≤5%**。
   「真幻觉」定义沿用 RES-020 §3.5 核验法：卖点词字面不在 ASR 原文、**且**非 ASR 同音纠正、
   **且**非 STD-005 术语表正词。口径 = 总真幻觉词数 ÷ 总卖点词数（**非段级**）。
   ⚠️ 探针里段 2 幻觉率 15.4%，全量时逐条核对——是真幻觉还是 ASR 纠正；整体 ≤5% 即通过定档。
2. **subclip**：**0 LLM**，用新 dense_ranges 重切 `subclips.json`。
3. **阶段 B**：`subcopy` Flash+low，全量（**组数按新 subclips 重聚，不预设 16**）。记录实际组数 + 成本。

### 15.3 数据记录（写 RES-021）

- 端到端总 token（A + B）+ 总耗时。
- 对比旧链路基线（M4+max：分析 11 段 + 文案 31 组，数据取 RES-020 §4）。
- 逐阶段 usage（model / effort / calls / totals 齐全），落盘可复核。

### 15.4 红线

- 撞 429 **立即停**，保留已落盘数据，回报 02，**不重试硬扛**。
- **零修改生产代码**（隔离配置跑）；数据 OK 后再改 `config.toml`（改 config 属执行，可做，但**单列 commit**）。

### 15.5 验收

1. A 全量 11 段跑完，**整体真幻觉率落盘**（≤5% = 通过）。
2. subclip 重切完成（0 LLM）。
3. B 全量跑完，**实际组数 + 成本**落盘。
4. **RES-021 端到端对比表**（总 token + 总耗时 vs 旧基线）。

---

## 16. 追加指令（2026-12-12 晚，02 决策 —— gap 阈值校准，恢复「多卖点」）

依据：RES-021 §8（用户已拍板）。**不回退瘦契约，改用放宽 gap 阈值把碎组合回来。**

### 16.1 背景

RES-021 发现 dense 覆盖 −34.5% ⇒ 子片段 41→39、组 16→20（每条更碎）。
根因 = 瘦契约（非 Flash+low，RES-020 §2.4 已证：同 Flash+low 旧契约段 5 区间 +0%、新契约 −50%）。
**不回退瘦契约**（幻觉率 26%→0% 是硬收益），改用**放宽 `group_gap_seconds`**。

### 16.2 数据依据（02 已算，gap 分布）

当前 39 子片段 gap：**中位 31.7s**（旧基线 17.3s）、均值 47.7s；
桶分布 `0-10s=8 / 10-30s=11 / 30-45s=2 / 45-60s=6 / 60-120s=7 / >120s=4`。
⇒ `group_gap_seconds=30` 卡在中位附近偏紧，是「组 20 个、每条更碎」的直接原因。

### 16.3 执行（dry-run 0 LLM 算曲线，**不调 LLM、不落盘**）

1. 用 `run_step.py subcopy --dry-run`（或等价），对 `group_gap_seconds` =
   **30（基准）/ 40 / 45 / 50 / 60** 五个值，各跑一次组聚类。
2. 每个值报：**组数**、**每组子片段数**（min/中位/max）、**每组卖点词数**（min/中位/max）。
3. 只报组聚类结果，**不调 LLM、不落盘**。

### 16.4 阈值怎么定（交 02/人，03 不自己拍板）

- 目标：组数从 20 收敛到 **~14-16**，每组能凑满 Top3（卖点词数 ≥3）。
- 03 只出曲线数据 + 机械初判（「哪个值让组数落到 14-16 且每组卖点词 ≥3」），
  **最终阈值交 02（人）定**。

### 16.5 定后重跑 B

阈值定后，用新值重跑一次 `subcopy`（Flash+low，全量），验证 Top3 覆盖 + 质量，
更新 RES-021 §4.3 的组数对比（20 组 → 新组数）。

---

## 17. 追加指令（2026-12-12 晚，02 拍板 —— gap=50 + 孤组丢弃+标注）

依据：RES-022 §7/§8（用户 2026-12-12 22:43 拍板）。

### 17.1 定案

- `group_gap_seconds = 50`（**否决 54.5**——它是对单场跳变点的 0.5s 过拟合，证据里
  `gap=55` 结果完全一样，换场即失效；50 是稳健整档）。
- 孤组（卖点并集 `< 3`）**丢弃成片 + 卖点词标注进 gate 报告**（**不静默丢**）。

### 17.2 改动清单（先做，纯本地 0 LLM）

1. `config.toml` L441 `group_gap_seconds = 30.0` → `50.0`。
2. `copy.py` `group_subclips_into_adjacent_groups` 默认 `gap_seconds=30.0` → `50.0`
   （与 config 保持一致）。
3. `subcopy.py` `run()`：在 `group_subclips_into_adjacent_groups`（约 L126）之后、
   `build_style_inputs`（约 L144）之前，加**孤组过滤**：
   - 判据：`len(group.selling_points) < 3`（**用并集数判定，不依赖 select_top 的兜底抽词**）；
   - 动作：孤组**不进入** `build_style_inputs`（不产出文案 / 不产出成片）；
   - 标注：收集每个孤组的 `{style_index, start, end, selling_points}`，落盘进一个
     **gate 可见的产物**（`copy.json` 加 `orphan_groups` 字段，或单独 `orphan_groups.json`
     —— 落点由你定，但必须**随产出一起落盘、gate 人工复核可见**，不静默丢）。

### 17.3 重跑验证（改完再跑，Flash+low 全量）

1. 重跑 `subcopy`（Flash+low 全量）。
2. 预期：**20 组 → 15 组产出**（gap=50 时 16 组 − 1 孤组）。
3. 验证：每组 Top3 全覆盖（≥3）、孤组清单含「衣服是衬人的」、token/耗时落盘。
4. 更新 RES-021 §4.3 组数对比（20 → 15）。

### 17.4 测试

- 孤组丢弃是**新增逻辑**，需补测 → 整理成 proposal 交 04，**不自己改测试断言**。
- 更新 `handoff-04-phase2-text-tests.md` 补测清单。

### 17.5 红线

- 改代码部分 **0 LLM**；重跑才调 LLM（~15 组 Flash+low，量级安全）。
- 撞 429 立即停、回报 02、**不硬扛**。
- 分开 commit：代码归代码、文档归文档。

---

## 18. 出片 A/B 对比测试（2026-12-12 晚，02 设计，用户要「做一组对比、效果我来评」）

依据：[ADR-028 修订](../../docs/adr/028-collection-assembly-semantics.md)（组内 Top3×15s 拼接
允许）+ [ADR-035 转正](../../docs/adr/035-subclip-splitting-and-dense-verdict.md)（15s 精剪方向
已定、位置待测）。RES-004 已知：`smartedit` quick-cut **只减 19%**、**无 prompt 无
target-duration 参数**（契约字段仅 videoFile/templateMaterialId/enableQuickCut/lang/detach）。

### 18.1 目标

回答一个问题：**「每个卖点 15s 精剪」在本地做（ffmpeg 滑窗）还是交给开拍做？**
两条各出一条成片，用户肉眼评效果。

### 18.2 前置：写本地「15s 精剪 + concat」原语（0 豆、0 LLM、纯本地）

在续切（subclip）之上新增两个纯本地能力，落原语层（`src/liveclip/`）：

1. **15s 滑窗精剪**：对每个 Top3 卖点，在它命中的子片段区间内滑 15s 窗口，取
   「窗口内命中该卖点词（对照 ASR transcript 句文本）的句子数最多」的窗口，起止
   **吸附句边界**（复用 `snap_to_sentence_boundaries`）。软上限 30s（不足 15s 时取
   能取到的最大窗口，不硬凑）。
2. **concat**：把 3 个 15s 片段按时间顺序拼接成 ~45s 素材（ffmpeg concat，几行）。
   复用 `cut_range` 切每个片段。

口径：Top3 卖点复用 `copy.py` 的 `select_top_selling_points`（权重=卖点词跨子片段
出现次数，降序取 3，不足全取，空 random 兜底）。**不要自己改 Top3 口径**。

### 18.3 测试对象（02 选定，不要换）

**组 2**（`copy.json` 的 `style_index=2`，551.37–645.21s，94s，3 个子片段 sub2/3/4，
12 个卖点词）。选它的理由：时长适中（不是 335s 极端组、也不是 39s 过短组），且含
3 个子片段——能体现「多卖点拼接」的价值。

### 18.4 两条对比（各 8 豆，共 16 豆，顺序提交不并发）

| 方案 | 输入构造 | 开拍 |
|---|---|---|
| **A 本地精剪** | 组 2 内 Top3 卖点 × 15s 滑窗精剪 + concat → ~45s 素材 | `smartedit --enable-quick-cut 1` |
| **B 开拍整组** | 原始回放**直切 [551.37, 645.21]**（94s，含 sub3→sub4 间 22s gap，**不精剪不 concat**） | `smartedit --enable-quick-cut 1` |

方案 B 就是「完全不做本地精剪」的形态——用来暴露 quick-cut 不筛闲聊、不聚焦卖点。
两条都用**随机模板**（不传 `--template-material-id`，对齐用户 2026-12-08 定）。

### 18.5 产出（供用户肉眼评）

1. 两条成片 mp4（A / B 各一），落 `/tmp/a2b_出片对比/` 或你定，**路径写清楚回报**。
2. 每条：输入时长 → 输出时长、体积、抽 3 帧（起/中/尾）拼图。
3. 一条对比表：A vs B 的时长压缩比、是否聚焦 Top3 卖点、是否含闲聊。

### 18.6 红线

1. **先 `--validate-only` 预检，再真提交**（smartedit 扣 8 豆不可退）。
2. **顺序提交不并发**，单条失败立即停（别让第二条白扣）。
3. **撞 HTTP 504** 先 `kaipai history` 查会话状态，**不重发**（可能已扣费）。
4. **零 LLM 调用**（本测试不碰 MiniMax，只碰开拍 smartedit + 本地 ffmpeg）。
5. 测试是取证性质，**不落生产代码**（精剪/concat 原语可落，但 A/B 跑脚本放临时目录）。
6. 分开 commit：原语归原语、探针脚本不进仓库（或进 `scripts/` 前先问 02）。

---

## 19. 追加指令（2026-12-13 凌晨，02 拍板 —— 卖点多维化 + Top3 按 dense 去重）

依据：ADR-016 决策 2 修订 + RES-023 §3.4（用户 2026-12-13 00:26 拍板）。

### 19.1 定案（三个口径）

1. **`selling_points` 多维化**：A-2b 的卖点词从「只标面料/工艺」扩到
   「面料/做工/版型/上身效果/功能/搭配」六维。
2. **Top3 口径从「词频降序」改「按 dense 区间去重」**：每个 dense 区间最多贡献 1 个
   卖点词（取该区间词频最高），避免高频面料词霸占 Top3。
3. **「泛泛的话不算卖点」边界反转**：纯 filler（好看/不错/可以）不算；
   **有具体指向的（显瘦/显白/配包臀裙/荷叶边领子）算**。

### 19.2 改动清单（纯本地 0 LLM、0 豆）

1. `analyze.py` 的 `ANALYZE_PROMPT_TEMPLATE`（约 L306-308）`selling_points` 字段说明
   改成多维引导：

   ```
   - `selling_points` = 这段里主播讲的**具体卖点词/短语**，照抄主播原话，不要自己发挥。
   - 卖点**不止面料/工艺**，以下维度出现就标（⚠️ 不要只标面料一类）：
     面料材质（四锦角踝、真丝、欧根纱）／做工细节（荷叶边领子、珠珠、手工盘扣）／
     版型（收腰、A字）／上身效果（显瘦、优雅、显高）／功能（透气、耐穿）／
     搭配（配裙子、包臀裙、好搭）
   - 「好看」「不错」这种没信息的词不算；有具体指向的（显瘦、配包臀裙）算。
   - 讲的是价格 / 成本 / 供应商 / 售后 ⇒ 不是卖点。
   ```

2. `copy.py` `select_top_selling_points`（约 L2065）Top3 口径改「按 dense 去重」：
   - 现有 `locations`（L2112-2121）已经算出每个词命中的 dense 并集起止。
   - 在 `ranked`（词频降序）遍历时，**维护已选词占用的 dense 区间集合**：
     若当前词的 dense 位置与任一已选词**重叠** ⇒ 跳过（同 dense，只留词频高的）；
     不重叠 ⇒ 入选。取满 `top_n` 或 `ranked` 耗尽为止。
   - **宁缺毋滥**：去重后不足 `top_n` 就取不足的数（组只有一个 dense ⇒ Top3 退化 Top1，
     合理，主播这段只讲一个主题）。**不要用同 dense 的词补足**。

### 19.3 验证（用户定：不开拍，只看文字侧前半段效果）

**最小闭环**（只花 A-2b Flash+low，subcopy 文案 LLM 不跑）：

1. 重跑 `analyze`（11 段 Flash+low，~2.9 万 token）。
2. 重跑 `subclip`（0 LLM，用新 dense_ranges 重切）。
3. **只算 Top3**（0 LLM）—— 用探针脚本直接调 `select_top_selling_points`，
   对每组报 Top3 词 + 各自命中的 dense 区间，**不跑 `subcopy` 文案生成**。
4. 报三点（文字侧即可判）：
   - A-2b 的 `selling_points` 是否多维（出现「荷叶边领子/配裙子/显瘦」这类，而非清一色面料词）；
   - 组 2 的 Top3 是否从「顶配料子/四锦角踝/四锦绞罗」（三面料）变成跨维（面料+做工+搭配）；
   - Top3 是否含「包臀裙/爆款裙子」这类**换款词**（决定换款段进不进成片）。

### 19.4 红线

1. **0 豆**（不调开拍 smartedit）。
2. 撞 429 立即停、回报 02、不硬扛。
3. 改了 Top3 口径是**行为变化**，需补测 → 整理 proposal 交 04，**不自己改测试断言**。
4. 分开 commit：代码归代码、文档归文档。

---

## 20. 追加指令（2026-12-13 凌晨，02 拍板 —— dense 切细到「话题单元」）

依据：ADR-016 决策 2 修订（Top3 退场）+ ADR-035「成片形态升级 + dense 语义修订」。
用户口径：「内容多 + 节奏紧 + 别 oversize」。

### 20.1 定案

1. **dense 语义升级**：`dense_ranges` 从「卖点密集区间」改为「**一个 dense = 一个话题单元**」
   （一个信息点），不许十几个话题挤一个 dense。
2. **成片形态 = 话题单元 × 硬切拼接 + 时长闸门**（Top3 退场）—— 本轮**只验证第 1 点
   （dense 能否切细）**，剪辑侧（硬切拼接/去气口/时长闸门）**下一轮再做**。

### 20.2 改动（纯本地 1 处，改 prompt 文案）

`analyze.py` 的 `ANALYZE_PROMPT_TEMPLATE`，`dense_ranges` 字段说明从「口播在有效讲卖点的区间」
改为「口播在讲**一个话题/卖点维度**的区间」：

```
`dense_ranges`：本段内口播在有效讲卖点的区间（相对秒）。
- **一个 dense 只覆盖一个话题/卖点维度**（如「讲面料」是一段、「讲做工」是另一段、
  「讲搭配」又是另一段），**不要**把连续十几个话题挤进同一个 dense。
- 主播话题切换处就是 dense 的边界 —— 一段讲货话术可以拆成多个 dense，
  每个 dense 一个话题、配它自己的 `selling_points`。
- 判据：若一个区间里 `selling_points` 超过 3-4 个词 ⇒ 说明话题切得不够细，继续拆。
```

### 20.3 验证（只重跑 analyze，0 豆、0 文案 LLM、0 subclip）

1. 重跑 `analyze`（11 段 Flash+low，~3 万 token）。
2. **只报 dense 粒度数据**（不跑 subclip、不跑 subcopy）：
   - dense 总数（旧基线 60，预期涨到 100+）；
   - 平均每 dense 的 `selling_points` 词数（旧基线 ~5，预期降到 1-2）；
   - 每 dense 词数分布（1 / 2 / 3 / 4+ 各多少个）；
   - **组 2 专项**：原 sub4（551.4-616.2s，塞 14 词）是否被拆成多个话题单元，各是什么话题。
3. 真幻觉率复核（判据 ≤5%，沿用 RES-024 口径）。

### 20.4 判据（dense 切细是否达标）

- ✅ 达标：dense 数 ≥ 80、平均每 dense 词数 ≤ 2、组 2 的 14 词 dense 被拆成 ≥4 个单元。
- ⚠️ 部分达标：dense 数涨了但平均词数还在 3+，或组 2 没拆开 —— 回报 02 看数据再定。
- ❌ 不达标：dense 数没涨、还是一个大 dense 塞十几个词 —— 回报 02，不硬调。

### 20.5 红线

1. **0 豆**、**0 文案 LLM**、**0 subclip** —— 本轮只重跑 analyze + 算 dense 粒度。
2. 撞 429 立即停、回报 02、不硬扛。
3. 改 prompt 是**行为变化**，但只动 prompt 文案、不动代码逻辑 —— 无需补测；
   若顺手改了代码结构才需补测 proposal 交 04。
4. 分开 commit：代码归代码、文档归文档。

---

## 21. 追加指令（2026-12-13 01:03，02 拍板 —— dense 判据修正，RES-025 §8）

依据：RES-025 §8（用户 2026-12-13 01:03 拍板「成立，继续推进」）。

### 21.1 唯一改动：修正 prompt 里自相矛盾的词数判据（纯本地 1 处、0 LLM 0 豆）

`analyze.py` 的 `ANALYZE_PROMPT_TEMPLATE` 里，`dense_ranges` 字段说明的这句：

> `- 判据：若一个区间里 selling_points 超过 3-4 个词 ⇒ 说明话题切得不够细，继续拆。`

**删掉**，换成：

> `- 判据：一个 dense 只讲一个维度（面料/做工/版型/上身/功能/搭配其一），同一维度下可以有多个近义卖点词（如「顶配料子/四锦角踝/镂空/四锦绞罗」都是面料），不因词多而拆。`

**为什么**：RES-025 实测「词数 > 3-4 就拆」与「一个 dense 一个话题」自相矛盾——模型执行的是后者（话题切对了），却被词数判据「罚」（平均词数 3.08 未过 ≤2）。词数是过程变量，不该进 prompt 当规则。

### 21.2 不改 / 不重跑

1. **只改这一句 prompt 文案**，不动代码逻辑 ⇒ 无需补测。
2. **不重跑 analyze**——切细方向已由 RES-025 验证成立，删词数判据不改变「切细」方向（只是去掉一条自相矛盾的罚则），无需再花 3.5 万 token 复验。
3. **剪辑侧（硬切拼接/去气口/时长闸门/<5s 合并）是 02 方案、下一轮**，本轮**不碰**。

### 21.3 红线

1. 0 LLM、0 豆、0 重跑。
2. 分开 commit（代码归代码）。
