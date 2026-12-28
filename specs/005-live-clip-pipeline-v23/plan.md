# 005 — 直播切片流水线 2.3 实施计划

**状态**：收尾完成（2026-12-28）—— ADR（051/052/053/054）+ spec v0.5 已定稿；03 开发完成（benchmark 四层 + CSV 批量标 + style 一等公民 + 门禁 SOP + L4 反例 + copy.json 重建）；**真标 gold（人）已标完 + 门禁化验收已做 + S-4 回退演练已做**（见 RES-052 / RES-053）
**日期**：2026-12-27
**本文件讲 how**。what/why 见 [spec.md](spec.md)；决策论证见 [docs/adr](../../docs/README.md)；未决项台账见 [docs/README.md](../../docs/README.md)。

---

## 1. 目标与范围

**做什么**：给主链路建一把「固定的尺」——评测集 + 人审 gold **四层**（选片/词库/表达/精剪对错，ADR-054）+ run&diff 报告 + **门禁 warning 形态**（改参数必跑、留档、不阻断），让改打分 / 阈值 / 词库 / 剪辑参数 / 风格的改动前后可客观比较；同时收口 2.1 遗留**最小集**（T69 + S-2 / S-4 / S-7 验收补齐；包 B / 包 C / 打分一致性 / S-3 **延 3.1**、S-6 **延 3.0**）。

**交付包**（spec §4 + §8 优先级，用户 2026-12-27 收缩为最小集）：

| 批次 | 包 | 一句话 | 设计定案 |
|---|---|---|---|
| **2.3 交付（仅 P0 最小集 + gold 四层 + 门禁 warning）** | 包 A 评测集 | manifest 版本化 + 场次索引 + 增量加入约定 | [ADR-051](../../docs/adr/051-benchmark-evaluation-system.md) |
| 2.3 | 包 B gold 标注 | **四层**人审真值（L1 选片 / L3 词库 / L2 表达 / L4 精剪对错），CLI + CSV 批量标完成 | [ADR-054](../../docs/adr/054-gold-layering-and-gating.md) 决策 1 |
| 2.3 | 包 C 对比评测 | 一条命令出报告（md+json）+ 基线快照 + 隔离 + style 一等公民 | ADR-051 决策 4/5/6 + ADR-054 决策 3 |
| 2.3 | 门禁 warning 形态 | `run --baseline` 出 diff、改参数必跑、留档、不阻断 | ADR-054 决策 4 |
| 2.3 | T69 | trim15 输入口径对齐 match scoring 候选集 | §6.5 |
| 2.3 | 验收补齐（不依赖新账号） | S-2 真标 L3 gold / S-4 回退演练 / S-7 dense e2e 冒烟（S-6 延 3.0） | §6.5 |
| **⏸ 延 3.1** | 打分一致性 | 打分 vs 人工观感对照 + 可复现加固 + 增量场次演练 | ADR-036 + §6.4 |
| ⏸ 延 3.1 | 包 B 品类异常 | 异常清单 + 归因二分 | [ADR-052](../../docs/adr/052-category-anomaly-list.md) |
| ⏸ 延 3.1 | 包 C 表达资产 | 资产化到 config + 每场候选清单 | [ADR-053](../../docs/adr/053-expression-assetization.md) |
| ⏸ 延 3.1 | S-3 配置层验证 | 换账号只改配置不改代码 | §6.5 |
| ⏸ 延 3.1 | 场次扩充 + 指标扩展 | 新素材（含快手回放）+ dropped 率/卖点句保留率监控 | spec §8 |

**不做什么**（Non-Goals，spec §5）：2.3 不改主链路、不产新片；评测不调开拍。**3.0 = 快手回放 → 切片 → 多平台短视频带货**（下载 / 剪辑 / 上传，商品搬家待评）；多语言 / 多账号矩阵 / 效果归因 / 自动调权 / 多款合集等不影响 3.0 目标的事项延 3.1 / 4.0。

**验收标准**：spec §6 S-2.3-1~11（唯一权威，不在此复述；已随 spec v0.5 同步：S-2.3-6 门禁改 warning 形态纳入 2.3、新增 S-2.3-11 精剪层、S-2 回 2.3、S-6 延 3.0；其中 S-2.3-4 打分一致性 / S-2.3-7 包 B / S-2.3-8 包 C 延 3.1）。

**执行载体原则（[STD-010](../../docs/standards/010-carrier-independence.md)，强制）**：标注 / 评测 / 报告都必须能脱离 AI 界面用 CLI 跑（ADR-051 决策 4），AI 只是驱动 CLI 的可选便利。

## 2. 业务架构（benchmark 数据流）

```
手工下载回放（不限于 TikTok，含快手等）
  → 手工走现有 e2e 主链路跑通（复用 2.1 recut 线，不改）
  → 挑选部分场次 → benchmark init 建 manifest 版本（append-only）
  → benchmark label 人审标注（L1 选片 / L3 词库 / L2 表达 / L4 精剪对错，可中断续标 / CSV 批量标）
  → 改代码/参数（打分 / 阈值 / 词库 / 剪辑 / 风格）
  → benchmark run 对比评测（只读生产产物，不写账本 / 不发布 / 不调开拍）
  → benchmark report 出报告（md + json：通过 / 退化 / 不可判）+ 基线快照
```

环节职责表：

| 环节 | 输入 | 输出 | 详见 |
|---|---|---|---|
| init | 场次产物目录（sessions + recut） | manifest 新版本 | ADR-051 决策 2 |
| label | 生产产物（scoring/quality_score、unmatched_words、copy、trimmed 成片） | gold 四层标注文件 | ADR-054 决策 1 |
| run | manifest + gold + 当前代码/配置 | 指标 json + 报告 + 基线快照 | ADR-051 决策 4/5 |
| report | 指标 json | 人读 md（结论三元） | ADR-051 决策 4 |

## 3. 技术架构（模块边界）

沿用 003 分层（CLI 薄壳 → 步骤层 → 原语层 → 横切）。2.3 新增能力落在 **CLI 薄壳 + 独立 benchmark 模块**，**不新增步骤、不插入主链路**（评测是「旁观者」，不改产出行为）。

### 3.1 新增/改造模块

| 模块 | 落点 | 一句话职责 | 依据 |
|---|---|---|---|
| benchmark CLI | `scripts/benchmark.py` | `init / label / run / report` 四子命令，唯一入口 | ADR-051 |
| manifest 读写 | `src/liveclip/benchmark/manifest.py` | 版本化清单 append-only | ADR-051 决策 2 |
| gold 标注 | `src/liveclip/benchmark/label.py` | 四层标注读写 + CSV 批量标 + 中断续标 | ADR-054 决策 1 |
| 评测内核 | `src/liveclip/benchmark/eval.py` | 三层指标计算（确定性优先）+ LLM 文案评分 | ADR-051 决策 5/6 |
| 报告生成 | `src/liveclip/benchmark/report.py` | md + json 报告 + 基线 diff | ADR-051 决策 4 |
| 候选集读取 | `src/liveclip/core/match_result.py` | 新增 `kept_group_ids()`（现只有 dropped） | §6.5 T69 |
| trim15 口径对齐 | `src/liveclip/steps/trim15concat.py` | 保留组 = match kept，弃「全量聚类 − dropped」 | §6.5 T69 |

> ⏸ 包 B/C 实现模块（品类异常收集 `cover.py` 旁挂、表达资产化 `copy.py`/`cover.py` 改读 config）**延 3.1**，方案见 ADR-052/053，不列入 2.3 模块表。

### 3.2 关键接口签名（只写签名，实现交 03）

```python
# benchmark/manifest.py
def load_manifest(root: Path) -> Manifest
def add_version(root: Path, session_ids: list[str], note: str) -> str  # 返回新版本号

# benchmark/label.py
def load_gold(version_dir: Path, layer: str) -> list[dict]
def write_gold(version_dir: Path, layer: str, rows: list[dict]) -> None

# benchmark/eval.py
def run_eval(version_dir: Path, baseline_dir: Path | None) -> EvalResult

# benchmark/report.py
def render_report(result: EvalResult) -> tuple[Path, Path]  # (md, json)

# core/match_result.py
def kept_group_ids(recut_dir: Path) -> set[int] | None  # dedup.kept（list[int]）；match 没跑/无 kept 字段 → None；kept 空列表 → 空集
```

### 3.3 评测隔离

评测全程**只读**生产产物，不写生产目录；不写账本、不真发布、不调开拍。隔离判据：评测前快照生产产物 hash，评测后比对一致（ADR-051「最可能错的地方」第 2 条）。

## 4. 技术栈选型

| 用途 | 选型 | 说明 |
|---|---|---|
| benchmark 数据（manifest/gold/报告） | JSON 文件（`data/benchmark/`，不入库） | 沿用「文件不用 sqlite」先例（ADR-046），`data/` 已 gitignore |
| 评测指标 | 纯本地确定性计算 + 可选 LLM（复用 MiniMax-M3.1-Flash） | 确定性优先；LLM 只补文案层，带预算上限 |
| 新增第三方依赖 | **无** | 依赖准入 STD-001：不加新依赖 |

## 5. 领域模型与存储

### 5.1 目录布局

```
data/benchmark/
  manifest.json                      # 版本化清单（append-only）
  v1/
    gold/<session>/L1.json           # L1 选片标注
    gold/<session>/L3.json           # L3 词库标注
    gold/<session>/L2.json           # L2 表达标注
    gold/<session>/L4.json           # L4 精剪对错标注（ADR-054）
    baseline/                        # 基线快照
    reports/                         # 评测报告（md + json）
```

### 5.2 schema（框架定，字段细节实现交 03）

- **manifest**：`versions[]`，每版本 `version / created_at / note / sessions[]`；session 含 `session_id / source / recut / gold`（ADR-051 决策 2）。
- **gold L1**：`{group_id, keep(drop), tier, top_k_pref?, annotator, annotated_at}`。
- **gold L3**：`{word, decision(收/不收), correct_word?, asr_wrong?, annotator, annotated_at}`。
- **gold L2**：`{group_id, title/desc/selling_point 各自的 usable 档, issues[], annotator, annotated_at}`。
- **gold L4**：`{group_id, selling_complete(完整/部分/缺失), no_chitchat, no_wrong_style, no_overlap, verdict(对/错), annotator, annotated_at}`（ADR-054 决策 1/2）。
- **报告**：`{benchmark_version, code/config 版本, style, 四层指标表, 与基线 diff, 结论(通过/退化/不可判), LLM 波动标注}`。

## 6. 关键步骤结论

### 6.1 包 A 评测集（manifest）

- 版本化 append-only，新增场次 = 新版本，旧版本不可变；报告绑定版本可复现。详见 [ADR-051](../../docs/adr/051-benchmark-evaluation-system.md) 决策 1/2。
- 2 场起步（`7716544547778398996`、`7719888801599179541`）；新素材手工下载走 e2e，部分沉淀为 gold。

### 6.2 包 B gold 标注（四层）

- **L1 选片**（~40 组/场）、**L3 词库**（两场共 212 词）、**L2 表达**（标题/描述/卖点可用性）、**L4 精剪对错**（成片看视频）四层一起建；人审为唯一真值，AI 只可预标。分层轴 = 修改点（ADR-054 决策 1），精剪层「对错」人标 gold、「好坏」走 LLM（决策 2）。
- **CSV 批量标模式**：词库层 212 词逐条 CLI 标注摩擦大，`label` 支持导出 CSV → 人用 Excel 标 → 导回（ADR-054 决策 1）。
- **工作量**：单场全标约 30–60 分钟；两场选片(64 组)+词库(212 词)+771988 精剪(3 片)+表达 ≈ **半天到一天**（用户已授权 1–2 天，效果优先）。
- **反例**：L1/L3 天然含反例（771654 白剪组、噪声词）；L4 主动构造（故意调坏 trim15 参数产坏剪，ADR-054 决策 5）。

### 6.3 包 C 对比评测（run & diff）

- 一条命令出报告（md+json），三层指标 + 形态辅助；结论三元「通过/退化/不可判」。详见 ADR-051 决策 4/5。
- **评测隔离** + **可复现**（确定性指标两次一致；LLM 指标记模型/版本 + 重复抽检）。详见 ADR-051 决策 5/6。

### 6.4 门禁 warning 形态（纳入 2.3）—— 打分一致性仍延 3.1

- 挂到「改打分/阈值/词库/剪辑/风格后、合入前」跑 `benchmark run --baseline`，报告留档；**只出报告不阻断**，阈值由人定（本版不设硬门槛）。详见 ADR-054 决策 4。
- SOP 固化一节「哪些改动触发门禁跑 + 报告留档位置」（实施交 03）。
- ⏸ 「打分 vs 人工观感对照（S-2.3-4，还 ADR-036 债）」「可复现加固」「增量场次演练」延 3.1（spec v0.4）。

### 6.5 2.1 遗留收口

**T69（trim15 口径对齐）**：

- **现状**：match 用 `_select_groups` 取 scoring Top N（`top_n=7`）做款号匹配，`_build_dedup` 截断到 `keep_top_n=5` 产出 `dedup.kept`（最终出片候选）；trim15 却自己聚类全量组（`group_dense_units_into_adjacent_groups`，~18 组），只消费 `dedup_dropped_group_ids`（剔除组），**不消费 kept** ⇒ 排在 Top N 之外的组（g16/g17/g24）也被精剪，却没款号、package 时被跳过（白花 ffmpeg）。
- **修复**：trim15 保留组从「全量聚类 − dropped」改为「**聚类 ∩ match kept**」；新增 `match_result.py::kept_group_ids()`（返回 `set[int] | None`，`dedup.kept` 实为 `list[int]` 直接存组号，与 `dropped` 的 `list[dict]` 结构不同）。孤组过滤（`split_orphan_groups`）保持、在 kept 对齐之后。**「kept 缺失」与「kept 空」区分**：match 没跑 / 无 `dedup.kept` 字段 → `None` → trim15 保持旧行为（全量 − dropped，容错）；`dedup.kept` 存在但空列表 → 空集 → 不剪（无候选，不猜）。
- **验收（S-2.3-9）**：同场复跑，trim15 剪出的组 = match kept 候选集内的组，无多余废片；成片集合与现口径一致。

**包 B 品类异常清单（⏸ 延 3.1）**：cover 旁挂收集（字段缺失/低置信/4 档不适配）+ 归因二分（框架缺 vs 执行错），产出每场异常清单 + git 留档可回退，不自动改框架。方案详见 [ADR-052](../../docs/adr/052-category-anomaly-list.md)。

**包 C 表达资产化（⏸ 延 3.1）**：钩子/标题句式/话题词从 prompt 抽到 config.toml（与开场词表同机制），每场候选清单复用 apply 闭环（asset_type=expression），不自动调权。方案详见 [ADR-053](../../docs/adr/053-expression-assetization.md)。

**验收补齐（S-2 / S-4 / S-7；S-3 延 3.1、S-6 延 3.0，逐项落档）**：

| 项 | 2.3 做法 |
|---|---|
| S-2 候选误报率 | 真标 L3 词库 gold（两场 212 词），报告「candidates 人判不收比例」 |
| S-3 配置层验证 | ⏸ **延 3.1**（2026-12-27 收缩移出 2.3；原定只验配置层，浏览器登录/切换本就留 3.0） |
| S-4 回退演练 | 随机挑 1 次资产变更走完整回退（git revert + 台账回退记录）留档 |
| S-6 同场 original/dense 对照 | ⏸ **延 3.0**（快手建集时做同场对照） |
| S-7 dense e2e 冒烟 | 交 05 补（复用 2.1 dense e2e 能力） |

---

## 附录 A. 当前未决项

**完整台账见 [docs/README.md](../../docs/README.md)**（唯一权威位置）。2.3 相关的真未决/待估项：

- **LLM 评测模型与预算上限**：精剪「好坏」层走 LLM（ADR-054 决策 2），模型复用 Flash，具体 token 上限待 03 实测标定。
- **private repo 是否启用**：P0 不启用（`data/` 已 gitignore），跨机/多标注人时再评估（ADR-051 决策 1）。

## 附录 B. 实施顺序（单一来源）

按 spec v0.4 + ADR-054 —— 2.3 = P0 最小集 + gold 四层真标 + 门禁 warning。

已完成（✅）：
1. benchmark 最小闭环：manifest + run&diff 报告 + 隔离。
2. T69：trim15 口径对齐 + 真实复跑（S-2.3-9 通过）。
3. S-7 dense e2e 冒烟：T69 kept 对齐负路径覆盖。

待做（按序）：
4. ✅ **label 工具补（03，f0523bb）**：L4 精剪层 + CSV 批量标 + style 一等公民 + 门禁 SOP（ADR-054）。
5. ✅ **771988 表达层重建（03，f0523bb）**：重跑 subcopy 产 copy.json（22 条），供 L2 标注。
6. ✅ **真标 gold（人）已标完**（2026-12-28）：两场选片(64)+词库(212)+771988 精剪(5=3 正片+2 反例)+表达(22)。
7. ✅ **门禁化验收已做**（2026-12-28，RES-052 §二）：受控改动 → diff 报告「退化：unmatched_count」且 **exit 0 不阻断**（warning 形态）；恢复后复验通过、基线 sha 不变。
8. ✅ **S-4 回退演练已做**（2026-12-28，RES-052 §三）：台账 revert append（幂等、本体不变）+ git revert 临时 worktree 干净回退。

**⚠️ 收尾遗留（发布后应补，不阻断 2.3 发布）**：
- **S-2.3-3 词库「迭代前后」对比无法做** —— 2.1 的 `s1_baseline.json` 已随 `data/spike/` 清理删除；评测如实输出「不硬凑基线」（符合 spec §6 反例条款）。补做前置 = 重建该基线。
- **S-2.3-11 后半段未闭合** —— `finishing` 层指标只读 gold 自身统计，不与当前产出对账 ⇒ 「改精剪参数后能揪出坏剪」当前实现下无法由评测命令触发。已如实标「观察项」。

**⏸ 延 3.0**：S-6 同场对照（快手建集时做）。
**⏸ 延 3.1（不阻塞 3.0 目标）**：打分一致性（S-2.3-4）+ 可复现加固 + 增量场次演练；包 B 品类异常（ADR-052）+ 包 C 表达资产（ADR-053）+ S-3 配置层验证；场次扩充 + 指标扩展。

**3.0（2.3 close 后立即启动）**：快手回放 → 切片 → 多平台短视频带货（下载 / 剪辑 / 上传，商品搬家待评）。
