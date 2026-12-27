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

### 3.2 L1 选片 — 交互式（64 组，看摘要快判，不看视频）

每组回显 `final_score / verdict / duration / group_range`，填 `keep∈keep/drop` + `tier∈推荐/可用/不要`。`keep=drop` 时 `tier` 默认「不要」。

### 3.3 L2 表达 — 交互式或 CSV（22 条，看文本）

每条回显标题/描述/卖点/话题，填 `title_usable / desc_usable / selling_usable ∈ 可用/需改/不可用` + `issues`（逗号分隔，取值见 §4）。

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
| L2 | issues | `错字` / `夸大` / `与画面不符` / `卖点不成立`（逗号分隔） |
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
| `7719888801599179541` | 23 组 | 52 词 | 22 条 | 5 项（3 正片 + 2 反例） |
| `7716544547778398996` | 41 组 | 160 词 | ⏸ 缺（延 3.0） | ⏸ 缺（延 3.0） |

- 771654 的 L2/L4 缺口：源视频 URL 已失效，无法重跑文案/看新片，延 3.0 快手建集时补。
- 快手素材 = 3.0 拓展 gold 多样性（新增场次 = manifest 新版本，不覆盖旧版本）。
