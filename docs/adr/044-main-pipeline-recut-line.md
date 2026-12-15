# ADR-044 — 2.0 主链路后半段 = recut 选片线（subcopy→scoring→match→trim15+concat→package→cover）

**状态**：accepted（2026-12-15）
**日期**：2026-12-15
**决策者**：用户（2026-12-15 定「可以，测试重点测 llm 档」，四问按 02 推荐拍板）
**关联**：[ADR-018](018-pipeline-orchestration.md)（run_batch 编排层）、[ADR-035](035-subclip-splitting-and-dense-verdict.md)（续切）、[ADR-036](036-scoring-ranking-instead-of-gate.md)（八维打分）、[ADR-038](038-llm-visual-one-shot.md)（match 三合一）、[ADR-043](043-visual-description-authority.md)（画面描述接线）、[RES-046](../research/046-e2e-rerun-memguard.md)（端到端真跑）、[RES-021/022/023](../research/)（recut 线分步验证）
**影响范围**：`scripts/run_batch.py`（编排层后半段改造）、`scripts/run_recut_candidates.py` + `scripts/probe_scoring.py`（探针 session 化 + 正式化）、`src/liveclip/trim15.py` + `src/liveclip/concat.py`（精剪成片串 step）

---

## 背景

端到端验证（RES-046）只真跑通了**前半段**（download → preselect），后半段未验。核 `run_batch.py` 编排层，发现后半段（copy → package → cover → upload_prepare）仍是 **1.0 的 preselect 线**，2.0 的 **recut 选片线**整条未进编排层。这不是「三个断点」能概括的，是**整条后半段架构没跟上 2.0 实现演进**。

**证据链**（逐文件核代码，非推测）：

| # | 证据 | 结论 |
|---|---|---|
| 1 | `run_batch` 的 STEP_COPY = `run_copy.py`，走 `copy.py` 的 **1.0 款级口径**（读 `preselect.json` + `analysis.json`），非 2.0 的 `subcopy`（组级，gap 聚类，读 `subclips.json` + `transcript.json`） | 文案生成走错世代 |
| 2 | match 的输入是 `recut/<id>/scoring/quality_score.json`（recut 线产物），但 run_batch 无 scoring 步 | match 无输入来源 |
| 3 | `run_recut_candidates.py` / `probe_scoring.py` 仍硬编码 `evidence/028` + `recut/s25`（**探针路径**），未 session 化 | recut 线脚本还是验证态 |
| 4 | package 缺 `--recut-session`、cover 缺 `--config --category --vision` | 打包/封面走 1.0 口径 |

其中 `copy.py` 头部注释明写「两个世代并存（2.0 绞杀者约束）」——1.0 款级 vs 2.0 相邻组级。run_batch 目前串的是 1.0 世代。

## 决策

### 决策 1：2.0 完整主链路 = 前半段共用 + 后半段 recut 线

```
前半段（共用，RES-046 已真跑通）：
download → segment → cut → prescreen → asr → analyze
        （产出 analysis_llm.json / transcript.json / plan.json）

后半段（recut 选片线，2.0，本轮串进 run_batch）：
subclip（续切 → subclips.json，ADR-035）
→ recut_candidates（重切候选素材 group<NN>_素材.mp4 + 质检清单，0 豆 0 LLM）
→ subcopy（聚类分组 + 组级文案 copy.json，gap≤50，RES-022）
→ scoring（八维打分 quality_score.json，ADR-036）
→ match（款号 + 封面帧 + video_description，ADR-038）
→ trim15 + concat（15s 精剪成片，RES-023）
→ package --recut-session（打包成片 + copy.json 文案 + match 款号）
→ cover --category（封面，ADR-041）
→ upload_prepare【关口2】
```

### 决策 2：match 的位置 = scoring 之后、trim15 之前

match 的输入是 `scoring/quality_score.json`（组号口径 = `group_id`），**不是** preselect.json。所以「match 插 preselect 后」的说法不成立——match 属于 recut 线，插在 scoring 之后、精剪成片之前。

### 决策 3：match 默认档 = manual（生产零 LLM），llm 档用于端到端全自动验证

- `match.mode = manual`（生产日常档，零 LLM，款号人标注）——沿用「manual 默认」口径。
- `match.mode = llm`（M4 视觉自动判定款号 + 出 video_description）——**本次验证重点测 llm 档**（要验 match 视觉识别 + ADR-043 画面描述全链路）。

### 决策 4：关口设计（match 两档在编排层的不同行为）

- **llm 档**：match 一次跑完（模型自动判定款号），无额外关口，紧跟 scoring 之后自动跑。
- **manual 档**：match 段1 出待标注清单（`match/manual_pending.json`）→ 停在关口1（人标款号）→ match 段2 `--apply-labels` 回填 → 继续。

具体编排（两段 + 中间关口 + `--resume-from`）由 03 按 run_batch 现有关口机制实现，**语义按本决策定死，实现点到为止**。

### 决策 5：category 来源 = 人传（ADR-041 已定）

`cover --category` 品类（上装/连体/下装）人传，**本轮不做** llm 档从 match/飞书反查（ADR-041 决策已写「品类来源另议，暂不接飞书」）。run_batch 补 `--category` 参数入口，默认值交人显式传。

### 决策 6：preselect 线保留为 1.0 兜底，不删

preselect 线（chat_analysis → merge → resegment → preselect → copy 款级 → package 1.0 口径）**保留不删**，作为 1.0 兜底。2.0 主链路走 recut 线。两条线并存是「绞杀者约束」（plan §3.5）的预期状态，1.0 线下线单独评估。

## supersede

- [ADR-018](018-pipeline-orchestration.md) 中「run_batch 后半段 = preselect 线」的编排：后半段改走 recut 线（本 ADR 决策 1）。
- 台账 T59 的「三个断点」表述：升级为「recut 线整体未进编排层」（本 ADR 决策 1 的完整定义）。

## 最可能错的地方

**recut_candidates 与 subcopy 的「切组」是否重复**：两者都从 analysis_llm.json 的 dense 话题单元切组（gap≤50），一个产出组素材 mp4（recut_candidates）、一个产出组级文案（subcopy）。若各自独立切组，`style_index` 可能对不上——须确认两者用**同一个**生产函数（`parse_dense_units` + `group_dense_units_into_adjacent_groups`）保证组号一致。**03 实现前先查证这一点**。

**subcopy 输入矛盾**：`subcopy.py` 头部注释写「读 analysis_llm.json」，`copy.py` 头部表格写「2.0 读 subclips.json（不再读 analysis_llm.json）」——两处文档不一致，须 03 以**代码实际读取**为准，修正注释。

**scoring 正式化的前提**：`probe_scoring.py` 自注「刻意不落 src/，等 review 分数合理再正式化」。八维打分口径已由 ADR-036 定案，但「分数合理性 review」是否完成需 03 确认——若未 review，报回来不擅自正式化。

## 验证方式

- **dry-run 先行**：`run_batch --dry-run` 打印完整步骤序列，人过目确认 recut 线顺序正确再真跑。
- **llm 档端到端**：重点验证 match 视觉识别（款号 + video_description）→ trim15+concat 精剪 → package --recut-session → cover --category 全链路，款号非空、画面描述非空（ADR-043 接线生效）。
- **manual 档**：验证关口1 标款号 → `--apply-labels` 回填 → 继续链路。

## 不在本 ADR 范围内

- 1.0 preselect 线下线（后续迭代）。
- category 从 match/飞书反查（ADR-041 已搁置）。
- scoring 分数口径的重新 review（若 03 发现未 review，报回 02 处理）。
