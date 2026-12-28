# STD-013 — gold 标注操作手册（benchmark 四层人审真值）

**状态**：accepted（2026-12-28）
**日期**：2026-12-28
**用途**：给「标 gold」这个唯一的人工作业一份可照着做的操作手册——四层判什么、怎么判、CLI 怎么跑、标完怎么用。
**依据**：用户 2026-12-27 拍板「2.3 交付标准升级 = gold 建设完成 + 作为门禁用起来」，愿花 1–2 天标注、数据不够可扩、反例不足可构造。
**关联**：[ADR-051](../adr/051-benchmark-evaluation-system.md)（benchmark 体系）｜ [ADR-054](../adr/054-gold-layering-and-gating.md)（四层分层 + 门禁 warning，本手册的执行细则）｜ [STD-010](010-carrier-independence.md)（CLI 为唯一真源，强制）

---

## 0. 一句话

> **gold 是评测的「标准答案」，人审是唯一真值，AI 只可预标。** 分层轴是「修改点」不是「产物」：改打分标 L1、改词库标 L3、改文案标 L2、改 trim15 标 L4。日常回归只需标改动对应的一层。

---

## 1. 四层判什么、怎么判

| 层 | 锚定修改点 | 输入产物 | 判据（人话） |
|---|---|---|---|
| **L1 选片** | scoring 打分 / match 阈值 / 聚类参数 / 15s 地板 | `scoring/quality_score.json` | 这个候选组**该不该选进成片**：keep=选、drop=不选；tier 分「推荐 / 可用 / 不要」 |
| **L3 词库** | STD-005 词表 / ASR 映射 | `scoring/unmatched_words.json` | 这个词**该不该收进词库**：收=有效卖点词/正词，不收=噪声/无价值；ASR 转写错 → `asr_wrong=y` 并填正确写法 |
| **L2 表达** | copy prompt / 句式 | `copy.json` | 标题/描述/卖点文案**可不可用**：可用=直接发，需改=改改能用，不可用=不能用；issues 标问题类型 |
| **L4 精剪对错** | trim15 滑窗 / 拼接 / 地板 | `trimmed/*.mp4` | 看片判**剪得对不对**：卖点句完整、无闲聊残留、无别款混入、无重叠拼接；整片判对/错 |

> **风格相关的「好坏」（钩子强度/节奏/密集度/逻辑连贯）不人标**——那类会随风格漂移，交给 `run` 传 `style` 用 LLM 按风格 rubric 打分（ADR-054 决策 2）。人只标「对错」，一套测所有风格。

### 1.1 标注素材选取逻辑（全量口径 + 上游边界，固化）

每层标注 = 该层**输入产物的全量**，不抽样、不挑高分、不跳低分：

| 层 | 全量口径 | 要点 |
|---|---|---|
| L1 | `scoring/quality_score.json` 的 `scores[]` 全部组 | 含低分组——低分≠该丢，正是要人独立判的 |
| L3 | `scoring/unmatched_words.json` 全部词 | 含噪声词——收=信号、不收=噪声 |
| L2 | `copy.json` 全部条 | — |
| L4 | `trimmed/` 全部成片 + 构造反例 | 反例只作负样本，不混统计 |

**已知边界（上游丢弃，不补标）**：L1 覆盖的是 scoring 输入，**不含** scoring 上游已丢弃的候选——prescreen 预筛的「分辨率/低信息量」段、segment 聚类的 orphan 组（卖点词并集 < 3）。这些是 AI 在人标注之前就丢掉的料，属「上游误杀」风险，无法靠当前 gold 覆盖。

**决策（用户 2026-12-28 拍板）**：不为单场补标上游丢弃，靠**扩场次**稀释该偏置——场次一多，单场的 orphan/预筛误杀影响被摊平。快手素材即为此扩（见附录）。若未来要根治上游误杀，另立 ADR 单独评估（那时才是「补标 orphan/预筛段」的时机）。

---

## 2. 前置：清占位数据（仅首次，之后跳过）

03 走查 CLI 时留下过 `smoke-placeholder` / `csv` 占位行。不清会导致 `label` 跳过这些 key、真标缺块。占位数据**无真值价值，删了重新标，零风险**：

```bash
rm data/benchmark/v1/gold/7716544547778398996/L1.json \
   data/benchmark/v1/gold/7716544547778398996/L3.json \
   data/benchmark/v1/gold/7719888801599179541/L1.json \
   data/benchmark/v1/gold/7719888801599179541/L3.json
```

（L2 / L4 尚未有文件，不用管。若以后已有真值 gold，**不要**再走这步。）

---

## 3. 操作流程（全 CLI，载体无关）

统一入口 `scripts/benchmark.py`，`label` 子命令支持交互式与 CSV 批量两条通道：

```bash
# 交互式（逐条终端填，可 Ctrl+C 中断，已标的跳过续标）
uv run python scripts/benchmark.py label --layer <L1|L3|L2|L4> --session <id> --annotator vincent

# CSV 批量（导出 → Excel 填 → 导回，适合量大；与交互式互斥）
uv run python scripts/benchmark.py label --layer <层> --session <id> --export-csv /tmp/<层>.csv
uv run python scripts/benchmark.py label --layer <层> --session <id> --import-csv /tmp/<层>.csv
```

### 3.1 L3 词库 — 走 CSV（212 词命令行逐条会劝退）

CSV 列 = `word, count, decision, correct_word, asr_wrong`。`word/count` 是只读参考，**只填后面三列**：`decision∈收/不收`、`correct_word`（仅 `收` 且词面有误时填正确写法，无则空）、`asr_wrong∈y/n`。首行 `#` 注释已写枚举取值。

### 3.2 L1 选片 — 交互式或 CSV（64 组，看摘要快判，不看视频）

每组回显 `final_score / verdict / duration / group_range / strong_hits / transcript / video_description`。其中 `strong_hits`=ASR 命中的强卖点词（这组口播讲了啥），`transcript`=完整 ASR 口播原句（`scoring/group_transcripts.json`，不依赖词库匹配、最原始），`video_description`=画面描述（画面里是啥衣服，`scoring/group_descriptions.json`，由 `scripts/describe_groups.py` 补全）。三路对照可独立判断，不用看视频。填 `keep∈keep/drop` + `tier∈推荐/可用/不要`。`keep=drop` 时 `tier` 默认「不要」。交互式按键：`1/2/3`=保留·推荐/可用/不要、`d`=丢弃、`s`=跳过、`q`=退出。

**L1 判据细则**（用户 2026-12-28 同步的实操口径，下刀时按此判）：

| 情形 | 判 |
|---|---|
| 一个片段讲了好几个款，或只有开头/结尾、无实质主体 | `3`（保留·不要）或 `d`（丢弃） |
| 片段太短、无内容 | `d` |
| 无关键词命中、但有实质内容 | `1`/`2`（保留）—— 属词库补词方向，记入 L3 优化 |
| 讲工艺/文化/日常，观众可能愿意看 | `1`/`2` |
| 闲聊多 / 跟观众打招呼 / 东南亚市场闲聊 | `3` 或 `d` |

> 核心一条：**判内容质量，不判分数**。`final_score` 是 AI 打的，gold 正是要校验它打得对不对；分数高 ≠ 该 keep（闲聊/多款混讲也可能高分），分数低 ≠ 该 drop（无关键词但有内容该保留）。

### 3.3 L2 表达 — 交互式或 CSV（22 条，看文本）

每条回显标题/描述/卖点/话题，填 `title_usable / desc_usable / selling_usable ∈ 可用/需改/不可用` + `issues`（逗号分隔，取值见 §4）。

**L2 判据细则**（用户 2026-12-28 同步的实操口径）：

| 情形 | 判 |
|---|---|
| 文案平淡，只泛泛说「好」没说为何好（如只说「面料好」） | `需改` + `卖点不成立` |
| 看文字觉得 selling 不打动人、抓不住想下单的点 | `需改` |
| 标题/描述前后句无逻辑，只是堆在一起，读着别扭 | `需改` + `逻辑性` |

> 核心一条：**对照 selling 列（主播原话）判「文案有没有忠实、具体地转述卖点」**。忠实且具体 → 可用；方向对但平淡/泛泛/错字 → 需改；编造/曲解 → 不可用。错字（正券→正绢、法袖→法绣、高织棉→高支棉）单独扫一遍标 `错字`。

### 3.4 L4 精剪 — 交互式看片（5 项，必须看视频）

label 会打印成片路径（`trimmed/groupNN_精剪.mp4` 与反例 `trimmed/_negative/*.mp4`），用播放器打开看，填 `selling_complete∈完整/部分/缺失`、`no_chitchat / no_wrong_style / no_overlap ∈ y/n`、`verdict∈对/错`。

> **反例键**：`_negative/` 里的反例 gold `group_id = 1000 + 原组号`，`negative` 字段标「是」，与正片不撞键；反例只作「坏剪长什么样」的负样本，**不混入正常统计**（ADR-054 决策 5）。

---

## 4. 枚举值速查

| 层 | 字段 | 取值 |
|---|---|---|
| L1 | keep | `keep` / `drop` |
| L1 | tier | `推荐` / `可用` / `不要` |
| L3 | decision | `收` / `不收` |
| L3 | asr_wrong | `y` / `n` |
| L2 | *_usable | `可用` / `需改` / `不可用` |
| L2 | issues | `错字` / `夸大` / `与画面不符` / `卖点不成立` / `逻辑性`（逗号分隔） |
| L4 | selling_complete | `完整` / `部分` / `缺失` |
| L4 | no_chitchat / no_wrong_style / no_overlap | `y` / `n` |
| L4 | verdict | `对` / `错` |

---

## 5. 标完：出基线 + 门禁（warning 形态）

```bash
# 出基线（第一次标完跑一次，作为后续 diff 的对照）
uv run python scripts/benchmark.py run --version v1 --baseline data/benchmark/v1/baseline

# 以后改打分/阈值/词库/trim15/copy prompt/风格后，跑 diff 留档（只报告不阻断）
uv run python scripts/benchmark.py run --version v1 --baseline data/benchmark/v1/baseline
uv run python scripts/benchmark.py report --version v1
```

触发门禁的改动清单与留档位置见 [STD-008](008-git-workflow.md) §6。

---

## 附录：当前批次速查（v1，会随场次扩充变化）

| 场次 | L1 选片 | L3 词库 | L2 表达 | L4 精剪 |
|---|---|---|---|---|
| `7719888801599179541` | 23 组 ✅ | 52 词 ✅ | 22 条（待标） | 5 项（3 正片 + 2 反例，待标） |
| `7716544547778398996` | 41 组 ✅ | 160 词 ✅ | ⏸ 缺（延 3.0） | ⏸ 缺（延 3.0） |

- 当前进度：L1（64 组）+ L3（212 词）已标完；L2/L4 待标。
- 771654 的 L2/L4 缺口：源视频 URL 已失效，无法重跑文案/看新片，延 3.0 快手建集时补。
- 快手素材 = 3.0 拓展 gold 多样性（新增场次 = manifest 新版本，不覆盖旧版本）。
