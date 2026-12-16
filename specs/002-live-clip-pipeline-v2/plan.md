# 002 — 直播切片流水线 2.0 实施计划

**状态**：2.0 主链路已闭环（2026-12-16），本文档对齐最终实现
**日期**：2026-12-16（首版 2026-12-10）
**本文件讲 how**。what/why 见 [spec.md](spec.md)；决策论证见 [docs/adr](../../docs/README.md)；未决项台账见 [docs/README.md](../../docs/README.md)。

---

## 1. 目标与范围

**做什么**：2.0 主链路 = **前半段共用 + 后半段 recut 选片线**（[ADR-044](../../docs/adr/044-main-pipeline-recut-line.md) 决策 1）。

**不做什么**（Non-Goals，2026-12-16 范围收敛，详见 spec §8.1）：

| 不做 | 去向 |
|---|---|
| 多款合集成片 | 3.0（spec §3.1.1 / §8.1） |
| 多账号差异化版本（= 表达层模板化） | 3.0（spec §6.3 / §8.1） |
| 效果数据回流 + 分析角色 + 模板化（D-3） | 3.0（spec §4.1.1 / §8.1） |
| 封面本地生成 | spec §9.1.1 已降级可选项（沿用开拍出图） |
| 带货销量进效果数据 | spec §2.2.2 已排除 |

**验收标准**：spec §4.1.1 —— **D-1（成本/消耗下降）+ D-2（人工关口 ≤2）两条**；D-3 移 3.0。「多账号跑通」（account 字段全链路就绪，只差验证）留 2.0，不随差异化解移走。

## 2. 业务架构（主链路）

### 2.1 完整主链路

```
前半段（两条线共用）：
download → segment → cut → prescreen → asr → analyze
  （产出 transcript.json / analysis_llm.json / plan.json / frame_signals.json）

后半段（recut 选片线，2.0 主链路）：
subclip（续切 → subclips.json，ADR-035）
→ recut_candidates（重切候选素材 group<NN>_素材.mp4 + 质检清单，0 LLM）
→ subcopy（聚类分组 + 组级文案 copy.json，gap≤50，RES-022）
→ scoring（八维打分 quality_score.json，ADR-036）
→ match（款号 + 封面帧 + video_description，默认 llm 档，ADR-038）
→ trim15 + concat（15s 精剪成片，RES-023）
→ package --recut-session（打包成片 + copy.json 文案 + match 款号）
→ cover（封面，category 由 M4 自判，ADR-041）
→ upload_prepare【关口 GATE_PUBLISH】
```

**preselect 线保留为 1.0 兜底**（`--line preselect`），不删 —— 两条线并存是「绞杀者约束」（§3.5）的预期状态，1.0 线下线单独评估（[ADR-044](../../docs/adr/044-main-pipeline-recut-line.md) 决策 6）。

### 2.2 环节职责表

| 环节 | 输入 | 输出 | 性质 | 详见 |
|---|---|---|---|---|
| 预筛 prescreen | 粗切段 + 帧信号 | 淘汰清单 + frame_signals.json | 零成本本地信号，**兜底闸门**（淘汰率 0.0% 是健康态） | [ADR-032](../../docs/adr/032-prescreen-role-and-granularity.md) |
| ASR asr | 音频 | transcript.json（句级时间戳 + 词表层校正） | 本地 SenseVoice，转写一次复用四处 | [ADR-031](../../docs/adr/031-asr-selection-sensevoice.md) |
| 理解 analyze | 段转写 + 卖点命中线索 | analysis_llm.json（dense_ranges 话题单元） | 逐段调 LLM，款号不进 LLM | [ADR-034](../../docs/adr/034-a2b-llm-granularity-and-contract.md) |
| 续切 subclip | dense_ranges | subclips.json（子片段） | 切点吸附句边界，dense 之外不产出 | [ADR-035](../../docs/adr/035-subclip-splitting-and-dense-verdict.md) |
| 候选 recut_candidates | subclips.json | 组素材 mp4 + 质检清单 | 0 LLM，重切 + 质检三档 | [ADR-044](../../docs/adr/044-main-pipeline-recut-line.md) |
| 文案 subcopy | analysis_llm.json（dense） | copy.json（组级文案） | 相邻卖点组级，术语词表层纠错 | [ADR-016](../../docs/adr/016-copy-generation.md) / [ADR-027](../../docs/adr/027-terminology-check-two-layers.md) |
| 打分 scoring | 组区间 + 词库 | quality_score.json（八维） | 打分排序取代闸门淘汰 | [ADR-036](../../docs/adr/036-scoring-ranking-instead-of-gate.md) |
| 匹配 match | quality_score.json（Top N 组） | match_result.json（款号 + cover_sec + video_description） | **默认 llm 档**（M4 三合一）；manual 兜底 | [ADR-038](../../docs/adr/038-llm-visual-one-shot.md) / [ADR-044](../../docs/adr/044-main-pipeline-recut-line.md) 决策 3 |
| 精剪 trim15+concat | 组素材 + Top3 卖点 | 精剪成片 trimmed/group<NN>_精剪.mp4 | 15s 滑窗精剪 + concat，命中判据两级 + 去重叠 | [RES-023](../../docs/research/023-trim15-ab-comparison.md) |
| 包装 package | 精剪成片 + 文案 + 款号 | _packaged/ 成片 | 开拍 smartedit（8 豆/条），`--recut-session` | [ADR-012](../../docs/adr/012-kaipai-default-edit-route.md) |
| 封面 cover | 商品图 + 人台帧 + 文案 | .cover.jpg | 双图视觉识别，category M4 自判 | [ADR-040](../../docs/adr/040-cover-product-image-first-eye-fidelity-hook.md) / [ADR-041](../../docs/adr/041-cover-dual-image-vision-attrs.md) |
| 上传 upload_prepare | 成片 + 封面 + 文案 | 发布表单 + 账本 | recheck 默认停在点发布前；AI 质检自动放行（gate） | [ADR-042](../../docs/adr/042-upload-mode-auto-recheck.md) |

## 3. 技术架构（模块边界）

### 3.1 分层（沿用 1.0，不变）

CLI 薄壳（`scripts/*.py`）→ 步骤层（`src/liveclip/steps/`）→ 原语层（`src/liveclip/*.py`）→ 横切（config/workspace/errors/report）。2.0 新增能力全部落在**原语层 + 步骤层**，不新增分层。详见 001 plan §3.1。

### 3.2 2.0 新增/改造模块（均已落地）

| 模块 | 落点 | 一句话职责 |
|---|---|---|
| 本地预筛 | `src/liveclip/prescreen.py` + `lowinfo.py` | 零成本信号兜底闸门，淘汰留痕 + 强制保留 |
| ASR 转写 | `src/liveclip/asr.py` | 音频→文本，落盘一次四处只读 |
| LLM 理解 | `src/liveclip/steps/analyze.py` | 逐段调 LLM，产出 dense_ranges |
| 续切 | `src/liveclip/subclip.py` | 按 dense 精切，切点吸附句边界 |
| 打分 | `src/liveclip/steps/scoring.py` | 八维质量分（正式 step，ADR-036） |
| 匹配 | `src/liveclip/match.py` | llm/manual 两档，三合一（款号+封面帧+画面描述） |
| 精剪 | `src/liveclip/trim15.py` + `concat.py` | 15s 滑窗精剪 + ffmpeg concat |
| 画面描述权威 | `src/liveclip/core/visual_description.py` | 唯一入口：读 match video_description |
| 封面双图 | `src/liveclip/cover.py` | 双图识别 + 11 字段三组 + 品类自判 |
| 自动放行 | `src/liveclip/steps/…`（gate 判据） | AI 质检自动放行条件关口（D-2） |

### 3.3 绞杀者约束（强制）

开拍 `chat`/`smartedit` 被本地 ASR+LLM / 字幕替换时，必须**并行替换**，不是推倒重来：新实现先并行跑通，旧实现逐步下线。每个新能力可独立开关（`config.toml` 各 `[steps.*].enabled`），不绑发布。详见 spec §6.5。

## 4. 技术栈选型

| 用途 | 选型 | 状态 |
|---|---|---|
| ASR 通道 | **FunASR SenseVoice-Small**（本地，`funasr` 路线） | ✅ [ADR-031](../../docs/adr/031-asr-selection-sensevoice.md) / [ADR-033](../../docs/adr/033-asr-integration-method.md) |
| 分析 LLM（A-2b） | **MiniMax-M3.1-Flash** + `reasoning_effort=low` | ✅ RES-021（真幻觉率 0%） |
| 文案 LLM（subcopy） | **MiniMax-M3.1-Flash** + low | ✅ RES-021/022 |
| 封面钩子文案 | **MiniMax-M3.1-Flash** + low | ✅ RES-021 |
| 视觉匹配 / 封面识别 | **MiniMax-M4** + low | ✅ [ADR-038](../../docs/adr/038-llm-visual-one-shot.md) / [ADR-041](../../docs/adr/041-cover-dual-image-vision-attrs.md) |
| 包装 / 出图 | 开拍 smartedit（8 豆）+ chat 出图（15 豆） | ✅ [ADR-012](../../docs/adr/012-kaipai-default-edit-route.md) |

依赖准入（STD-001）：新依赖 `funasr`/`torch`/`torchaudio` 已按「用在哪 + 去掉会怎样」落 pyproject，`scripts/check_dependencies.py` 门禁绿。

## 5. 领域模型与存储

### 5.1 目录结构（场次隔离，P-18 已落地）

```
data/sessions/<id>/raw/<id>.mp4        # 原始回放
data/sessions/<id>/segments/           # transcript / analysis_llm / subclips / frame_signals
data/sessions/<id>/clips/_pending/ _dense/ _packaged/
data/ledger/                           # 全局账本（不内聚，跨场查重/幂等/删除回填需要）
data/archive/<id>/                     # 归档
```

**账本全局不内聚**：查重 N-9 / 上传幂等 / 删除回填三个下游全是跨场的，按场次内聚会查不全。

### 5.2 账本 value 扩 video_id（数据契约）

spec §3.1.2 口径：**key = 款号，value = 剪辑结果 + 发布时间 + video_id**。字段清单与 video_id 唯一性 / 查重反查见 [ADR-008](../../docs/adr/008-data-contract.md) 决策 5/6。

### 5.3 术语表

校验比对表 = `docs/standards/005-fabric-glossary.md`（STD-005，含卖点分类三表：强/载体/弱/禁词），`glossary.py` 只解析不存词（[ADR-037](../../docs/adr/037-lexicon-merge-and-config-externalization.md)）。**不引入 RAG**（确定性映射）。

## 6. 关键步骤结论

### 6.1 前半段（素材侧）

- **A-1 预筛**：兜底闸门，淘汰率 0.0% 是健康态（真实回放无黑屏/断流）；「段内废画面筛除」归续切，不是 A-1 的活。详见 [ADR-032](../../docs/adr/032-prescreen-role-and-granularity.md)。
- **A-2 ASR+LLM**：ASR 本地 SenseVoice（专名校正后正词 25/残留 0）；LLM 逐段调、款号不进 LLM、瘦契约（只留 `dense_ranges`）。详见 [ADR-031](../../docs/adr/031-asr-selection-sensevoice.md) / [ADR-034](../../docs/adr/034-a2b-llm-granularity-and-contract.md)。
- **续切**：按 dense 精切、切点吸附句边界、dense 之外不产出；实测切点 100% 在句边界、零重叠（[RES-016](../../docs/research/016-subclip-real-run.md)）。

### 6.2 后半段（recut 选片线）

- **切组三参数单一来源** `[steps.grouping]`（gap=50 / max_group_duration=60 / min_selling_points=3），recut_candidates / subcopy / scoring / trim15concat 全经 `load_step_config` 注入读这一段，不再各自带默认值（组号错位 = 张冠李戴）。孤组（卖点并集 <3）丢弃并标注，不静默丢。
- **subcopy**：相邻卖点组级文案（非子片段级），gap≤50 聚类，术语词表层纠错。模型 Flash+low。
- **scoring**：八维质量分（节奏 50% / 内容 40% / 时长 10%）+ 新鲜度调权（不混进质量分）。打分排序取代闸门淘汰（[ADR-036](../../docs/adr/036-scoring-ranking-instead-of-gate.md)）。阈值第 1 轮校准已回填（RES-031），相对排序 > 绝对值。
- **match**：**默认 llm 档**（M4 三合一：款号 + cover_sec + video_description）；manual 档两段式（段1 出清单 → 关口1 标款号 → 段2 `--apply-labels`）兜底。匹配失败转人工，属异常分支。详见 [ADR-038](../../docs/adr/038-llm-visual-one-shot.md) / [ADR-044](../../docs/adr/044-main-pipeline-recut-line.md) 决策 3/4。
- **trim15+concat**：组内 Top3 卖点 × 15s 精剪 + concat；命中判据分两级（严格/宽松，卖点是转述不是摘抄）+ 自带去重叠。成片与文案覆盖的卖点同口径（Top3）。
- **package --recut-session**：读精剪成片（缺失才回落粗剪素材），款号从 match_result.json confirmed 回绑，`--skip-existing` 幂等，`--max-items` 成本闸门（默认 0 不限）。
- **cover**：双图视觉识别（商品图 + 人台帧）→ 11 字段三组（上装 8 / 连体 10 / 下装 7）+ 套装第 4 档（上身 4 + 下身 3 全字段组合）；**category 由 M4 自判**（`--category` 退役）；人台帧定位分层判据（人台 → 挂拍/展开 → 排除）。详见 [ADR-041](../../docs/adr/041-cover-dual-image-vision-attrs.md)。
- **upload_prepare【GATE_PUBLISH】**：recheck 默认停在点发布前；**AI 质检自动放行**（gate 判据：主观 verdict + 款号非空 + 封面存在 + 清单存在，全过才自动放行）→ 是 D-2 的核心落地。放行条件定义权在人（config `[steps.gate]`）。详见 [ADR-042](../../docs/adr/042-upload-mode-auto-recheck.md) / spec §4.2.1。

### 6.3 关口（D-2）

recut 线 llm 档只有 **`GATE_PUBLISH` 一个关口**（审排序 + 款号确认 + 上传确认合并）+ 线外「事后删视频 + 回填」= **2 个**，D-2「≤2」已达标（[ADR-044](../../docs/adr/044-main-pipeline-recut-line.md) 决策 4 澄清）。⚠️ 残留水分：llm 档 match 自动匹配率实测 4/7（去重 3/7），「匹配失败补款号」介入点未归零（降级为「人从 M4 候选里点」），留 3.0。

---

## 附录 A. 当前未决项

**完整台账见 [docs/README.md](../../docs/README.md)**（唯一权威位置）。本文件不复述。2.0 相关的真未决项集中在：T35/T39（句边界吸附扩张上限 + 闸门卡吸附后时长，选片自动化前必做）、T52（封面模板「袖子/上身效果」与下装冲突，用户已接受暂缓）、T53（组级出片接 Top3×15s 精剪，已由 trim15concat step 落地）、T60→已正式化（scoring step）。

## 附录 B. 实施顺序（单一来源，已闭环）

1. 阶段 0 底座（场次隔离 P-18）+ 测量选型（Q40/Q41）—— ✅ 已关闭
2. 阶段 1 素材侧（A-1 预筛 → A-2 ASR+LLM → 续切）—— ✅ 已闭环（RES-016）
3. 阶段 2 文字侧（subcopy 组级文案 + 术语校验）—— ✅ 已闭环（RES-021/022）
4. recut 选片线（scoring → match → trim15+concat → package → cover）—— ✅ 已闭环（ADR-044 / RES-048）
5. D-1 / D-2 验收 —— D-1 已测（RES-021）、D-2 已达标（关口 2 个）
6. D-3 + 多款合集 + 多账号差异化 —— ⏭️ 移 3.0
