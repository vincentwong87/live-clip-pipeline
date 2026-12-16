# Prompt：2.0 单测补课（交 04，测试类，用 Flash 模型）

> 2.0 代码已全部闭环（任务一~十，commit `b4e6c9a`→`fff5d33`，均在 `release/V2.0`）。
> 本 prompt 把散落 4 处的单测清单（RES-046 §2.7 / RES-048 §7 / §8.9 / §8.11 / §8.12）**去重、纠正、归并**成一份，按测试文件分派。
> 你只写测试，**不碰实现**。若测试暴露实现 bug，整理成 proposal 交回 02，不自己改实现（见红线）。

---

## 背景（2.0 收尾，单测是最后一块）

2.0 主链路（recut 选片线）已完成端到端验证，代码侧闭环。按「后续迭代改代码必须同步改测试」的规矩，2.0 新增的模块/函数补单测。现有 `tests/` 16 个文件全是 1.0 的，以下 7 个文件需**新建**。

**测试分层**（沿用现有约定，见 `test_steps.py` 头部注释）：
- 纯函数层：不碰 ffmpeg、不碰真实视频、不碰网络/LLM，**直接 import 断言**；
- 步骤层：用 `conftest.py` 的 `make_video` 合成素材跑完整步骤；
- 外部依赖层（真实回放/飞书/LLM/开拍）**不进 CI** —— 一律 mock 或跳过。

---

## 文件范围（白名单：只碰这些，清单外别找；按任务 grep 定位，不全读）

> 读法：先 grep 定位函数名/行号，再 `Read` 带 `offset/limit` 只读那一段。**不要 `Read` 整个文件**（cover.py 1500+ 行、run_batch.py 1000+ 行）。

| 文件 | 定位（grep 关键词） | 读它干嘛 |
|---|---|---|
| `src/liveclip/core/memguard.py` | `def classify_tier` / `def resolve_tier` / `def tier_settings` / `def check_asr_memory` / `def detect_total_memory_gb` | memguard 单测对象 |
| `src/liveclip/core/match_result.py` | `def load_match_result` / `def dedup_dropped_group_ids` | dedup 消费唯一口径 |
| `src/liveclip/steps/scoring.py` | `def run` / `verdict` / `over_n` / `unmatched` / `final_score` | 拆筐 + 正式化 + 未命中词 |
| `src/liveclip/steps/match.py` | `def _select_groups`（650 行） | 硬淘汰过滤（故障/孤组不进 TopN） |
| `src/liveclip/trim15.py` | `def match_level`（112）/ `def split_trim_ranges`（322）/ `def plan_trim_windows`（212）/ `def merge_trim_ranges`（293） | 命中判据两级 + 去重叠 |
| `src/liveclip/steps/trim15concat.py` | `def run` / `dedup_dropped_group_ids` / `split_trim_ranges` / `trim_report.json` | dropped 组不切 + 报告留痕 |
| `src/liveclip/cover.py` | `fields_for_category`（475）/ `_normalize_category`（596）/ `infer_category_hint`（577）/ `build_vision_prompt`（718）/ `extract_visual_attrs`（895）/ `build_cover_prompt_from_attrs`（1070）/ `locate_torso_frame`（1188）/ `pick_frame`（1462）/ `resolve_cover_reference`（160） | 品类四档 + 套装 + 分层判据 + 时间轴 |
| `scripts/run_batch.py` | `def _check_resume_match_mode`（562）/ `def _publish_gate_state`（625）/ `_recut_tail`（约 734 起）/ `GATE_MATCH_LABEL` / `GATE_PUBLISH` | 编排层 + D-2 关口 |
| `scripts/run_upload_prepare.py` | `def _evaluate_release`（338） | AI 质检自动放行判据 |
| `scripts/run_package.py` | `--max-items` / `_load_items_from_recut` / `_matched_skus` | 出片口径 + max-items |
| `scripts/run_cover.py` | `_matched_skus` / `_matched_cover_secs` / `--mode` | 封面口径 + 时间轴 |
| `src/liveclip/burn.py` | `setsar` / `scale` | SAR 修复回归 |
| `config.toml` | `[steps.grouping]`（564 行）/ `[steps.match]` / `[steps.gate]` | 配置源（分组三参数 / match 默认档 / 放行判据） |

参考：现有测试 import 风格 = `from liveclip.xxx import ...`（`liveclip` 是包名）；`tests/conftest.py` 有 `make_video` fixture（imageio-ffmpeg 合成素材，CI 离线可跑）。

---

## ⚠️ 纠正 4 处过时点（RES-048 §7 是早期写的，代码已变）

照抄 §7 会写出「测一个已删除文件」的用例，务必按下面最新口径写：

| §7 原条目 | 过时原因 | 最新口径（照这个写） |
|---|---|---|
| 第 3、4 条「`probe_scoring.py --session` 路径」 | `scripts/probe_scoring.py` **已删**（任务二正式化搬迁进 `steps/scoring.py`） | 测 `steps/scoring.py` 的**搬迁等价性**（阈值/权重/词库一字未改）+ `run_batch` scoring 步调 `scripts/run_step.py scoring` |
| 第 12、14 条「`--category` 只透传 cover / 不给则 cover 硬失败」 | `--category` **已退役**（任务八：品类 = M4 视觉自判） | 测 `run_batch`/`run_cover` **无 `--category` 参数**；cover 不传 category 不硬失败、靠 `infer_category_hint` + M4 自判 |
| 第 13、18 条「`--max-items` 透传 package 与 cover / run_cover 截断 targets」 | cover **已移除 `--max-items`**（任务三：封面跟成片走） | 测 `--max-items` **只透传 package**；cover 不接该参数、targets = 有 `_packaged` 成片的条目 |
| 第 22 条「trim15concat 切组参数与 subcopy 一致」 | 切组三参数**收敛到 `config.toml [steps.grouping]`**（任务五） | 测 `scoring`/`subcopy`/`trim15concat` **都读 `[steps.grouping]` 同一组值**（`gap_seconds`/`max_group_duration`/`min_selling_points`），不再有步骤段重复值 |

---

## 单测清单（7 个文件，按优先级）

### 🔴 P0（核心逻辑，先做）

#### 1. `tests/test_scoring.py` —— 拆筐 + 正式化 + 未命中词

- **拆筐**：`duration_over_n`（原 `over_n`）是**纯展示字段**，`duration > max_group_duration` 的组**不降分**（`final_score == quality_score`）；`verdict` 只有 `❌ 故障`（黑帧/静音）与 `❌ 孤组`（卖点并集 < min_selling_points）两档硬淘汰，**无「时长超 N」淘汰档**。
- **硬淘汰过滤**（`match._select_groups`，match.py:650）：取 `top_n` 前**先过滤** `verdict ∈ {❌ 故障, ❌ 孤组}`；超时组（`duration_over_n=True`）**可进**；候选不足 `top_n` 时**不回填**淘汰组。
- **正式化搬迁等价**：`steps/scoring.py` 的权重（8 维，合计 1.0）、阈值、词库加载与 ADR-036 第一轮校准值**逐字一致**（这是红线——搬迁 diff 只该有管道/配置读取，不许改数值）。
- **未命中词**：`unmatched_words.json` = `[{word, count}]`，按 count 降序、word 升序。

#### 2. `tests/test_match_result.py` —— dedup 消费唯一口径

- `dedup_dropped_group_ids`：正确解析 `match_result.dedup.dropped` 组号；`dedup` 块缺失/损坏/无 `dropped` 字段 ⇒ 返回空集（不抛错）。
- `load_match_result`：缺失文件/损坏 JSON 的行为（不静默，也不崩——按实现口径断言）。

#### 3. `tests/test_trim15.py` —— 命中判据两级 + 去重叠

- `match_level(word, text)`：`2` = 严格命中（整词子串）；`1` = 宽松命中（按中文助词 的/地/得/了/是/和/与 切开后各段都在句里）；`0` = 不命中。重点用例：`四锦角踝的一个面料` 对卖点词 `四锦角踝的面料` ⇒ 严格不命中、宽松命中（**转述不是摘抄**）。
- `split_trim_ranges`：输入两两重叠的窗口 ⇒ 输出无重叠（同一段不会被播两遍）；边界（相邻不重叠不拆）。
- `plan_trim_windows` / `merge_trim_ranges`：窗口在组区间内、`_snap_start`/`_snap_end` 吸附句边界。

#### 4. `tests/test_cover.py` —— 品类四档 + 套装 + 分层判据 + 字段归属 + 时间轴

- **`fields_for_category`**：上装 8 / 连体 10 / 下装 7 / 套装 11 字段；非法品类（如 `"外套"`）⇒ 抛 `CoverError`。
- **`_normalize_category`**：认 `上装/连体/下装/套装`；未知/空 ⇒ 空串（不抛）。
- **`infer_category_hint`**：只取 `video_description` **首句**（group17 首句是上衣、末尾「连衣裙」不得误判连体）。
- **hint 优先级**（`_CATEGORY_HINT_KEYWORDS` 顺序）：`上衣+长裤套装`→套装、`上衣加半裙`→套装、`旗袍+外套`→连体（外搭判主件）、`连衣裙加外套`→连体、`香云纱裤`→下装、`衬衫`→上装。
- **`extract_visual_attrs` 字段归属校验**：自判 `category=下装` 却返回 `sleeve` ⇒ 标 `category_issues` 并**忽略该字段**（不进 `values`/不进 prompt）；`category=""` ⇒ 不抛、按上装 8 字段兜底 + `category_issues` 标异常。
- **`build_cover_prompt_from_attrs` 分派**：下装保真清单含 `length/waist/leg`、**无** `collar/placket/sleeve/fastening`；上装反之；套装 11 字段全含且呈现要求含「完整一套/不能只画半身」；空 category 兜底上装。
- **套装字段口径覆盖**（`_CATEGORY_FIELD_DESC_OVERRIDES["套装"]`）：`color`（两件主色分开）、`silhouette`（整套整体廓形）、`hem`（上衣下摆+下装裤脚/裙摆）。
- **`locate_torso_frame` 分层判据**：返回 `(frame, frame_type)`，`frame_type ∈ {人台/挂拍/展开/其他}`；全无合格帧 ⇒ `(None, None)`；边界口径（手扶衣架/捏边角、背景有其它衣物**不算排除**）。
- **`pick_frame` 时间轴**：只认**成片**时间轴的 `cover_sec`，**不再接受 `cover_frame`**（无帧号→秒换算路径）。
- **`resolve_cover_reference`**：含 `/` 款号（`101-ZLC26506/ZLC26505`）经 `index.json` 的 `sku→file` 映射解析到 `101-ZLC26506_ZLC26505.jpg`；普通 sku 与不存在 sku 行为不变。

### 🟡 P1（编排层，次做）

#### 5. `tests/test_orchestration.py` —— run_batch 编排 + D-2 关口 + resume 校验

- **双线步骤序**：`--line recut` = ADR-044 决策 1 顺序（`recut_candidates → subcopy → scoring → match → trim15concat → package → cover → upload_prepare`）；`--line preselect` = 改造前序列；两条线**前半段相同**。
- **关口**：llm 档 ⇒ match 后**无** `GATE_MATCH_LABEL`；manual 档 + 无 `--apply-labels` ⇒ match 后停「款号标注」；manual 档 + 有 `--apply-labels` ⇒ 不停 + match 命令带 `--apply-labels`；`--apply-labels` **只透传 match**。
- **参数透传**：`--max-items` **只透传 package**（cover 不接）；`--resume-from` 可选名含 5 个新步名（`recut_candidates`/`subcopy`/`scoring`/`match`/`trim15concat`）。
- **match 默认档 llm**（`MatchConfig().mode == "llm"`）：config 无 `[steps.match]` 时 load 默认 llm。
- **D-2 AI 质检 role**（`_evaluate_release`，run_upload_prepare.py:338）：
  - 机械层（verdict ∈ forbid / 款号 needs_confirm 或空 / no_match / 缺封面 / 缺清单条目 / 缺组号映射 / 停线）任一不过 ⇒ `manual`；
  - 主观层（verdict == `pass_verdict`，默认 `✅ 自动放行`）不过 ⇒ `manual`；
  - 全过 ⇒ `auto` + 空 reasons；`[steps.gate]` 配置值改动**能改变结果**（不硬编码，红线 5）。
  - `_publish_gate_state`（run_batch.py:625）：全 auto ⇒ 不停；有 manual ⇒ 停；报告缺失/无条目/无 release 字段 ⇒ **保守停**。
- **resume mode 校验**（`_check_resume_match_mode`，run_batch.py:562）：`--resume-from {match(仅 manual 段2 --apply-labels), trim15concat, package, cover, upload_prepare}` 时，盘上 `match_result.json.params.mode` ≠ 当前 `config.toml [steps.match].mode` ⇒ 报错；`params.mode` 缺失 ⇒ 报错；`--resume-from match` 未给 `--apply-labels` ⇒ 放行（可切档重跑）。

### ⚪ P2（外围回归，最后做）

#### 6. `tests/test_memguard.py` —— 内存分级（RES-046 §2.7，10 条，照抄即可）

1. `classify_tier` 边界：7.99→low / 8.0→mid / 16.0→mid / 16.01→high
2. `classify_tier(0)` / 负数 ⇒ 抛 `ValueError`
3. `resolve_tier` 优先级：CLI > env > 自动探测；非法值抛 `ValueError`
4. `tier_settings("low")` = `(2, 90.0, "ultrafast")`
5. `tier_settings("mid") == tier_settings("high")` 的 chunk/preset = `(180.0, "veryfast")`
6. `tier_settings("xxx")` ⇒ 抛 `ValueError`
7. `check_asr_memory(3.0)` ⇒ 抛 `MemoryGuardError`，消息含 `"3.0 GB"`
8. `check_asr_memory(4.0)` ⇒ 通过（边界含）
9. `detect_total_memory_gb()` ⇒ 返回 > 0 浮点（真机跑）
10. tier 透传：`_apply_mem_tier(steps, "low")` 只给 `run_step` 命令追加（不给别的步）

#### 7. `tests/test_burn.py` —— SAR 修复回归

- `burn.py` 两路 `scale` 后带 `setsar=1` ⇒ 原片与封面图 SAR 不一致时**不再**触发 concat 参数不匹配（任务七踩坑，group 成片烧帧）。

---

## 红线（04 只写测试，不碰实现）

1. **不碰实现**：只写 `tests/test_*.py`。若测试暴露实现 bug（断言失败且确认是实现错，不是测试错），**不改 `src/`/`scripts/`**，整理成 proposal（哪个函数、期望 vs 实际、复现步骤）交回 02。
2. **不调网络/LLM/开拍**：纯函数层用 import 断言；需要 LLM 返回的地方用 mock/固定 fixture；外部依赖不进 CI。
3. **不改 ADR/文档**：测试注释可引用 RES 编号，但不落 ADR、不改 spec/README。
4. **账本不删不改**：`data/ledger/` 是已发事实账，测试不得写它（用 tmp_path fixture）。
5. **不跑真 pipeline**：编排层测试用 mock 或构造的步骤列表断言，不真跑 `run_batch`（避免烧豆）。

---

## 交付清单

- [ ] `tests/test_scoring.py`（P0）
- [ ] `tests/test_match_result.py`（P0）
- [ ] `tests/test_trim15.py`（P0）
- [ ] `tests/test_cover.py`（P0）
- [ ] `tests/test_orchestration.py`（P1）
- [ ] `tests/test_memguard.py`（P2，照 RES-046 §2.7 抄）
- [ ] `tests/test_burn.py`（P2）
- [ ] `pytest tests/` 全绿（含既有 16 个文件，不回归）
- [ ] 若暴露实现 bug：proposal 清单（交 02）
