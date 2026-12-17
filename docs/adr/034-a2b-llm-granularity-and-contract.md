# ADR-034 — A-2b LLM 理解的调用粒度与输出契约

**状态**：accepted
**日期**：2026-12-11
**关联**：spec §9.3 A-2、§9.4（LLM 只看画面+音频）、[ADR-025](025-merge-semantics-speech-vs-frame.md)（合并语义）、[ADR-019](019-chat-analysis-channel-and-failure-semantics.md) 决策 2、[ADR-007](007-llm-sku-matching.md)（款匹配）、plan §6.2 / §3.3.2

## 背景

A-2a 已交付 `segments/transcript.json`（句级转写 + 词表层校正）。A-2b 接手，要把「转写 + A-1 帧信号」合并成「分段 / 款边界 / 卖点密集」+「这段值不值得继续」。

但 ADR-025 只定了「分层接棒、口播主线、帧信号字段化、卖点密集两层」的大方向，**没定两个实现级问题**：

1. **LLM 怎么调** —— 整场一次喂全场转写，还是逐段（每个粗切段）一次？
2. **输出长什么样** —— A-2b 的落盘契约（下游 A-3 切入点 / 阶段 3 合集都要消费它）。

## 决策

1. **逐段调 LLM**：每个粗切段（A-1 存活段）一次调用，**不整场调**。
2. **输入 = 段转写 + 帧信号字段**：`text_corrected`（该段的句子列表）+ A-1 的 `signals`（运动量 / 静止占比 / 低信息占比 / 段时长 / 款重叠，**确定性字段，LLM 只消费不重算**）。
3. **输出契约**（每段一个对象，落 `segments/analysis_llm.json`）：

   > ⚠️ **文件名是 `analysis_llm.json`，不是 `analysis.json`** ——
   > 1.0 的 `merge_chat_analysis.py` 已占用 `segments/analysis.json`
   > （`resegment_by_styles.py` 消费它）。同名 ⇒ analyze 的产出会被 merge 覆盖、白跑。
   > 两个通道并存期靠**文件名区分**；A-3 续切做完、验证达标后两条通道合并，
   > 那时再考虑是否收敛命名。

   | 字段 | 含义 |
   |---|---|
   | `segment_id` | 粗切段 id |
   | `verdict` | `keep` / `drop`（这段值不值得继续） |
   | `verdict_reason` | 一句话理由 |
   | `speech_good` | 讲得好（口播主线判定） |
   | `visual_trigger` | 展示得好（视觉触发：画面在动但口播稀疏，ADR-025 决策 2） |
   | `sub_segments[]` | 段内续切（可选，粗切段内多语义单元），`start/end/label` |
   | `style_boundaries[]` | 段内换款候选时间点（相对段起点秒，**只标不确认**） |
   | `dense_ranges[]` | 卖点密集区间（精层，LLM 判「这段口播在有效讲卖点」），`start/end/selling_points[]` |

4. **款号不进 LLM**：`style_boundaries` 只标「这里疑似换款」，**款号归属仍走 `match.py` 飞书图库**（ADR-007），A-2b 不产出款号。

## 备选与否决理由

| 方案 | 否决理由 |
|---|---|
| **整场一次喂全场转写** | 全场 2h 转写 2–3 万字，单次 token 大、成本不可控（Q40 已证「不喂整段视频」，同逻辑下也不喂全场文本）；失败影响全场；跨段款边界收益低——A-1 的 gap 检测已按静止切段，段边界大概率=款边界，跨段换款是低概率场景 |
| **卖点密集只做词命中（不上 LLM）** | ADR-025 决策 4 已否：「很显白」是卖点、「今天天气不错」不是，词命中分不清 |

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| 跨段款边界会漏 | 逐段调看不到相邻段，一个款被切进两段时，段内「换款」识别不到 | 依赖「段边界 = 款边界」隐含覆盖（gap 检测按静止切，静止多对应换款停顿）；阶段 3 首跑统计「连续讲多款的区间频率」验证（ADR-028 已留此判据） |
| LLM 自由生成输出 schema 不稳 | JSON 可能带前后缀/漏字段 | prompt 强约束 JSON + 复用 `match.py` 的 `_extract_json` / `parse_match_response` 容错；`max_retry` 复用 `copy.py` 的 1 次重试语义 |

## 最可能错的地方

1. **「讲得好」过度依赖口播，漏掉纯展示段**（ADR-025 已预警）—— `visual_trigger` 独立于口播触发，画面运动量高的段不因口播稀疏被 `drop`。
2. **把「卖点转换」误判成「换款」**—— `style_boundaries` 是「换款候选」不是「换款确认」，最终归属靠 `match.py` 的款号，误标只影响候选数、不污染款号。
3. **帧信号字段名没对齐 prescreen 实际落盘**—— 拆 03 时要求**先读 `prescreen.py` 的 `signals` 实际键名**再写 prompt，不许凭文档臆想字段。

## 验证方式

拿真实回放跑 A-2b，人工复核三点：「讲得好/展示得好」判定准不准、`style_boundaries` 是否落在真换款处、`dense_ranges` 是否落在真卖点密集处（与 ADR-025 验证方式一致）。

## 不在本 ADR 范围内

- **分段/款边界/卖点密集的具体判定规则与阈值**：03 实现，实测调参（ADR-025 结尾已划出）。
- **A-3 切入点选择**：消费本契约的 `dense_ranges`，见 ADR-026。
- **视觉触发命中后「按需看画面」具体调谁**（开拍 chat / LLM 多模态 / 人工）：ADR-025 划出的下游分支，A-2 实测后再定。

---

## 瘦契约修订（2026-12-12，用户已接受）

> ⚠️ 本区块**覆盖上文决策 3 的 7 字段输出契约**。

### 背景

A-2b 每次调用输出 7 字段，下游**只消费 `dense_ranges` 1 个**：

- `subclip.py` / `entrypoint.py` 只读 `dense_ranges`（代码注释明写「不消费 verdict」）。
- RES-014 已证：`verdict` 段级零区分度（11/11 全 keep）、`speech_good` 段级零区分度（11/11 全 true）、`sub_segments` 是「给人看的语义切分」非「给机器筛的」。
- `style_boundaries` 已证幻影（ADR-016 中间态修订）；成片单位已改「相邻卖点组」（gap 聚类），不依赖它。

⇒ 6 字段既**不消费**、又**已证无区分度**，白烧 output + reasoning token。

### 决策：输出契约 7 → 1 字段

只保留 `dense_ranges`（含 `selling_points`）。砍掉 `verdict` / `verdict_reason` / `speech_good` / `visual_trigger` / `sub_segments` / `style_boundaries`。

### 连带：帧信号输入一并砍

`visual_trigger` 没了 ⇒ 喂给 LLM 的「画面物理信号」（`signals` 6 行）只服务一个不再输出的字段，而「口播讲卖点」判定与画面信号正交 ⇒ `build_prompt` 删「画面物理信号」段落。

### 推翻

ADR-035 决策 3「verdict 字段保留（analyze.py 不改 prompt、不改契约）」**作废** —— 瘦契约明确改 analyze.py 的 prompt 与契约。「dense 空 ⟺ drop」等价关系不变（续切仍只读 dense_ranges）。

### 损失

`visual_trigger` 的「纯展示型切片」（口播稀疏但画面动）方向**放弃** —— 当前本就不消费（成片单位 = 卖点组，无卖点词不进组）；将来要纯展示切片，单独加轻量判断。

### 验证

瘦契约省多少 output / reasoning token，待 RES-019 对比表补一档「瘦契约 × effort × 模型」真跑确认（等配额恢复）。
