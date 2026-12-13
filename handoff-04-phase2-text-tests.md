# proposal → 04：阶段 2 文字侧重构后的补测清单

**来源**：03 会话（2026-12-12），执行 `prompt-03-phase2-copy-verify.md` §12.5「现在干」5 项。
**性质**：**不是「测试红了要改断言」的救火** —— 本次 pytest **217 全绿**。
**为什么还要交**：因为这三个模块**根本没有测试覆盖**（见下），契约大改后仍无测试兜底。
**更新**：2026-12-12 晚 —— 追加 §五（gap=50 定档 + **孤组丢弃**新增逻辑，prompt §17）。

---

## 一、现状：pytest 全绿，但覆盖率为零

```
$ grep -rln "liveclip.copy\|liveclip.analyze\|subcopy" tests/
（无输出）
```

`tests/` 下 17 个文件全部是 1.0 链路（download / prescreen / segment / cut / package / upload / report / audit …），
**没有任何一个测 `copy.py` / `analyze.py` / `steps/subcopy.py`**。

⇒ 本次把 A-2b 输出契约从 7 字段砍到 1 字段、把文案粒度从「款」改成「相邻组」、
把 `style_boundaries` 整条链路删掉 —— **pytest 依然全绿，因为它压根没碰这些代码**。

⚠️ 这不是「测试没红所以没问题」，是「测试不存在所以看不出问题」。
§12.6 的红线（「红了不要改断言，整理 proposal 交 04」）在本次**没有触发**，但**缺口更值得补**。

---

## 二、契约变更清单（04 需要按新契约建测试）

### A. `src/liveclip/analyze.py`（瘦契约，prompt §11.2）

| 项 | 旧契约 | 新契约 |
|---|---|---|
| 输出字段 | `segment_id` + `verdict` + `verdict_reason` + `speech_good` + `visual_trigger` + `sub_segments` + `style_boundaries` + `dense_ranges`（8 个） | **只 `segment_id` + `dense_ranges`**（2 个） |
| `SegmentAnalysis` 字段 | 同上 8 个 | **2 个**（另有派生属性 `kept`） |
| prompt 输入 | 转写句 + **帧信号 6 行** + 粗层线索 | 转写句 + 粗层线索（**帧信号已删**） |
| 统计口径 | `verdict == "keep"` | **`dense_ranges` 非空 = keep** |
| 已删类 | `FrameSignals` / `SubSegment` | （已删） |

**建议测试点**：
1. `parse_analysis_response` 解析只含 `dense_ranges` 的输出 → 字段正确、其余字段被忽略（不报错）。
2. **时间基准归一化仍有效**：模型给全场绝对秒 → 自动换算成相对段起点秒（`_detect_absolute_times` 的整段一致性判据）。
   ⚠️ **注意**：判据依赖「该段给了 ≥2 个时间值」（`len(values) >= 2`）—— 现在样本只剩 dense 的时间值，
   **单 dense 区间（只有 1 个时间值）的段落不再触发绝对秒换算**。这是个值得测的边界。
3. `dense_ranges` 为空 → `kept` 为 False（统计口径）。
4. `build_prompt` **不含**「画面物理信号」段落（可直接断言字符串不在）。
5. `run_analyze` 落盘的 `analysis_llm.json` 里 `segments[]` **只有 2 个键**。

### B. `src/liveclip/copy.py`（组级 + Top3 + L3/L4）

| 项 | 旧 | 新 |
|---|---|---|
| 分组 | `group_subclips_into_styles(spans, style_boundaries, segment_starts)` → `(groups, unassigned)` | **`group_subclips_into_adjacent_groups(spans, *, gap_seconds=30.0, segment_starts=None)`** → `groups`（无 unassigned） |
| 已删符号 | `parse_style_boundaries` / `StyleGroup` | （已删；`StyleGroup` → `AdjacentGroup`） |
| 卖点 | 组内**全并集** | **Top3**（`select_top_selling_points`） |
| 素材 | 组区间内全部句子 | **只留 dense 区间内的句子**（L3） |
| `StyleMaterial` | 6 字段 | 7 字段（新增 `point_refs`） |
| prompt 组装 | 「【这一款】」+ 卖点并集字符串 | 「【这一组】」+ **Top3 卖点逐条（词 + 起止 + 次数）** |

**建议测试点**（这几条都是**纯函数、零 IO**，极好测）：

1. **gap 聚类**：
   - gap ≤ 阈值 ⇒ 同组；gap > 阈值 ⇒ 断开（**「宁拆不并」**）。
   - `gap_seconds` **可配** ⇒ 传 60 得到更少的组。
   - 跨粗切段的子片段 ⇒ `cross_segment=True`、`segment_id` 取**时间主体段**（按中点判）。
   - `segment_starts=None` ⇒ 全部按 `segment_id` 归属（不抛异常）。
2. **Top3 口径**（§12.3 逐条对应）：
   - 权重 = 该词在组内**各子片段 `selling_points`** 里的**出现次数（跨子片段累加）** ⇒ 同词出现 2 次排前面。
   - **并列按首现时间先后** ⇒ 同权重时先讲的排前面。
   - 不足 3 个 ⇒ 全取（返回 1 个或 2 个）。
   - **组内无任何卖点词 ⇒ 从转写文本抽 3 个高频词兜底**（且不返回空元组）。
   - ⚠️ **禁传词不进 Top3（口径已变，2026-12-12 §13 修订）**：
     **只有「隐私 / 合规红线」词**被剔除（`源头工厂` / `工厂` / `厂家` / `供应商` / `货号` / `代发` /
     `价格` / `成本` / `销量` …，见 `_FACT_FORBIDDEN_PATTERNS`）；
     **营销调性词现在要进 Top3** —— `供应链` / `供货` / `薄利多销` / `爆款` / `卖爆` / `全部包掉` /
     `姆米` / `克重` / `透气率` / `抗菌率` **不再被词层剔除**（视频里能讲 ⇒ 素材保留，
     只在 **title 层**校验，见 §四 D）。
     ⇒ 断言要改成「**红线词被剔除、营销词保留**」两条，别照旧口径写。
     `_METRIC_FORBIDDEN_PATTERNS` **整表已删**（连同它在 `select_top_selling_points` 里的使用点）——
     测「姆米不进 Top3」的断言会红。
3. **L3 精简**：dense 区间外的句子**不进** `material.sentences`。
4. **L1 静态模板**（**最重要的一条**）：
   - `STYLE_PROMPT_TEMPLATE.format(...)` 的结果**跨组完全一致** ⇒ 组序号**不在模板里**。
   - ⚠️ **反例断言**：`build_style_prompt(组1)` 与 `build_style_prompt(组2)` 的**前 N 字符相同**（N = 模板长度）
     ⇒ 这就是 MiniMax prompt caching 命中前缀的**前提**。改坏了模板就白烧 input token。
5. **`parse_style_response` 回填**：模型输出 `style_index: 0`（模板要求固定填 0）⇒ 解析结果 `style_index` = **真实组序号**。
   ⚠️ 这条极易回归 —— 旧代码是 `int(entry.get("style_index", style_index))`（直接读模型的 0）。
6. **basis 校验**（`check_style_copy`）：basis 落在**组区间**内 + 能在 `material.sentences` 找到对应句。

### C. `src/liveclip/steps/subcopy.py`

- ⚠️ **2026-12-13 晚已改（§25 dense-first）—— 下面这条作废，改为反向断言**：
  - ~~**不再读 `analysis_llm.json`** ⇒ 该文件不存在时**不应**报错~~
  - ✅ **现在读 `analysis_llm.json`**（只读 `dense_ranges`）⇒ 该文件不存在时**必须** `HardFailure`
    （提示先跑 analyze 步骤）。**不再读 `subclips.json`**。
- 日志文案「款粗分组」→「相邻组聚类」。
- 聚类报告新增字段 `unit_count` / `max_group_duration`（旧字段 `subclip_count` 已删）。

### D. `src/liveclip/match.py`

- `reasoning_tokens` **双路径取非零**（嵌套 `completion_tokens_details.reasoning_tokens` + 顶层 `usage.reasoning_tokens`）：
  嵌套非零 ⇒ 取嵌套；顶层非零 ⇒ 取顶层；都 0 ⇒ 0。
- 请求体**不含** `temperature`、含 `max_completion_tokens`。
  ⚠️ **注意**：这两个已有测试，但旧断言可能写的是 `max_tokens` / `temperature=0.0` —— 若红了，**按新契约改断言**（这次是契约合法变更，不是掩盖回归）。

### E. 封面禁词（2026-12-12 §13 新增，ADR-016 决策 8）

**口径**：这 10 个词 **视频里能讲、封面标题不能写** ——
`供应链` `供货` `薄利多销` `爆款` `卖爆` `全部包掉` `姆米` `克重` `透气率` `抗菌率`。
权威词表 = **STD-005 §4.5**（机器可读），`glossary.py` 提供加载入口。

**新符号**（`src/liveclip/glossary.py`）：

| 符号 | 说明 |
|---|---|
| `load_cover_forbidden(doc_path=None)` | 解析 STD-005 **§4.5** 小节的表格，返回禁词元组 |
| `_parse_cover_forbidden(path)` | 只认 §4.5 小节内的表格行（**不取正文**——§4.5 说明文字里也有反引号词） |

**新符号**（`src/liveclip/copy.py`）：

| 符号 | 说明 |
|---|---|
| `scan_cover_forbidden(title, forbidden=())` | **只查 title** ⇒ 命中项形如 `"封面禁词:爆款"` |
| `merge_cover_flags(title, forbidden, existing=())` | 合并进已有 `risk_flags`（去重保序） |
| `apply_cover_forbidden(item, forbidden=())` | 给 `StyleCopy` 补标注，返回**新**对象 |
| `default_cover_forbidden()` | 默认词表（`lru_cache`，1.0 链路用） |

**新符号**（`src/liveclip/steps/subcopy.py`）：

- 生成路径：title 机械校验 → 命中写 `risk_flags` + 单独一条 `cover_risk_flags` 告警。
- **续跑路径**：读回的旧文案**统一重扫一遍 title**（旧盘 `risk_flags` 缺这一层）。
- **dry-run 路径**：不调 LLM、没有 title ⇒ **改为预览「哪些组的卖点含封面禁词」**。

**建议测试点**：
1. `load_cover_forbidden()` 从仓库内 STD-005 读到 **10 个词**；文档缺失 ⇒ 回退内置镜像表。
2. ⚠️ **关键回归点**：`load_cover_forbidden` 的词**绝不能**进 `correct_text` ——
   「爆款」不是 ASR 错词，纠错层**不许**把它换掉（测 `correct_text("爆款香云纱")` 原样返回）。
3. `scan_cover_forbidden("爆款香云纱", cf)` ⇒ `("封面禁词:爆款",)`。
4. ⚠️ **只查 title**：`description` 里有「供应链」⇒ **不产生**封面禁词命中。
5. `apply_cover_forbidden` **不改 title**（只追加 `risk_flags`），且**不硬拦**（不抛异常、不返回失败）。
6. **与 `scan_risk` 叠加**：已有 `risk_flags=("功效宣称:cooling",)` ⇒ 合并后两条都在。
7. **红线 vs 营销词分层**（最易回归）：`_FACT_FORBIDDEN_PATTERNS` 含 `工厂`/`供应商`/`价格`，
   **不含** `供应链`/`爆款`/`姆米` ⇒ 素材层保留营销词、只拦红线词。
8. **Top3 保留营销词**：卖点 `["自己的供应链", "深根丝绸"]` ⇒ **两个都进 Top3**（不被剔除）。

---

## 三、建议的落地方式

- 新建 `tests/test_copy.py` / `tests/test_analyze.py`（或合一个 `tests/test_phase2_text.py`），
  另建 `tests/test_glossary.py`（封面禁词解析 + 纠错层隔离）。
- 全部用**纯函数 + 固定 dict 输入**，不依赖 `/tmp` 真跑数据、不调 LLM。
- 真跑数据（`/tmp/a2b_test/sessions/real001/segments/`）**不要进测试**（不可复现、路径会变）⇒ 把 41 子片段的**关键样本**（如「组 3 卖点含 `自己的供应链` ⇒ **不再为空组**、Top3 保留该词」「同词跨子片段出现 2 次 ⇒ 权重 2」）**摘成内联 fixture**。
  ⚠️ **旧 fixture 的口径已变**：03 首版把营销词当素材禁传词 ⇒ 「组 3 ⇒ 空组」这个 fixture **作废**，
  新口径下组 3 **有素材**（16 组全部非空）。

---

## 四、2026-12-12 晚新增：gap=50 定档 + **孤组丢弃**（prompt §17，RES-022）

**背景**：RES-021 §8 02 拍板「不回退瘦契约，改用放宽 `group_gap_seconds` 把碎组合回来」。
RES-022 §7 曲线显示两个目标互斥（组数 14-16 ⇔ 每组卖点 ≥3）⇒ 02 最终定案
**gap=50 + 孤组（卖点并集 < 3）丢弃成片 + 清单落盘标注**（prompt §17.1）。

### F. 新符号（`src/liveclip/copy.py`）

| 符号 | 说明 |
|---|---|
| `OrphanGroup`（dataclass） | 孤组记录：`style_index` / `segment_id` / `start` / `end` / `selling_points` / `subclip_count` / `reason`；有 `to_dict()` |
| `split_orphan_groups(groups, *, min_selling_points=3)` | 分组 ⇒ `(kept_groups, orphan_groups)`；**判据 = `len(group.selling_points) < min_selling_points`** |

⚠️ **判据口径（最易写错的一条）**：用**卖点并集数**判定，
**不依赖 `select_top_selling_points` 的兜底抽词** —— 兜底抽词是从转写文本抓
n-gram 高频词、**不是真卖点**，拿它判孤组会把「只有 1 个真卖点」的组凑成 3 个
⇒ 判不出来（这正是本条要治的病）。

⚠️ **`style_index` 不重排**：丢弃后保留组的 `style_index` **保持聚类时的原始序号**，
孤组清单里也能定位回原始分组 ⇒ 人工复核不用反推。

### G. 契约变更（`config.toml` + `core/config.py`）

| 项 | 旧 | 新 |
|---|---|---|
| `config.toml` `[steps.subcopy].group_gap_seconds` | `30.0` | **`50.0`** |
| `SubCopyConfig.group_gap_seconds` 默认 | `30.0` | **`50.0`** |
| `group_subclips_into_adjacent_groups(gap_seconds=...)` 默认 | `30.0` | **`50.0`** |

⚠️ **三处默认值必须一致**（config.toml / dataclass 默认 / 函数默认）——
STD-002「默认值只写在 dataclass 定义处」+ 函数默认是纯函数测试的入口，
不一致时「不传参」和「用 config」会得到不同结果。

### H. 新落盘产物（`src/liveclip/steps/subcopy.py`）

| 文件 | 形态 | 说明 |
|---|---|---|
| `segments/orphan_groups.json` | **对象** | `{min_selling_points, group_gap_seconds, kept_group_count, orphan_count, orphan_groups[]}` |

⚠️ **为什么不塞进 `copy.json`**：`copy.json` 的根节点是**数组**（落盘契约），
下游 `package.py` / `run_cover.py` 都按数组遍历（`load_copy_index` 明确
`isinstance(payload, list)`）⇒ 改成对象会**直接打断下游**。孤组是另一种东西
（被丢弃的组，不是文案）⇒ 单独落文件。

⚠️ **0 个孤组时也落盘** —— 文件存在本身是信号（「跑过了、当时没孤组」），
而不是「文件缺失、不知道有没有孤组」。

### I. 建议测试点

1. **`split_orphan_groups` 纯函数**（零 IO，极好测）：
   - 卖点并集 3 个 ⇒ 保留；2 个 ⇒ 孤组；0 个 ⇒ 孤组。
   - `min_selling_points` 可配（传 2 ⇒ 2 个卖点的组变成保留）。
   - **两侧序号都不重排**：返回的 `kept` 里 `style_index` 与输入一致。
   - **顺序保持**：输入按时间升序 ⇒ 返回的两边都按时间升序。
   - 空输入 ⇒ `((), ())`。
2. **判据不依赖兜底抽词**（最易回归的一条）：
   - 造一个「并集只有 1 个真卖点、但组内转写文本里有多个高频 n-gram」的组
     ⇒ **仍判为孤组**（不能被兜底抽词凑成 3 个）。
   - 反向：并集 3 个真卖点但转写稀疏 ⇒ 判为保留。
3. **`orphan_groups.json` 落盘形态**：
   - 根节点是**对象**（不是数组）—— 与 `copy.json` 的数组契约区分开。
   - `orphan_groups[]` 每条含 `style_index` / `start` / `end` / `selling_points` / `reason`。
   - **0 个孤组时文件仍存在**、`orphan_count == 0`。
4. **孤组不产出文案 / 不出成片**（步骤层，注入口 `client=` 注入假客户端）：
   - 注入 3 个组、其中 1 个是孤组 ⇒ **只调 2 次 LLM**（孤组不调）。
   - 产出 `copy.json` 里**不含**孤组的 `style_index`。
   - 报告里有 `orphan_<style_index>` 条目 + `orphans` 汇总条目。
5. **全组皆孤组 ⇒ 硬失败**：`HardFailure`（不是静默产出 0 条）。
6. **dry-run 不落盘**：`--dry-run` 时**不写** `orphan_groups.json`
   （只 print 孤组预览）—— 与既有 dry-run 语义一致。
7. **回归点**：`copy.json` 根节点**仍是数组**（`load_copy_index` 仍能读）
   —— 孤组清单没有破坏既有落盘契约。

### J. gap 阈值回归

- `group_subclips_into_adjacent_groups` **不传 `gap_seconds`** ⇒ 默认 50.0
  （传 30 / 50 / 60 得到不同的组数 ⇒ 阈值真的生效，不是写死）。
- 与 `config.toml` 的值一致（防止「改了 config 忘了改默认值」这类漂移）。

---

## 五、2026-12-12 深夜新增：**15s 滑窗精剪 + concat** 两个原语（prompt §18，RES-023）

> **来源**：03 会话，执行 `prompt-03-phase2-copy-verify.md` §18.2「写本地能力」。
> **性质**：**新增模块，零测试覆盖** —— 与前四节同款（不是「测试红了要改断言」）。
> **零 LLM、零豆** 即可测（原语是纯计算 + 纯 IO）。

### K. 新模块 `src/liveclip/trim15.py`（纯计算，零互相 import）

| 符号 | 说明 |
|---|---|
| `match_level(word, text) -> int` | **两级命中判据**：2=严格子串 / 1=宽松（按中文助词切分后各段都在句里）/ 0=不命中 |
| `select_best_window(word, sentences, *, window_seconds=15.0)` | 返回 `(start, end, hit_count, covered, matched, strict_hit_count)` |
| `plan_trim_windows(selling_points, sentences, *, window_seconds=15.0, max_seconds=30.0) -> TrimPlan` | 吸附句边界 + 软上限 30s 截断 |
| `split_trim_ranges(trims, sentences)` | **去重叠**（concat 的输入）：切点落在句边界 |
| `merge_trim_ranges(trims, *, min_gap=0.0)` | 重叠窗口**合并**（另一条口径） |

### L. 新模块 `src/liveclip/concat.py`（纯 IO）

| 符号 | 说明 |
|---|---|
| `concat_videos(parts, dest, *, reencode=True, preset="veryfast", crf=20, timeout=3600.0)` | ffmpeg concat demuxer；**绝对路径**；默认重编码 |
| `ConcatResult` / `ConcatError` | 结果 dataclass / 失败异常 |

### M. 建议测试点（trim15）

1. **`match_level` 两级**：
   - 严格命中（`四锦绞罗` 在「因为它是四锦绞罗是吧？」里）⇒ 2；
   - **宽松命中**（`四锦角踝的面料` vs 原话「四锦角踝的**一个**面料」）⇒ 1、严格 0；
   - 完全不命中 ⇒ 0；
   - 单字段卖点（切分后只剩 1 个短段）⇒ 走严格路径，不误判宽松。
2. **Top3 口径未被改动**（回归点）：`trim15` **不得**自己定义「哪些是 Top3」——
   传入 `select_top_selling_points` 的结果原样使用（用 mock 断言入参被消费）。
3. **`split_trim_ranges` 去重叠**（本轮实测的关键）：
   - 三个**完全相同**的窗口 ⇒ 输出**一段**（不重复）；
   - 两个窗口部分重叠 ⇒ 输出互不重叠的区间，**总时长 = 并集长度**（不重不漏）；
   - 输出区间两两**无交集**、**按时间升序**。
4. **`plan_trim_windows` 边界**：
   - 搜索范围内**没有句子** ⇒ 产出零长度窗口（`end == start`），**不硬造区间**；
   - 吸附后超过 `max_seconds=30` ⇒ 被截断且 `truncated=True`；
   - 吸附规则与 `subclip.snap_to_sentence_boundaries` **同口径**（起点→句首 / 终点→句尾）。
5. **`merge_trim_ranges` vs `split_trim_ranges` 是两条不同口径** —— 回归点，别混用。

### N. 建议测试点（concat）

6. **输入不足 2 段** ⇒ 抛 `ConcatError`（不静默产出）。
7. **片段不存在** ⇒ 抛 `ConcatError`。
8. **拼接清单用绝对路径**（回归点）—— 相对路径会被 concat demuxer 拼错目录。
9. **`reencode=False` 走 `-c copy`**、**`True` 走 `-c:v libx264`**（参数级断言）。
10. **`_probe_duration` 走 PyAV `probe()`**（不是 imageio-ffmpeg）——
    与 `package.py` 同款口径（imageio-ffmpeg 不带 ffprobe，STD-001）。
11. **产出时长 ≈ 各段时长之和**（容差 ±0.5s）—— 编码误差可接受，但**不可差 10s+**。

---

## 六、2026-12-13 凌晨新增：**Top3 口径改「按 dense 去重」**（prompt §19，RES-024）

> **来源**：03 会话，执行 `prompt-03-phase2-copy-verify.md` §19.2 第 2 条。
> **性质**：**行为变化**（不是「测试红了要改断言」）—— 但**现有 pytest 仍 217 全绿**，
> 说明**现有测试根本没覆盖 Top3 口径**（§一 的结论再次被验证）。
> **实现 commit**：`338aa7c`（代码）/ 文档见 RES-024。

### O. 口径变更本体

`copy.py::select_top_selling_points` —— **Top3 从「词频降序取前 N」改为「按 dense 去重」**：

| 项 | 旧口径 | 新口径 |
|---|---|---|
| 排序 | 词频降序 + 首现时间先后 | **同**（仍是词频降序的 `ranked`） |
| 选取 | `ranked[:top_n]` | **遍历 `ranked`，跳过与已选词 dense 重叠的词** |
| 补足 | 不足 3 个也拿不到更多（本来就少） | **不足就不足**（**不用同 dense 的词补足**） |

**新辅助函数**：`copy.py::_spans_overlap(a, b)` ——
两个区间是否重叠（**半开区间，端点相接不算重叠**：`[10,20)` 与 `[20,30)` 是两个 dense）。

### P. 建议测试点（10 条，覆盖去重逻辑的全部边界）

| # | 场景 | 期望 |
|---|---|---|
| T-S19-1 | 同一 dense 内 3 个词（词频 3/2/1） | **只取 1 个**（词频最高的） |
| T-S19-2 | 3 个 dense 各 1 个词 | 取满 **3** 个 |
| T-S19-3 | 2 个 dense 各含 2 个词 | 只取 **2** 个（**不补足到 3**） |
| T-S19-4 | 1 个 dense 含 5 个词 | 只取 **1** 个 |
| T-S19-5 | 词 A 在 dense1+dense2、词 B 在 dense2、词 C 在 dense3 | A 入选（占 dense1/2）⇒ **B 跳过** ⇒ C 入选（**一词多 dense 会挤掉同 dense 的其他词**） |
| T-S19-6 | 两个 dense 端点相接（`[10,20)` / `[20,30)`） | **不算重叠** ⇒ 两个词都入选 |
| T-S19-7 | 词在 `member.selling_points` 但不在任何 `dense_spans` | 走「**无 dense 归属**」分支（占整组区间 `group.start..group.end`） |
| T-S19-8 | 组内无任何卖点词 | 仍走 `_fallback_top_terms` 兜底（**现有行为不变**） |
| T-S19-9 | 禁传词（`_fact_is_exposable` 为 False） | 不参与去重，**也不占 dense** |
| T-S19-10 | `top_n=0` / 负数 | 返回空元组 |

⚠️ **T-S19-5 是最容易被写错的一条** —— 「一词多 dense」的语义是
**该词占住它命中的所有 dense**，从而可能挤掉同 dense 的其他词。
⚠️ **T-S19-7 的分支也是刻意设计**（不是 bug）——
「无 dense 归属」的词保守地占住整组区间，避免它挤掉后面有明确 dense 归属的词。

### Q. 需要的测试辅助（**归 04，不归 03**）

现有 `SubClipSpan` / `DenseSpan` 的构造在测试里需要能造出：
① **一 dense 多词**；② **一词多 dense**（同一个词出现在两个 `DenseSpan` 里）。
请 04 确认现有 fixture 是否够用，**不够就加 fixture 辅助函数**。

### R. 集成测试（交 05）

走完整 `subclips.json → 聚类 → Top3` 链路，验证
**同一 dense 的两个词不会同时出现在 Top3 里**（这是新口径的可观测行为）。

---

## 七、2026-12-13 凌晨新增：**剪辑原语 `trim_silence`**（prompt §23.2，RES-026）

> **来源**：03 会话，执行 `prompt-03-phase2-copy-verify.md` §23.2（正式化剪辑原语）。
> **性质**：**新增模块 + 新增 config 段，零测试覆盖** —— 与前六节同款。
> **零豆零 LLM**：纯本地 ffmpeg ⇒ 大部分可测。

### S. 新模块 `src/liveclip/trim_silence.py`

| 符号 | 说明 |
|---|---|
| `SilenceSpan(start, end, sentence_gap)` | 一段静音（**相对单元起点**）；`sentence_gap` **仅留痕**，不作默认判据 |
| `SnapBounds(start, end, start_snapped, end_snapped, expanded)` | 句边界吸附结果；`expanded` = 终点**向外扩**（e 落在句内） |
| `SilenceParams(noise_db, min_silence_dur, cut_threshold, keep, only_sentence_gaps, snap_tolerance)` | 去气口参数（**默认值与 `config.toml` 一致**） |
| `TrimResult(path, unit_count, part_count, input_duration, output_duration, saved, silences, cuts, bytes)` | 一次产出；`saved_ratio` 属性 |
| `snap_bounds(sentences, start, end, *, lower_bound, upper_bound, tolerance)` | **句边界吸附**（纯计算，零 IO） |
| `detect_silences(source, start, end, params, *, sentences)` | ffmpeg `silencedetect` → 静音段 |
| `plan_silence_cuts(silences, params)` | 选出要剪的（**> cut_threshold**；`only_sentence_gaps=True` 时只剪句间） |
| `keep_ranges(duration, cuts, keep)` | 保留区间列表（纯计算） |
| `assemble_unit(source, dest, bounds, *, params, sentences, work_dir, ...)` | 切一个单元 + 去气口 |
| `assemble_group(source, dest, units, *, params, sentences, work_dir, ...)` | 多单元**硬切拼接**（单元间 gap 跳过） |

### T. 新增 config 段 `[steps.trim]` + `TrimConfig`

| 字段 | 默认 | 说明 |
|---|---|---|
| `noise_db` | -25.0 | `silencedetect` 阈值 |
| `min_silence_dur` | 0.3 | silencedetect 自身最短静音 |
| `cut_threshold` | 0.5 | **超过**此长度才剪 |
| `keep` | 0.15 | 剪完保留多长（保留静音**尾部**） |
| `only_sentence_gaps` | **False** | ⚠️ 见下 |
| `snap_tolerance` | 0.05 | 句边界比较容差 |
| `min_duration_seconds` | 3.0 | 最短话题单元 |
| `reencode` / `preset` / `crf` | true / veryfast / 20 | 切分参数 |

⚠️ **`only_sentence_gaps` 默认 False 是刻意设计**：
ASR 句是**语义块**（实测 5–16s）不是声学边界 ⇒「句间长停顿」几乎为 0 ⇒
严格按句间剪等于**几乎不剪**；而 >0.5s 的静音（无论落在语义块内外）
**恰恰是真气口**（`silencedetect` 已保证低于 `noise_db`）。
⇒ **默认按静音长度判**，「句间/句内」只作留痕。

### U. 建议测试点（`snap_bounds` 是纯函数，零 IO，最好测）

**U-1 句边界吸附**

| # | 场景 | 期望 |
|---|---|---|
| T-S23-1 | 起点落在句内 | 向后取该句**句首** |
| T-S23-2 | 起点落在句间空隙 | 取**下一句句首** |
| T-S23-3 | 终点落在句间空隙 | 取**前一句句尾**（不越界） |
| T-S23-4 | 终点**严格落在句内** | 向外取该句**句尾**（`expanded=True`，**不句中间切**） |
| T-S23-5 | **容差回归（最容易写错）**：ASR 句 `[581.37, 587.31]`，dense 终点 `581.4` | 判为**句间**（距句首 0.03s < tolerance 0.05）⇒ 取**前一句句尾**，**不得**吸到 587.31 |
| T-S23-6 | `lower_bound` / `upper_bound` 夹逼 | 起点不早于 lower、终点不晚于 upper |
| T-S23-7 | 空句列表 | 原样返回（不抛异常） |

⚠️ **T-S23-5 是整个模块最重要的回归点** —— 不带容差会把「句间」误判成「句内」，
**吞掉下一话题单元的引入语**（探针实测踩过，单元② 曾被吸成 576.5–587.3）。

**U-2 静音去气口**

| # | 场景 | 期望 |
|---|---|---|
| T-S23-8 | 静音 0.4s（≤ cut_threshold） | **不剪** |
| T-S23-9 | 静音 1.0s（> cut_threshold） | **剪**，`saved = 1.0 - keep` |
| T-S23-10 | `only_sentence_gaps=True` + 该段 `sentence_gap=False` | **不剪** |
| T-S23-11 | `keep_ranges`：2 个被剪段 | 保留区间**两两不重叠**、按时间升序、**总时长 = 原长 − saved** |
| T-S23-12 | `keep_ranges`：静音在**开头**（cur=0） | 不产生零长/负长区间 |
| T-S23-13 | `keep_ranges`：静音在**结尾** | 末段正确收口 |

**U-3 解析口径（回归点）**

| # | 场景 | 期望 |
|---|---|---|
| T-S23-14 | `detect_silences` 解析 ffmpeg 输出 | ⚠️ **ffmpeg 的 `silence_start`/`silence_end` 分两行输出** ⇒ 单条正则匹配不到 ⇒ **必须分两步 findall 再配对**（实测踩过：静默检出 0 段） |
| T-S23-15 | ffmpeg 输出 `silence_end: -0.000001`（静音到结尾） | 终点取区间末（不产生负数区间） |

**U-4 组装（集成，交 05）**

| # | 场景 | 期望 |
|---|---|---|
| T-S23-16 | `assemble_group` 三个单元 | 产出时长 ≈ 三单元时长之和 − 省时；**单元间 gap 不补**（跳过即切痕） |
| T-S23-17 | `assemble_group` 单个单元 | 产出正常（不调 `concat_videos` 的「至少 2 段」限制） |
| T-S23-18 | `TrimResult.saved_ratio` | 输入 0 时返回 0（不除零） |

⚠️ **T-S23-16/17 的回归点**：`concat_videos` 要求**至少 2 段** ⇒ 单段场景
必须走「直接 move」分支，否则会抛 `ConcatError`。

### V. config 段测试

| # | 场景 | 期望 |
|---|---|---|
| T-S23-19 | `load_step_config(config.toml, "trim", TrimConfig)` | 读出 `[steps.trim]` 的值；**默认值与 dataclass 一致** |
| T-S23-20 | `[steps.trim]` 缺字段 | 用默认值（**不报错**） |
| T-S23-21 | `[steps.trim]` 含未知字段 | 抛 `ConfigError`（现有 `_build` 行为，自动覆盖） |

---

## 九、2026-12-13 晚新增：**dense-first 切组 + N=60 时长闸门**（prompt §25，RES-028）

> ⚠️ **本节是 03 交 04 的补测 proposal。03 未碰 `tests/`。**
> 契约变更**覆盖**了前面 §二 B/C 的部分旧断言 —— 以本节为准。

### W. 新符号（`src/liveclip/copy.py`）

| 符号 | 签名 | 说明 |
|---|---|---|
| `DenseUnit` | dataclass：`index` / `segment_id` / `start` / `end` / `selling_points` / `source_indices` | **dense 话题单元**（合并真重叠后的 dense 区间，全场绝对秒）—— 成片语义最小单位 |
| `parse_dense_units` | `(payload: Mapping, *, segment_starts: Mapping[int, float] | None = None) -> tuple[DenseUnit, ...]` | 从 `analysis_llm.json` 的 `dense_ranges` 取权威源（**相对段起点秒 → 全场绝对秒**） |
| `merge_dense_units` | `(raw: Sequence[tuple[int, int, float, float, tuple[str, ...]]]) -> tuple[DenseUnit, ...]` | 只合并**真重叠**；返回时**重新编号（0 起）** |
| `group_dense_units_into_adjacent_groups` | `(units, *, gap_seconds=50.0, max_group_duration=60.0, segment_starts=None) -> tuple[AdjacentGroup, ...]` | **dense-first 切组入口**（双约束 AND） |
| `_dominant_unit_segments` | 私有 | 单元的时间主体段（按中点判） |

### X. 契约变更（相对 §二 B 的旧契约）

| 项 | 旧（子片段粒度） | **新（dense 粒度）** |
|---|---|---|
| 切组入口 | `group_subclips_into_adjacent_groups(spans, *, gap_seconds, segment_starts)` | **`group_dense_units_into_adjacent_groups(units, *, gap_seconds, max_group_duration, segment_starts)`** |
| 成员记在 | `AdjacentGroup.subclip_indices` | **`AdjacentGroup.dense_indices`**（新增字段；`subclip_indices` 保留但 dense 路径为空） |
| 单元数 | `len(group.subclip_indices)` | **`group.unit_count`**（新增 property：dense 优先，回落 subclip） |
| `select_top_selling_points` | `(spans, group, *, top_n=3, fallback_sentences=())` | **`(units, group, *, top_n=3, fallback_sentences=())`** —— 第三参类型变了 |
| `build_style_inputs` | `(groups, sentences, spans=(), *, top_n=3)` | **`(groups, sentences, units=(), *, top_n=3)`** —— 第三参类型变了 |
| `OrphanGroup.subclip_count` | 字段存在 | **改名 `unit_count`**（json key 同步改；`orphan_groups.json` 无程序消费者，安全） |
| `SubCopyConfig` | `group_gap_seconds` / `top_selling_points` | **新增 `max_group_duration: float = 60.0`** |
| `config.toml` | `[steps.subcopy]` | **新增 `max_group_duration = 60.0`**（与 dataclass 默认值一致 —— 要测） |
| `orphan_groups.json` | 记 `group_gap_seconds` | **增记 `max_group_duration`** |

### Y. 建议测试点（**纯函数、零 IO，最好测**）

**Y-1 `parse_dense_units`（时间基准，最容易错）**

| # | 场景 | 期望 |
|---|---|---|
| T-S25-1 | dense 区间是**相对段起点秒** | 加 `segment_starts[segment_id]` 换算成**全场绝对秒** |
| T-S25-2 | `segment_starts=None` | 按 0 起算（**不抛异常**） |
| T-S25-3 | `rel_end <= rel_start` 的畸形 dense | **跳过**（不产生零长/负长单元） |
| T-S25-4 | `selling_points` 是字符串而非数组 | 当作单元素数组处理（**不抛异常**） |
| T-S25-5 | `payload` 缺 `segments` 数组 | 抛 `CopyError` |
| T-S25-6 | `dense_ranges` 里**没有** `selling_points` | 单元 `selling_points` 为空元组（**不报错**） |

**Y-2 `merge_dense_units`（真重叠 vs 相接 —— 最容易写错的一条）**

| # | 场景 | 期望 |
|---|---|---|
| T-S25-7 | **真重叠** `[0,10)` + `[5,8)` | **合并**成 1 个单元 `[0,10)`，`source_indices=(0,1)`，卖点取并集 |
| T-S25-8 | **相接** `[0,10)` + `[10,20)` | **不合并**（`a == prev_end` 不算重叠）⇒ 2 个单元 |
| T-S25-9 | 合并后单元序号 | **重新编号，0 起**（不是原始 dense 序号） |
| T-S25-10 | 合并后卖点词 | **并集去重、保首次出现序** |
| T-S25-11 | 输入乱序 | 先按 `(start, end, 序号)` 排序再合并 |

⚠️ **T-S25-7/8 是整个 dense-first 路径的命门** —— 用 `a <= prev_end` 判重叠会把
「主播换了个说法」的两个话题单元揉成一段（实测：47 组 vs 正确的 45 组）。

**Y-3 `group_dense_units_into_adjacent_groups`（双约束 AND）**

| # | 场景 | 期望 |
|---|---|---|
| T-S25-12 | gap ≤ 50 且时长和 ≤ 60 | **同组** |
| T-S25-13 | gap > 50（但时长够） | **断开**（切大闲聊间隙） |
| T-S25-14 | gap ≤ 50 但**时长和超 60** | **断开**（硬上限优先） |
| T-S25-15 | 两个约束**同时**触发 | **只断一次**（开一个新组，不丢单元） |
| T-S25-16 | **单单元本身 > 60** | **单独成组**（不切单元）；实测本场 0 例 |
| T-S25-17 | `max_group_duration` 可配 | 传 30 ⇒ 组数变多、每组更短 |
| T-S25-18 | `gap_seconds` 可配 | 传 10 ⇒ 组数变多 |
| T-S25-19 | **unit 口径不是区间跨度** | 组时长 = 单元时长**和**；组内单元间的 gap **不计入**（成片是硬切拼接） |
| T-S25-20 | 跨粗切段的单元 | `cross_segment=True`、`segment_id` 取**时间主体段**（按中点判） |
| T-S25-21 | `style_index` | 从 1 开始、按时间升序、**不重排** |
| T-S25-22 | **零单元** | 返回空元组（**不抛异常**） |

⚠️ **T-S25-19 是最容易写错的** —— 用 `end - start`（跨度）代替单元时长和会让
组提前封组（实测 47 组 vs 45 组）。

**Y-4 `select_top_selling_points`（dense 粒度）**

| # | 场景 | 期望 |
|---|---|---|
| T-S25-23 | 成员 = `group.dense_indices` 对应的单元 | **不是** `subclip_indices` |
| T-S25-24 | 权重 = 词在组内**各单元** `selling_points` 里的出现次数 | 跨单元累加 |
| T-S25-25 | 同权重 | 按**首现时间**先后 |
| T-S25-26 | 同一单元里的两个词 | **只取词频高的那个**（按 dense 去重口径未变） |
| T-S25-27 | 不足 `top_n` | 就取不足的数（**不用同单元的词补足**） |
| T-S25-28 | 组内无卖点词 | 从转写文本抽高频词兜底（**不返回空元组**） |
| T-S25-29 | 禁传词 | 红线词被剔除、营销调性词**保留**（口径见 §二 B 第 2 条，**未变**） |

**Y-5 `build_style_inputs`（L3 判据同粒度）**

| # | 场景 | 期望 |
|---|---|---|
| T-S25-30 | L3 裁剪依据 | 用**话题单元**区间（`_group_dense_ranges(units, group)`）⇒ 与切组同粒度 |
| T-S25-31 | 单元区间外的句子 | **不进** `material.sentences` |
| T-S25-32 | 组内无可用句 | 进 `empty` 列表（**不静默丢**） |

**Y-6 `split_orphan_groups`（判据不变，字段名变）**

| # | 场景 | 期望 |
|---|---|---|
| T-S25-33 | 卖点并集 < 3 | 判为**孤组**（组粒度，**不是单元粒度**） |
| T-S25-34 | 孤组记录 | `unit_count` 字段（**旧名 `subclip_count` 已删**） |
| T-S25-35 | 保留组的 `style_index` | **不重排**（丢弃后仍用聚类时的原始序号） |

**Y-7 config 段**

| # | 场景 | 期望 |
|---|---|---|
| T-S25-36 | `load_step_config(config.toml, "subcopy", SubCopyConfig)` | 读出 `max_group_duration = 60.0` |
| T-S25-37 | `[steps.subcopy]` 缺 `max_group_duration` | 用 dataclass 默认值 60.0（**不报错**） |
| T-S25-38 | **dataclass 默认值 == config.toml 值** | 三处默认（dataclass / toml / 函数签名）**同步，防漂移** |

### Z. 新脚本 `scripts/run_recut_candidates.py`（§25.3/§25.4）

- 纯编排 + ffmpeg IO；**质检判据分三档**（❌ 技术淘汰 / ⚠️ 需人看 / ✅ 自动放行）。
- ⚠️ **只分档 + 标注，不自动淘汰、不自动改** —— 放行条件定义权在人（ADR-035 决策 8.4）。
- 建议测：
  - T-S25-39 `detect_black_frames` 解析 `blackdetect` 输出 ⇒ 命中区间数正确。
  - T-S25-40 `detect_long_silences` 解析 `silencedetect` 输出 ⇒
    ⚠️ **ffmpeg 的 `silence_start`/`silence_end` 分两行输出** ⇒ 单条正则匹配不到
    ⇒ 必须分两步处理（与 T-S23-14 同坑）。
  - T-S25-41 分档逻辑：三档判据**互斥优先级**（技术淘汰 > 需人看 > 自动放行）。
  - T-S25-42 **零自动淘汰**回归点：清单里**不得**出现「被删掉的条目」——
    三档都要留在 `checklist` 里。

## 十、2026-12-13 午新增：**强/弱卖点词库 + 词库层子串匹配**（prompt §27.2 第 1 条，RES-030）

> ⚠️ **本节是 03 交 04 的补测 proposal。03 未碰 `tests/`。**
> ⚠️ **打分函数本轮不进生产代码**（只做探针 `scripts/probe_scoring.py`），
> ⇒ **本节只覆盖已正式落地的词库**，打分函数的测试待其正式化后另补。

### AA. 新符号（`src/liveclip/glossary.py`）

| 符号 | 签名 | 说明 |
|---|---|---|
| `STRONG_SELLING_POINTS` | `tuple[str, ...]` | 强卖点词（91 词，五类：材质/工艺/部位·版型/功能·设计/细节） |
| `WEAK_SELLING_POINTS` | `tuple[str, ...]` | 弱卖点词（24 词，泛形容词，**反例参照不是黑名单**） |
| `load_strong_selling_points()` | `() -> tuple[str, ...]` | 加载强词表（去重、保首次出现序） |
| `load_weak_selling_points()` | `() -> tuple[str, ...]` | 加载弱词表 |
| `match_selling_points()` | `(words, *, strong=None, weak=None) -> dict[str, object]` | 子串命中判定，返回 `strong_hits` / `weak_hits` / `unmatched` / `strong_ratio` |

### AB. 建议测试点

**AB-1 词表完整性**

| # | 场景 | 期望 |
|---|---|---|
| T-S27-1 | `load_strong_selling_points()` | 返回**非空**元组，**无重复** |
| T-S27-2 | `load_weak_selling_points()` | 同上 |
| T-S27-3 | 强表与弱表**交集为空** | 两表不应有同一个词（否则命中优先级歧义） |
| T-S27-4 | `STRONG_SELLING_POINTS` 与 `load_strong_selling_points()` | **内容一致**（顺序也一致）—— 防两处漂移 |

**AB-2 `match_selling_points`（子串命中 —— 命门）**

| # | 场景 | 期望 |
|---|---|---|
| T-S27-5 | **转述词命中** | `「精心挑选那种玉石扣」` ⇒ 命中强词「玉石扣」/「扣」⇒ 进 `strong_hits` |
| T-S27-6 | **转述词命中（部位）** | `「四锦角踝的面料」` ⇒ 命中强词 ⇒ `strong_hits` |
| T-S27-7 | **精确等于也命中** | `「盘扣」` ⇒ `strong_hits` |
| T-S27-8 | **弱词** | `「很有气质」` ⇒ 进 `weak_hits`（**不进** `strong_hits`） |
| T-S27-9 | **未命中** | `「喝茶」` ⇒ 进 `unmatched` |
| T-S27-10 | **强词优先** | 同时命中强表与弱表的词 ⇒ 算 **强**（进 `strong_hits`，**不**进 `weak_hits`） |
| T-S27-11 | **重复词去重** | 同一个词传两次 ⇒ 只算一次（`strong_ratio` 分母不重复计） |
| T-S27-12 | **空白词跳过** | `""` / `"   "` ⇒ 跳过（**不报错**） |
| T-S27-13 | **空输入** | `[]` ⇒ `strong_ratio == 0.0`，三个列表都空（**不抛 ZeroDivisionError**） |
| T-S27-14 | **`strong_ratio` 定义** | = `len(strong_hits) / (strong + weak + unmatched)` —— **分母含未命中**（ADR-036：「命中的算强词，未命中的按弱词计」） |
| T-S27-15 | **自定义词表** | 传 `strong=`/`weak=` 覆盖内置表 ⇒ 按自定义表判定 |
| T-S27-16 | **返回结构** | 字典含 `strong_hits` / `weak_hits` / `unmatched` / `strong_ratio` **四个键** |

⚠️ **T-S27-14 是最容易写错的** —— 分母若只算 strong+weak，
未命中的词就不进分母 ⇒ 强占比会被**虚高**。

**AB-3 回归点**

| # | 场景 | 期望 |
|---|---|---|
| T-S27-17 | `correct_text()` / `annotate()` | **不受词库新增影响**（新词表与「ASR 错词表」是两套东西，别混） |
| T-S27-18 | `load_cover_forbidden()` | **不受影响**（禁词表 ≠ 强/弱词表） |

## 十一、2026-12-13 午后续新增：**词库三分类 + 全局资产**（prompt §28.2，RES-031）

> ⚠️ **本节是 03 交 04 的补测 proposal。03 未碰 `tests/`。**
> ⚠️ **本节【覆盖】§十（强/弱两分类）的旧断言 —— 以本节为准。**
> ⚠️ **打分函数仍未进生产代码**（只做探针 `scripts/probe_scoring.py`）⇒
> 打分函数的测试待其正式化后另补；**本节只覆盖已落地的词库**。

### AC. 契约变更（相对 §十）

| 项 | 旧（§十） | **新（三分类）** |
|---|---|---|
| `STRONG_SELLING_POINTS` | `tuple[str, ...]`（平铺 91 词） | **`dict[str, tuple[str, ...]]`** —— **7 子类分组**（材质/工艺/花型纹样/版型款式/功能设计/做工标准/细节巧思） |
| 载体词 | 无 | **`CARRIER_WORDS: tuple[str, ...]`**（25 词） |
| `load_strong_selling_points()` | 返回平铺元组 | 仍返回平铺元组（**拍平后去重**）⇒ 兼容性 OK |
| `load_strong_selling_point_groups()` | 无 | **新增** —— 返回 `{子类名: 词元组}` |
| `load_carrier_words()` | 无 | **新增** —— 25 词 |
| `load_style_switch_words()` | 无 | **新增** —— 换款词 13 词（从 `scripts/run_recut_candidates.py` 收编） |
| `match_selling_points()` | 返回 3 类 | 返回 **4 类** —— 多 `carrier_hits` |
| `match_selling_points()` 分母 | strong+weak+unmatched | **strong+carrier+weak+unmatched**（4 类） |
| `STYLE_SWITCH_WORDS` | 在 `scripts/run_recut_candidates.py` | **迁到 `glossary.py`**；脚本侧保留同名常量做兼容（`= load_style_switch_words()`） |

### AD. 建议测试点

**AD-1 三表结构**

| # | 场景 | 期望 |
|---|---|---|
| T-S28-1 | `STRONG_SELLING_POINTS` | 是 **dict**，**恰好 7 个键**，键名 = 7 子类名 |
| T-S28-2 | 每个子类 | 值是 **tuple**，**内部无重复** |
| T-S28-3 | **三表零交集** | 强 ∩ 载体 = ∅、强 ∩ 弱 = ∅、载体 ∩ 弱 = ∅ ⇒ **命中优先级无歧义** |
| T-S28-4 | `load_strong_selling_points()` | = 7 子类**拍平去重**后的元组；**长度** = 各子类长度之和 − 子类内重复 |
| T-S28-5 | `load_strong_selling_point_groups()` | 返回的 dict **键序与 `STRONG_SELLING_POINTS` 一致** |
| T-S28-6 | `load_carrier_words()` | **25 词**，无重复 |
| T-S28-7 | `load_weak_selling_points()` | **24 词**，无重复（**不含「好/不错」等空修饰**） |
| T-S28-8 | `load_style_switch_words()` | **13 词**，无重复 |

**AD-2 `match_selling_points`（四类）**

| # | 场景 | 期望 |
|---|---|---|
| T-S28-9 | 命中载体词 | 「好的面料」⇒ 进 **`carrier_hits`**（**不进** `strong_hits`） |
| T-S28-10 | **载体词 + 空修饰 = 中性** | 「版型好」⇒ 进 `carrier_hits`（「好」**不在任何表** ⇒ 不单独成类） |
| T-S28-11 | **载体词 + 具体品质 = 强** | 「版型合体」⇒ 进 **`strong_hits`**（命中强词「合体」） |
| T-S28-12 | **强词优先于载体词** | 某词同时含强词与载体词（如「桑蚕丝面料」）⇒ 算**强** |
| T-S28-13 | 四类互斥 | 一个词**只进一类**（**不进两类**） |
| T-S28-14 | **分母含全部四类** | `strong_ratio` 分母 = strong+carrier+weak+unmatched |
| T-S28-15 | 空输入 | `[]` ⇒ `strong_ratio == 0.0`，四个列表都空 |
| T-S28-16 | 空白词 | `""` / `"   "` ⇒ 跳过 |
| T-S28-17 | 重复词 | 传两次只算一次 |
| T-S28-18 | 自定义词表 | 传 `strong=` / `carrier=` / `weak=` 覆盖内置表 |

⚠️ **T-S28-14 是最易写错的** —— 分母漏掉 carrier 会让强占比**虚高**
（这正是 RES-030 §4.3 发现的问题）。
⚠️ **T-S28-10 / T-S28-11 是「载体词+空修饰=中性」这条规则的命门** ——
**不应有任何组合判定逻辑**（用户 12:54 明确要求零额外逻辑），
⇒ 测试要验证的是「**自然命中结果**」而非某个新函数。

**AD-3 回归点**

| # | 场景 | 期望 |
|---|---|---|
| T-S28-19 | `correct_text()` / `annotate()` | **不受**新词表影响（新词表 ≠ ASR 错词表） |
| T-S28-20 | `load_cover_forbidden()` | **不受影响**（禁词表独立） |
| T-S28-21 | `scripts/run_recut_candidates.py` 的 `STYLE_SWITCH_WORDS` | **等于** `load_style_switch_words()`（兼容常量，不是第二份拷贝） |
| T-S28-22 | `match_selling_points()` 旧调用（只传 `strong`/`weak`） | **仍可工作**（`carrier` 默认走内置表） |

## 十二、2026-12-13 下午新增：**词库合并进 STD-005 + 解析化 + 参数外置**（prompt §29，RES-032）

> ⚠️ **本节是 03 交 04 的补测 proposal。03 未碰 `tests/`。**
> ⚠️ **本节【覆盖】§十/§十一 的旧断言** —— 架构已变（代码里不再存词）。
> ⚠️ **打分函数仍未进生产代码**（只做探针）⇒ 打分函数测试待其正式化后另补；
> **本节覆盖已落地的词库解析 + config 段**。

### AE. 架构变更（相对 §十一 —— **旧断言全部作废**）

| 项 | 旧（§十一） | **新（纯解析）** |
|---|---|---|
| `STRONG_SELLING_POINTS` | `dict[str, tuple[str, ...]]`（代码常量） | **已删** —— 改 `load_strong_selling_point_groups()` 从 md 解析 |
| `CARRIER_WORDS` / `WEAK_SELLING_POINTS` / `STYLE_SWITCH_WORDS` | 代码常量 | **已删** —— 改 `load_*()` 解析 |
| `_BUILTIN` / `_BUILTIN_COVER_FORBIDDEN` | 代码镜像 | **已删** |
| 解析失败 | 静默回退内置表 | **抛 `GlossaryError`**（`GlossaryError` 是**新增**异常类） |
| 词库源 | 代码 tuple | **STD-005 md**（§2「卖点分类」列 + §2.6 换款词表 + §4.5 封面禁词） |
| 打分参数 | 探针常量 | **`config.toml [steps.score]`**（`ScoreConfig`） |

### AF. 建议测试点

**AF-1 镜像已删（回归点 —— 最容易漏）**

| # | 场景 | 期望 |
|---|---|---|
| T-S29-1 | `liveclip.glossary` 模块 | **不再有** `STRONG_SELLING_POINTS` / `CARRIER_WORDS` / `WEAK_SELLING_POINTS` / `STYLE_SWITCH_WORDS` / `_BUILTIN` / `_BUILTIN_COVER_FORBIDDEN` 属性 ⇒ `hasattr` 全 False |
| T-S29-2 | `glossary.__all__` | 与实际导出**一致**（不含上述镜像名） |
| T-S29-3 | **全仓库只有一个词源** | 仓库内除 STD-005 外，**搜不到**卖点词列表（可 grep 断言） |

**AF-2 解析失败报错停（§29.3 第 3 条 —— 命门）**

| # | 场景 | 期望 |
|---|---|---|
| T-S29-4 | doc_path 指向**不存在的文件** | `load_glossary` **抛 `GlossaryError`**（**不返回空、不回退**） |
| T-S29-5 | doc_path 指向**空文件** | 抛 `GlossaryError` |
| T-S29-6 | doc_path 指向**没有「卖点分类」列**的 md | 抛 `GlossaryError` |
| T-S29-7 | md 里「卖点分类」列值**不在值域**（如写「材质」而非「强·材质」） | 抛 `GlossaryError`，**报错信息含该值与正词** |
| T-S29-8 | `load_cover_forbidden` 解析失败 | 抛 `GlossaryError`（**不返回内置表**） |
| T-S29-9 | `load_style_switch_words` 找不到 §2.6 | 抛 `GlossaryError` |
| T-S29-10 | 真实 STD-005 | 全部 `load_*()` **不抛异常** |

⚠️ **T-S29-4/7/8 是 ADR-037 最可能错的地方第 3 条的回归点** ——
静默回退会让「文档改了但词库没生效」无人察觉。

**AF-3 解析正确性（三个已踩过的坑）**

| # | 场景 | 期望 |
|---|---|---|
| T-S29-11 | **列号不硬编码** | md 的「错词」列在**第 4 列**时，变体仍能解析出来 |
| T-S29-12 | **子表标记行不重置表头** | §2.5 的 `**强·工艺**` 标记行之后的词**能**解析（回归：曾只解析出 13 词） |
| T-S29-13 | **表头判定看首格** | 备注列含「ASR 错词」字样的**数据行不被误当表头**（回归：三蒸九煮十八晒/螺钿/浮翠流丹 曾整段丢失） |
| T-S29-14 | 「卖点分类」列位置 | 与表头**一致**（不是固定第 2 列） |
| T-S29-15 | §2.6 换款词表 | 解析出 13 词；**不混入**卖点分类（§2.6 的分类列恒 `—`） |
| T-S29-16 | §4.5 封面禁词表 | 解析出 10 词；**不混入**卖点分类（值恒 `禁词`） |
| T-S29-17 | §2.4 纤维规范名（三列表） | **不报错**（无「卖点分类」列的表要跳过） |

**AF-4 纠偏 + 匹配（ADR-037 决策 3）**

| # | 场景 | 期望 |
|---|---|---|
| T-S29-18 | `correct_text("三针九煮十八晒")` | → `三蒸九煮十八晒` |
| T-S29-19 | `correct_text("罗甸工艺")` / `("螺甸工艺")` | → `螺钿` |
| T-S29-20 | `correct_text("浮翠留丹")` | → `浮翠流丹` |
| T-S29-21 | `correct_text("过合泥的涂层")` | → `过泥的涂层`（**含变体词**，非整词替换） |
| T-S29-22 | **纠偏后能命中强词** | 「三针九煮十八晒」→ 纠偏 → 命中强词「三蒸九煮十八晒」 |
| T-S29-23 | 未纠偏**命中不到** | 直接拿「三针九煮十八晒」去匹配强词 ⇒ **不命中**（证明纠偏是必需的） |

⚠️ **T-S29-23 是 ADR-037 最可能错的地方第 1 条的回归点** ——
若哪天把纠偏去掉，这条会红 ⇒ 合并就白做了。

**AF-5 `config.toml [steps.score]`**

| # | 场景 | 期望 |
|---|---|---|
| T-S29-24 | `load_step_config(config.toml, "score", ScoreConfig)` | 读出八维权重 |
| T-S29-25 | **权重合计 = 1.0** | 断言 `abs(sum(weights) - 1.0) < 1e-6` |
| T-S29-26 | **dataclass 默认值 == toml 值** | 三处默认（dataclass / toml / 探针 DEFAULT_WEIGHTS）**同步，防漂移** |
| T-S29-27 | 段缺失 | 用 dataclass 默认值（**不报错**） |
| T-S29-28 | **权重合计 ≠ 1.0** | 探针**报错停**（`SystemExit`），**不打分** |

## 十三、2026-12-13 下午新增：**归类原则 + 第 2 轮补词 + 值域加子类**（prompt §30，RES-033）

> 本轮改动**只碰词库文档 + 值域枚举**，**没动任何生产逻辑** ⇒
> 现有测试**不受影响**（pytest 仍全绿）。但**新词与新子类需要覆盖**，
> 否则「值域枚举加了子类」「类目词归对了」这类事没有回归点。

**AF-1 值域枚举加第 8 个强子类**

| # | 场景 | 期望 |
|---|---|---|
| T-S30-01 | `SELLING_POINT_CLASSES` 含 `强·文化故事` | 断言在元组内，且 `STRONG_SELLING_CLASSES` 长度 = **8** |
| T-S30-02 | **值域缺项会报错停** | 构造一份**故意漏掉** `强·文化故事` 的 STD-005 副本 ⇒ `GlossaryError`（**不静默忽略**）—— 这是 ADR-037 §29.2「值域定死」的核心保护 |
| T-S30-03 | `load_strong_selling_point_groups()` 分组 | 返回 **8** 个子类键，其中含 `文化故事` |

**AF-2 第 2 轮补词的解析结果（词数快照）**

| # | 场景 | 期望 |
|---|---|---|
| T-S30-04 | 强词总数 | **129**（改词前 111：+工艺 2 / 花型纹样 4 / 文化故事 12 = +18） |
| T-S30-05 | 弱词总数 | **34**（改词前 24：+10） |
| T-S30-06 | 载体词总数 | **25**（不变） |
| T-S30-07 | 强·工艺 含 `手工` `古法` | 边界决策：讲**做法** ⇒ 工艺 |
| T-S30-08 | 强·花型纹样 含 `花型` `纹样` `花纹` `图案` | 类目词 |
| T-S30-09 | 强·文化故事 含 9 个 + 3 个朝代词 | `非遗` `传承` `历史` `典故` `老字号` `百年` `祖传` `宫廷` `御用` + `宋代` `明清` `唐朝` |
| T-S30-10 | 弱词含 `腔调`（**不是** `有腔调`） | 单字覆盖「穿一种腔调」转述 |
| T-S30-11 | 弱词含 `中式` `审美` `场面` `传统` `复古` `国风` `禅意` `格调` `品味` `档次` | 虚形容词补录 |

**AF-3 三个边界的判定行为（子串命中 + 强词优先）**

| # | 场景 | 期望 |
|---|---|---|
| T-S30-12 | `match_selling_points(["传统中式"])` | 命中**弱**（`传统` + `中式`）⇒ 强占比 0 |
| T-S30-13 | `match_selling_points(["传统工艺叫扎染"])` | 命中**强·工艺**（`工艺`）⇒ **强词优先于弱词**（`传统` 不夺走）—— RES-033 §2.4 实测行为 |
| T-S30-14 | `match_selling_points(["纯手工"])` | 命中**强·工艺**（`手工`）⇒ 组 22 的关键行为 |
| T-S30-15 | `match_selling_points(["花型清晰度很高"])` | 命中**强·花型纹样** ⇒ 组 15 的关键行为 |
| T-S30-16 | `match_selling_points(["非遗的工艺"])` | 命中**强·文化故事** ⇒ 组 10 的关键行为（**证明新子类真进分，不只是枚举里有个名字**） |
| T-S30-17 | `match_selling_points(["能撑住场面"])` | 命中**弱**（`场面`）⇒ 组 6 的关键行为 |
| T-S30-18 | **空修饰仍中性** | `match_selling_points(["做工"])` ⇒ **未命中**（`做工` 不在任何表）—— 回归：T-S29 的「载体词 + 空修饰 = 中性」不被破坏 |

**AF-4 词库唯一权威源（回归）**

| # | 场景 | 期望 |
|---|---|---|
| T-S30-19 | `glossary.py` **不含任何词 tuple** | 源码里搜不到「非遗」「腔调」「花型」等**词本身**（只有**值域枚举** `强·文化故事`）—— 守住「代码不存词」 |
| T-S30-20 | STD-005 是唯一源 | 改文档即改词库（解析端无镜像可漂移） |

**AF-5 排名快照（探针产出，回归用）**

| # | 场景 | 期望 |
|---|---|---|
| T-S30-21 | 43 条候选的 Top10 组号 | **[42, 15, 3, 22, 18, 28, 24, 25, 6, 33]**（RES-033 §3.5） |
| T-S30-22 | Bottom10 组号 | **[13, 41, 30, 9, 44, 39, 7, 32, 40, 20]**（与 RES-032 相同） |
| T-S30-23 | **只有 3 组分数变** | 组 **15 / 22 / 10** 分数与基线不同，其余 40 组**完全相同** ⇒ 补词**精准**而非全面抬分 |
| T-S30-24 | 组 10 强占比 | 40% → 60%，名次 28 → 17（新子类生效的端到端验证） |

⚠️ **T-S30-21/22 是「快照」型断言** —— 后续词库迭代（3.0 自动迭代 📌 T42）
会改排名 ⇒ 届时**按 §红线「03 改实现导致测试红时整理 proposal 交回」处理**，
不要直接改断言。

## 十四、2026-12-13 下午新增：**`subcopy.run()` 的 `only_styles` 参数**（prompt §31，RES-034）

> 本轮生产代码改动只有一处（`run()` 多一个关键字参数 + 一处过滤），
> **现有测试不受影响**（pytest 仍全绿）。但**这个参数没有任何回归点** ——
> 组号口径一旦搞错（比如误转 0-based、或过滤位置放错），
> **会静默跑错组**（真实烧 LLM 钱），所以必须补测。

**AF-1 `subcopy.run(only_styles=...)` 的过滤行为**

| # | 场景 | 期望 |
|---|---|---|
| T-S31-01 | `only_styles=None` | **全跑**（与改动前行为完全一致 ⇒ 回归点） |
| T-S31-02 | `only_styles=[3, 15, 18, 22, 42]` | **只留这 5 组**（`style_index` 精确匹配） |
| T-S31-03 | **过滤位置** | 断言过滤发生在**孤组过滤之后** ⇒ 孤组仍然被丢弃并落 `orphan_groups.json`（**不能因为筛了就跳过孤组判定**） |
| T-S31-04 | **口径不重排** | 传入 `[42]` ⇒ 产出 `style_index == 42`，**不是 0**（防 0-based 误转） |
| T-S31-05 | **不重排顺序** | 传入 `[22, 3]` ⇒ 产出仍是**升序**（`style_index` 排序），**不是按传入顺序** |
| T-S31-06 | 组号不存在 | `only_styles=[999]` ⇒ **`HardFailure`**（不是静默跑 0 组、不是静默跑全部） |
| T-S31-07 | 空列表 `[]` | 语义 = **筛不出任何组 ⇒ HardFailure**（与 999 同理；**注意 `None` 与 `[]` 语义不同**） |
| T-S31-08 | **聚类口径不变** | 同一输入下，`only_styles=None` 与 `only_styles=[全部组号]` 产出的**每个组的 content 完全相同**（证明过滤只减工作量、不改产出逻辑） |

**AF-2 `run_step.py --only-styles` 的参数解析**

| # | 场景 | 期望 |
|---|---|---|
| T-S31-09 | `--only-styles 42,15,3` | ⇒ `[42, 15, 3]`（逗号分隔 → `list[int]`） |
| T-S31-10 | `--only-styles "42, 15, 3"` | ⇒ `[42, 15, 3]`（容忍空格） |
| T-S31-11 | `--only-styles 42,,15` | ⇒ `[42, 15]`（跳过空段） |
| T-S31-12 | `--only-styles 42,42,15` | ⇒ `[42, 15]`（**去重**，不重复跑、不重复付费） |
| T-S31-13 | `--only-styles abc` | ⇒ **HardFailure**「不是整数」 |
| T-S31-14 | `--only-styles ""`（空串） | ⇒ `None`（= 不筛） |
| T-S31-15 | `--only-styles` 未传 | ⇒ `None`（= 不筛） |
| T-S31-16 | **非 subcopy 步骤 + `--only-styles`** | ⇒ **HardFailure**「只支持 subcopy 步骤」（防「传了没效果还以为筛过了」） |

**AF-3 数据源布局（回归，防回退到旧布局）**

| # | 场景 | 期望 |
|---|---|---|
| T-S31-17 | `Workspace.segments` 路径 | = `data/sessions/<id>/segments`（**2.0 场次内聚**，ADR-018 决策 9 方案 B）—— **不是** `data/segments/` |
| T-S31-18 | `subcopy.run()` 读的三个文件 | 断言只读 `analysis_llm.json` / `transcript.json` / `plan.json`（**不读** `dense.json` / `analysis.json` / `analysis_seg*.json`）—— 21-style 旧数据不得混入 |
| T-S31-19 | **切组口径与打分一致** | 断言 `config.toml [steps.subcopy]` 的 `group_gap_seconds` / `max_group_duration` 与打分探针（`probe_scoring.py`）用的是**同一组值**（50.0 / 60.0）⇒ `style_index` 口径才可比 |

**AF-4 Top5 文案产出快照（RES-034）**

| # | 场景 | 期望 |
|---|---|---|
| T-S31-20 | 5 组产出 | `copy.json` 恰 **5** 条，`style_index` = `[3, 15, 18, 22, 42]` |
| T-S31-21 | **组号口径端到端** | 断言产出的 `style_index` **集合** == 打分 `quality_score.json` 的 Top5 `group_id` 集合（**跨产物口径一致**） |
| T-S31-22 | 封面禁词 | 5 条 title **零命中**（STD-005 §4.5）⇒ `risk_flags` 全空 |
| T-S31-23 | basis 越界 | 16 条 basis **零越界**（落组区间内） |
| T-S31-24 | 标题长度 / 话题数 | 全部 ≤ `title_max_chars`（40）/ 在 `hashtag_min~max`（2–5）内 |
| T-S31-25 | **组 3 超时标注** | 断言组 3 的成片时长 **62.31s > 60s** 且质检档为 ❌（**回归点**：改阈值/改闸门后此断言会红 ⇒ 届时按「03 改实现导致测试红 → 整理 proposal 交回」处理，**不要直接改断言**） |

## 八、边界

- 03 **不写、不改** `tests/` 下任何文件（项目约定：03 只写实现，测试归 04）。
- 本 proposal 只是**建议清单**，**不构成阻塞** —— 03 的门禁（ruff / mypy / pytest）已绿。
- 补测完成后再回头跑一次 §12.5「等配额」的真跑验证（见 `docs/README.md` **T36**）。
