# 001 直播切片流水线 · 实施计划

**状态**：v1.0 已发布（tag `v1.0`，2026-12-10）
**日期**：2026-12-10
**关联**：[spec.md](spec.md)（需求与验收）、[docs/README.md](../../docs/README.md)（文档索引与 ADR 清单）

> 本文件只讲 **how**。需求与验收标准在 spec；决策论证在 ADR；变更在 [CHANGELOG](../../CHANGELOG.md)。

---

## 1. 目标与范围

把 TikTok 直播回放自动切分成片并上传发布。**1.0 全链路已闭环**（下载 → 切分 → 预选 → 文案 → 包装成片 → 上传定时发布），宋锦一条端到端走通（2026-12-10 预约发布 18:00）。

### 全链路环节

| 序 | 步骤 | 状态 | 详见 |
|---|---|---|---|
| 1 | 下载回放 | ✅ | [ADR-004](../../docs/adr/004-replay-download-route.md) |
| 2 | 抽帧 + 场景切分 | ✅ | §6.2 |
| 3 | 切片落盘 | ✅ | §6.3 |
| 3.5 | 预选择（配额挑款，0 豆） | ✅ | §6.3.5、ADR-013 |
| 3.6 | 文案生成（title/desc/hashtags） | ✅ | §6.3.7、ADR-016 |
| 4.5 | 包装成片（smartedit 8 豆） | ✅ | §6.3.6、ADR-012 |
| 4 | 款图库同步（本地缓存） | ✅ | ADR-007 决策 4 |
| 5 | LLM 匹配（后处理，可关） | ✅ | ADR-007 |
| 6 | 上传账本（去重） | ✅ | §6.6 |
| 7 | 上传器（半自动，定时发布） | ✅ | §6.7、ADR-015 |

**1–3 主流程、3.5–4.5 付费路径、4–6 后处理、7 发布闭环。** 匹配失败/关闭时切片照常落盘，只是款号字段为空。

### 验收标准（已全部达成）

| # | 判据 |
|---|---|
| 1 | 一场真实回放自动下载到 `raw/`，可完整解码，时长与平台显示差 ≤2s |
| 2 | 飞书清单**只读**拉通，主图落到 `cache/feishu_img/`，无主图款被提示而非报错 |
| 3 | 每款产出原片片段，起止落在时间轴内、不重叠，缺口全进 `unmatched/` |
| 4 | **款匹配开启时**：每款带款号归属，或带 Top 3 候选并标"待确认"；`match.mode=off` 或匹配整体失败时**本条不适用** —— 款号字段为空不算失败 |
| 5 | 运行报告列出全部成功 / 警告 / 失败条目，含失败款数 |
| 6 | 重跑同一场不重复下载（幂等键 = 平台回放 ID） |
| 7 | 每款落 L1 指标原值，**不出综合分、不丢片**（ADR-002 决策 1） |
| 8 | 全部落盘路径经 `Workspace` 派生；报告与 segment json 带 `workspace_id`（ADR-003 决策 3） |
| 9 | 预选择按配额挑款、付费前完成，每条剔除带原因编号（§6.3.5） |
| 10 | 文案生成带 `basis` 校验、合规命中只标注不删（§6.3.7） |
| 11 | 上传端到端：选文件注入 → 填表 → hashtag 点选 → 定时 → 点发布 → 回读 → 记账（§6.7） |

---

## 2. 业务架构

```
TikTok Seller Center
        │  ① 下载（CDP 抓 m3u8 → HLS 逐片下 ts）
        ▼
   raw/<replay_id>.mp4
        │  ② 抽帧 + 场景切分
        ▼
   frames/<replay_id>/  +  segments/<replay_id>/<seg>.json
        │  ③ 切片落盘                    ┌── 飞书多维表格（只读）
        ▼                                │      ④ 图库同步
   clips/<replay_id>/<sku>/  ◄───────────┘   cache/feishu_img/<sku>.jpg
        │  ⑤ LLM 匹配（后处理，可关）          │
        ▼                                      │
   segments/*.json 补 sku 字段  ◄──────────────┘
        │  ⑥ 上传账本
        ▼
   ledger/
```

**⚠️ 付费路径是另一条线**（ADR-013 决策 1：预选择必须在付费之前）：

```
   clips/  +  chat 分析（0 豆）
        │  ③.5 预选择（0 豆）── 配额 5 条 + 人工确认
        ▼
   segments/<id>/preselect.json
        │  ④.5 包装（8 豆/条）── smartedit + 标题覆盖
        ▼
   clips/<id>/_packaged/  ──► 成功后写 ledger/edited.json
```

| 环节 | 输入 | 输出 | 详见 |
|---|---|---|---|
| ① 下载 | 平台回放 ID | `raw/<id>.mp4` | ADR-004 |
| ② 抽帧切分 | `raw/<id>.mp4` | `frames/` + `segments/<id>/*.json`（无 sku） | §6.2 |
| ③ 切片 | `segments/*.json` | `clips/<id>/<sku>/` 或 `_pending/` | §6.3 |
| ③.5 预选择 | 切片 + chat 分析（1.0 开拍 `kaipai chat` 0 豆；2.0 本地 ASR + 本地 LLM，[ADR-019](../../docs/adr/019-chat-analysis-channel-and-failure-semantics.md)）+ 台账 | `segments/<id>/preselect.json`（待审清单） | §6.3.5、ADR-013、ADR-019 |
| ③.6 文案生成 | 入选款 + `analysis_seg*.json` | `segments/<id>/copy.json`（title/description/hashtags + basis） | §6.3.7、ADR-016 |
| ④.5 包装 | 切片 + 标题 | `clips/<id>/_packaged/` | §6.3.6、ADR-012 |
| ④ 图库同步 | 飞书 bitable | `cache/feishu_img/<sku>.jpg` + 索引 | ADR-007 决策 4 |
| ⑤ LLM 匹配 | 帧 + 候选图 | 回写 `segments/*.json` 的 sku 字段 | ADR-007、ADR-009 |
| ⑥ 上传账本 | 切片 + sku | `ledger/*.json`（JSON 数组，见 §5.2） | §6.6 |
| ⑦ 上传器 | `_packaged/<key>.mp4` | 定时发布 + 回读 + 记账 | §6.7、ADR-015 |

---

## 3. 技术架构

### 3.1 分层

```
CLI 薄壳（scripts/*.py）        只做参数解析 + 退出码，不含业务逻辑
        │
        ▼
步骤层（src/liveclip/steps/）    run(ws, cfg, report) -> StepOutcome
        │                        唯一注册点：steps/__init__.py 的 STEPS dict
        ▼
原语层（src/liveclip/*.py）      纯计算 / IO，无状态，零互相 import
        │
        ▼
横切（config / workspace / errors / report）   见 STD-002
```

### 3.2 步骤契约

```python
StepFn = Callable[["Workspace", "StepConfig", "ReportWriter"], "StepOutcome"]

STEPS: dict[str, StepFn] = {  # src/liveclip/steps/__init__.py
    "download": download.run,
    "segment": segment.run,
    "cut": cut.run,
    "gallery": gallery.run,
    "match": match.run,
    "ledger": ledger.run,
}
```

**硬规定**：签名只有三项；**step 之间只传路径，不传业务数据**；编排由人用 shell `&&` 串，`config.toml` 只放参数不放顺序。详见 [ADR-006](../../docs/adr/006-step-abstraction.md)。

新增一个步骤 = 2 处必改（新建 step 文件 + 注册表加一行）+ 2 处新增（config 段 + 测试）。

**环节 5 不进 `STEPS`** —— 上传是交互式动作（人在环），不适合 shell `&&` 编排。形态见 [ADR-015](../../docs/adr/015-uploader-semi-auto.md) 决策 1。

### 3.3 模块边界

| 模块 | 只做 | 明确不做 |
|---|---|---|
| `feishu.py` | 只读拉取记录 + 下载主图 | **不写回、不上传、不调历史脚本的写接口** |
| `download.py` | `fetch_replay(url, dest) -> Path` | 不点写操作按钮；不自动登录 |
| `gap.py` | 空档检测（信号检测器 → 组合策略 → 切分） | 阈值全进 config |
| `cut.py` | ffmpeg 精确切 | 不含业务判据 |
| `frames.py` | 帧预筛（清晰度 + 稳定性 + 时间分散） | 不输出匹配结论 |
| `l1.py` | L1 视听指标原值落盘 | **不算加权分、不丢片** |
| `match.py` | 输出款号归属 + 候选 + 置信度 | **不做硬阈值自动采纳** |
| `preselect.py` | 六步预选（剔除/去重/打分/截断） | 零模型调用、零外部调用 |
| `copy.py` | 文案生成（LLM + basis 校验 + 合规标注） | 不静默改写合规词 |
| `package.py` | 包装成片（smartedit + 标题覆盖） | 不并发提交、超时不自动重发 |
| `cover.py` | 封面生成（开拍出图 + 本地三行文案） | 文案不用开拍泛化词 |
| `burn.py` | 封面烧首帧（复用 `ffmpeg.py`） | 不生成封面、不改 `_raw/` 原片（[ADR-014](../../docs/adr/014-cover-burn-first-frame.md)） |
| `audit.py` | 成片/待审机械校验 | 只校验不裁量 |
| `upload.py` | 幂等身份 / 批次规划 / 状态迁移 / 回读比对 | **不含浏览器动作**；不自动重试写操作 |
| `ledger.py` | 账本工具（JSONL 读写函数） | `UploadRecord` 已废弃（权威在 `upload.py`） |

**浏览器动作不在代码里** —— 由 AI 会话走官方扩展 MCP 执行，五个人机交接点见 [ADR-015](../../docs/adr/015-uploader-semi-auto.md) 决策 2。

### 3.4 关键接口签名

```python
# feishu.py —— 只读，无任何写接口
def fetch_products(base_id: str, table_id: str, *, page_size: int = 100) -> list[Product]
def download_image(file_token: str, out: Path) -> Path

@dataclass(frozen=True)
class Product:
    sku: str; name: str; category: str; status: tuple[str, ...]
    image_tokens: tuple[str, ...]; image_paths: tuple[Path, ...]

# match.py —— 代数类型区分「待确认」，不用 sku|None + bool（ADR-008）
SkuAssignment = Confirmed | NeedsConfirm

@dataclass(frozen=True, slots=True)
class FrameMatch:
    sec: float; assignment: SkuAssignment; confidence: str; raw_output: str

def match_frames(frames: Sequence[FrameRef], products: Sequence[Product]) -> list[FrameMatch]
```

完整类型定义见 [ADR-008](../../docs/adr/008-data-contract.md)。

---

## 4. 技术栈选型

| 用途 | 选型 | 版本 | 一句话理由 | 详见 |
|---|---|---|---|---|
| 语言 | Python | 3.12（本地与 CI 统一） | — | — |
| 包管理 | uv + hatchling | — | `uv.lock` 入 git，pre-commit 有 `uv lock --check` 门禁 | — |
| ffmpeg | `imageio-ffmpeg` 二进制 | — | 单平台二进制，不依赖系统 ffmpeg；跨平台由它负责 | STD-001 |
| 媒体探测 | `av`（PyAV） | — | 比解析 ffmpeg stderr 稳 | — |
| 浏览器自动化 | Playwright | — | 唯一同时满足复用登录态 / 确定性 / 零 LLM / 可无人值守 | ADR-004 |
| 下载 | httpx（mp4 分片续传 / HLS 逐片下 ts + 断点续传） | — | 浏览器下大文件慢且不可控；ffmpeg 一把梭已因中断作废被推翻 | ADR-018 决策 2 / ADR-004 决策 5 |
| 图像处理 | numpy + Pillow | — | 帧质量打分与拼图，零新依赖 | ADR-009 |
| 款匹配 | **MiniMax-M4**（多模态） | — | embedding 在飞书图库不可用；LLM n×m 实测 4/4 | ADR-007 |
| 文案生成 | **MiniMax（文本，复用同一客户端）** | — | 不新增依赖；营销感靠人设 prompt + 依据校验 | ADR-016 |
| 配置 | `tomllib`（标准库） | — | 产物只有 5 个，不引 pydantic | STD-002 |
| 静态检查 | ruff + mypy strict | — | — | STD-002 |
| 测试 | pytest + lavfi 现场合成素材 | — | CI 不下载任何东西 | STD-002 |
| CI | GitHub Actions（lint / test / lock / smoke / docs 五 job） | — | — | — |

**1.0 刻意不装**：`faster-whisper`、`onnxruntime`、任何 LLM SDK（除 MiniMax 直调）、`meitu-kaipai-skills-cli`。需要时再装。

**依赖准入**：每个依赖须回答"被哪个环节用、去掉会怎样"，答不出 → 不引（[STD-001](../../docs/standards/dependency-admission.md)）。

---

## 5. 领域模型与存储

### 5.1 落盘目录

```
<root>/
├── raw/<replay_id>.mp4                     # 原始回放
├── raw/<replay_id>.mp4.part{,.json}        # 下载中 + 分片元数据
├── cache/feishu_img/<sku>.jpg              # 款图本地缓存（ADR-007 决策 4）
├── cache/feishu_img/index.json             # sku → {sha256, source}
├── frames/<replay_id>/f_%04d.jpg           # 抽帧
├── segments/<replay_id>/<seg>.json         # 切分计划 + 款号归属 + L1 原值
├── segments/<replay_id>/analysis.json      # chat 分析结果（0 豆，三类分段 + 款边界）
├── segments/<replay_id>/preselect.json     # 环节 2.5 待审清单（selected[] + rejected[]）
├── segments/<replay_id>/copy.json          # 环节 2.6 文案（按 style_index + basis + risk_flags）
├── clips/<replay_id>/<sku>/                # 已确认款的原片片段
├── clips/<replay_id>/_pending/<起>-<止>/    # 待确认（只有候选、无确定款）
├── clips/<replay_id>/_packaged/            # 环节 4.5 成片（开拍原片 + 待发布产物）
│   ├── _raw/                               # 开拍原片 —— **不覆盖**，幂等身份来源
│   ├── <key>.mp4                           # 待发布产物（含封面首帧）
│   ├── <key>.cover.jpg                     # 本次封面图（留档）
│   └── <key>.json                          # 同名元数据（MediaMeta）
├── unmatched/<replay_id>/                  # 匹配不上任何款的缺口
├── deferred/<replay_id>/                   # Step 2：低分款（ADR-002，不删）
├── ledger/                                 # 账本（混合格式，见 §5.2）
│   ├── edited.json                         # 已剪台账（JSON 聚合，ADR-013 决策 4）
│   ├── upload.json                         # 上传台账（JSON 数组，四态 + video_id）
│   └── deleted.jsonl                       # 删除账（JSONL append-only）
├── reviews.jsonl                           # 审核结论（JSONL append-only，spec §4.1）
├── reports/<run_id>.json                   # 运行报告（覆盖写）
└── models/                                 # 模型制品（1.0 不需要）
```

全部路径经 `Workspace(root, tenant_id="default")` 派生，不写裸相对路径（ADR-003 决策 3）。

### 5.2 账本与幂等

**账本分两类，不搞「统一格式」**（2026-12-10 定案）：

| 类型 | 语义 | 格式 | 文件 |
|---|---|---|---|
| **状态/聚合账本** | 需「同键替换」或「按 key 累加」 | JSON | `ledger/upload.json`、`ledger/edited.json` |
| **事件流账本** | 真正 append-only（审核结论、删除记录） | JSONL | `reviews.jsonl`、`ledger/deleted.jsonl` |

**为何 upload 用 JSON 数组而非 JSONL**：`upload.json` 是四态状态机（`PENDING`/`SUCCEEDED`/`SUBMITTED_UNVERIFIED`/`FAILED`），回读补 `video_id` 要**同键替换**，JSON 数组天然支持；JSONL 的原子 append 收益（防并发丢数据）在「单人 + 串行 + 一条一记」场景是理论收益。

| 文件 | 格式 | 写入方式 | 幂等键 |
|---|---|---|---|
| `ledger/upload.json` | JSON 数组 | 同键替换（读全量 → 改一条 → 整体重写） | `(source_sha256, account)` |
| `ledger/edited.json` | JSON | 按 key 增量更新 | `场次ID + 款起始时间戳` |
| `reviews.jsonl` | JSONL | append-only | 成片文件 hash |
| `ledger/deleted.jsonl` | JSONL | append-only | — |
| `reports/<run_id>.json` | JSON | 覆盖 | `run_id` |
| `segments/<id>/<seg>.json` | JSON | 覆盖 | `(replay_id, seg)` |
| `segments/<id>/analysis.json` | JSON | 覆盖 | `(replay_id)` |
| `segments/<id>/preselect.json` | JSON | 覆盖 | `(replay_id)` |

**⚠️ `ledger/edited.json` 为什么是「按 key 增量更新」**：它按 SKU 累加（跨场统计
同款剪过几次），记的是**聚合计数**（`edited_count` / `selected_count`），
不是事件流，所以写入时读现有条目、累加、整体重写。

**⚠️ 契约漂移遗留**：`ledger.py` 的 `UploadRecord`（`sku`/`clip_sha256`/`ok:bool`）是**废弃定义**，权威在 `upload.py`；`ledger.py` docstring 仍写「统一 JSONL」，2.0 收敛时一并改。

**两类计数字段（ADR-013 决策 2.6，别混）**：

| 字段 | 何时记 | 用途 | 性质 |
|---|---|---|---|
| `selected_count` | 预选择确认后 | 下次降权 | 软信号（降权不排除） |
| `edited_count` | `smartedit` 成功后 | R5 硬剔除 | 硬事实 |

`cfgver = hash(prompt, target_duration, subtitle 参数, 模板 ID, copy_source)`。改任一项即新版，旧版审核结论自动失效。

**环节级幂等键**（重跑行为的业务原则见 spec §3.5）：

| 环节 | 幂等键 | 重跑时 |
|---|---|---|
| 下载 | 平台回放 ID | 已存在且校验通过 → 跳过 |
| 按款切分 | 回放 ID + **款** | 覆盖（此环节无人工产物） |
| 压缩成片 | 回放 ID + **款** + **cfgver** | cfgver 变 → 出新版本目录，**不覆盖旧版** |
| 审核结论 | 成片文件 hash | **append-only，已存在的结论不得改写** |
| 上传 | **开拍原片** hash + 账号（[ADR-015](../../docs/adr/015-uploader-semi-auto.md) 决策 5） | 已上传过 → **强提醒 + 用户选择**（P-7）；`SUBMITTED_UNVERIFIED` 同样参与拦截 |

**跨场重复款**（spec §3.7）—— 两条判据，分别读 `edited.json`（出片数）与 `upload.json`（时间间隔）：

| 判据 | 阈值（进 config） | 行为 |
|---|---|---|
| 累计出片数 | 同款 ≥3 条 | 提醒「已剪过 N 次」 |
| **时间间隔** | 距上次上传 < `min_gap_days` | **强提醒**，须在「延后 / 换片段 / 跳过」中选一个 |

时间间隔读 `upload.json` 的 `updated_at`。**首跑无基线，`min_gap_days` 先不设**，只记录间隔天数分布，第二场起启用（T18）。

### 5.3 状态机

```
segment 产出 ──► 待确认（_pending/）
                    │  match 确认
                    ▼
                 已确认（clips/<id>/<sku>/）
                    │  Step 2 打分闸门（ADR-002）
                    ├──► queued
                    └──► deferred（不删、不记账）
```

---

## 6. 关键步骤结论

### 6.1 下载（序 1）

输入源双形态（[ADR-018](../../docs/adr/018-pipeline-orchestration.md) 决策 7）：**A 本地文件**走 `ingest_local.py` 软链登记（`--local` + `--session` 均显式），跳过下载；**B 直播回放**走 `list_replays.py`（CDP 抓列表 + 抓 m3u8，`--date` 单选）→ `download_replay.py`。

回放是 **HLS VOD（.m3u8 + .ts）**，下载用 `fetch_hls`：解析主清单 → 逐片下 ts（并发 6 + 断点续传，`.parts.json` 位图）→ ffmpeg concat 合并。mp4 直链场景（未来可能）保留 `fetch_replay`（Range 分片续传，语义独立）。

Chrome 由人手动启动 + 登录（`--remote-debugging-port=9222`，专用 profile），脚本只连 9222、不碰登录（README「运行前置」）。可重试错误指数退避；403/401 不盲目重试；验证码/风控立即停止自动化。

### 6.2 款边界识别（序 2）

**边界 = 空档期两端**，空档期本身进 `unmatched/`。主信号 = 画面帧间运动量（空镜 ≈ 0，人在场非零）；信号检测器与组合方式可配置，阈值全部外置到 `config.toml`。详见 [ADR-011](../../docs/adr/011-style-boundary-detection.md)。

ASR 作为质量提升手段与主信号交叉验证（过滤"非换款离开镜头"的假阳性），**不进阶段一**。

**帧预筛是匹配的前置**（ADR-009）：按 `q = 0.5×清晰度 + 0.5×稳定性` 打分，贪心取 Top-6 并施加时间分散约束（最小间隔 ≥ 总时长/12）。

L1 指标**原值落盘**（时长 / 语音活跃占比 / 镜头切换密度 / 匹配置信度），**不算加权分、不丢片**（ADR-002 决策 1）。

### 6.3 切片落盘（序 3）

按 `segments/*.json` 的起止精确切。已确认款进 `clips/<id>/<sku>/`，待确认进 `clips/<id>/_pending/<起>-<止>/`，匹配不上的缺口进 `unmatched/<id>/`。

**主流程终点 —— 到这一步就该能出可用切片，款号字段为空。**

### 6.3.5 预选择（序 3.5，ADR-013 决策 6）

按配额挑款，**在付费之前**完成。纯本地计算，零外部调用、零模型调用。

```
环节 2 切片（0 豆）
   ↓
环节 2.5 预选择（0 豆）   ← 六步算法，产出待审清单
   ↓
环节 3 包装（8 豆/条）     ← smartedit + 标题覆盖
```

**六步**：① 硬剔除 R1–R4 ② 台账去重 R5 ③ 打分 ④ 配额截断 ⑤ 人工确认 ⑥ 成功后记账。

**每条被剔除的段必须带原因编号** —— 静默丢弃会让人误以为「所有段都进了待审清单」。
**时长不是硬剔除项**（spec §3.3）—— 只进打分的 `dur_penalty`。

**R5 按 SKU 判**（ADR-013 决策 6 Step 2 原文：「匹配到 SKU 且 `edited_count >= 1`」）：
同 SKU 在多个场次的台账记录**累加**。不按时间戳 key 判 —— 那样只能防「同一段重跑」，
跨场同款一个都拦不住。

**打分公式**：

```
score = 0.5 * n(dense_seconds)      # 卖点密集区间长度
      + 0.3 * n(style_seconds)      # 款边界跨度（ADR-013 决策 3 信号表）
      + 0.2 * (1 - chat_ratio)      # 闲聊占比越低越好
      - 0.2 * dur_penalty           # 时长偏离 25–60s 的程度（0~1）
      - weight_repeat * repeat_penalty   # 上次选中过的款降权
```

`n(x)` = 本场通过 Step 1–2 的段内 min-max 归一化。
`style_seconds` = **款边界跨度**（该款从出现到消失的整段时长），
**不是**与本段重叠的时长 —— ADR 的理由是「主播停留越久 = 主推程度越高」。

**两类台账记录（ADR-013 决策 2.6）**：

| 字段 | 何时记 | 用途 | 性质 |
|---|---|---|---|
| `selected_count` | **预选择确认后**（`record_selections`） | 下次降权 | 软信号 |
| `edited_count` | **`smartedit` 成功后**（package.py） | R5 硬剔除 | 硬事实 |

**人工补款号**（ADR-013 决策 2.5）：`--fill-sku` 交互式问「匹配失败的入选段是哪个款」。
只问入选的（没入选的补了也白补）；不改变本次排序（排序按内容分算）；
补的款号记进台账 `sku` 字段 ⇒ R5 跨场去重随之生效。

产出：`segments/<id>/preselect.json`（含 `selected[]` 与 `rejected[]`）。

CLI：`uv run python scripts/run_preselect.py --root data --session <id> [--fill-sku]`

### 6.3.6 包装与标题覆盖（序 4.5，ADR-012）

```
① smartedit（8 豆）    模板随机（不传 --template-material-id）
② 下载成片
③ 本地 ffmpeg 覆盖标题（0 豆）
④ 成功后写台账
```

**顺序提交，不并发**；单条失败立即停。**提交即扣 8 豆、不可退** ⇒ 默认 dry-run。
标题覆盖矩形**必须可配置**（随机模板下标题区位置不同，STD-006 §2.1）。

**超时返回 `submitted` 状态，不自动重发** —— HTTP 504 可能是服务端已在跑，
重发会重复扣费。先查 `kaipai history-detail -r <session>` 确认状态。

**台账相关命令**（`run_package.py`）：

```bash
--set-sku KEY=SKU     # 人工补款号（ADR-013 V1 退化方案的落点）
--list-ledger         # 按 sku 分组列重复款（跨场去重的实际依据）
```

CLI：`uv run python scripts/run_package.py --root data --session <id> [--submit]`

### 6.3.7 文案生成（序 3.6，ADR-016）

**位置：预选择之后、包装之前。** 先选后写 —— 只为入选款生成，调用数减半；且晚于包装就要回改已落盘的 meta。

```
入选清单（preselect.json）
   ↓  该款 styles[] + 区间内 segments[].summary（带起止秒，是事实句）
LLM（MiniMax 既有客户端 + 营销写手人设 prompt）
   ↓  本地校验：basis 非空且落在该款区间 / title 长度 / hashtags 2–5 个 / JSON schema
segments/<id>/copy.json → package.py 写 meta 时按款号取
```

**三条硬约束**：

1. **每条主张必须带 `basis`（segment 起止秒）** —— 无依据即判该款文案失败、留空 + 警告，不编造（spec §4.1）。
2. **送 LLM 的 payload 不含款号 / 价格** —— 只用 `style_index` 索引，生成后本地回绑（spec §4.1 数据边界）。
3. **合规命中只标注不删** —— 词表命中写 `risk_flags`，交人决定，不静默改写。

**寓意可写**：纹样寓意（「鲤鱼跃龙门」→ 上进/考试/毕业）是新中式的卖点，**允许写**，但须带 `basis` 引主播原话；**不得**延伸为改运 / 招财 / 辟邪，也不得用宗教王室词（用户 2026-12-09 松绑）。

**语言**：**跟随口播（VO）**。`copy.language` 默认 `auto`，判定链 = 台账 `lang` → `analysis` 的 `_source` → config 显式值；判不出即停该款（ADR-016 决策 3b）。

**hashtag 固定 5 格结构**（ADR-017）：`[品类词] [丝绸] [新加坡] [马来西亚] [视频特有词]`。前 4 格账号级/品类级固定，LLM **只填第 5 格**（1 个差异化卖点，不重复前 4 格、无依据留空）。地域词语言（中文 vs 英文）待 T24 实测后定。

### 6.4 款图库同步（序 4）

**本地优先缓存**：先查 `cache/feishu_img/`，仅缺失的款才调飞书拉取。飞书读取**只读**，不写回、不上传。图库同步是独立步骤，失败不影响匹配用已有缓存跑。

### 6.5 LLM 匹配（序 5，后处理）

MiniMax-M4 一次调用喂「6 帧拼图 + 候选图拼图（48 格/页）」，直接输出匹配编号。`match.mode ∈ {off, llm, embedding}` 运行时可改。

**四条硬约束**：① 不阻塞主流程，失败只影响款号字段；② 可开关，关闭时零开销零副作用；③ 本地优先缓存；④ 批量一次调用，禁止逐帧/逐候选。

**⚠️ `max_tokens` 必须 ≥8000** —— 实测 3000 时 reasoning token 撞上限、推理被截断、content 返回空。

Prompt 关键设计：特征优先级 **面料图案 > 颜色组合 > 款式廓形**；显式忽略模特姿势/背景/灯光色差/文案横幅水印二维码；显式声明"图库图可能是营销拼贴图"；显式声明"人台 vs 真人会造成长度视觉差"；输出严格 JSON 含 `若无匹配` 字段。

### 6.6 上传账本（序 6）

JSON 数组（`ledger/upload.json`，同键替换），幂等键 = `(source_sha256, account)`（**开拍原片 hash**，不是待发布文件 —— [ADR-015](../../docs/adr/015-uploader-semi-auto.md) 决策 5）。独立于匹配成败。

**四态**：`PENDING` / `SUCCEEDED` / `SUBMITTED_UNVERIFIED` / `FAILED`。

⚠️ **`SUBMITTED_UNVERIFIED` 必须参与重复拦截** —— 回读失败的条目若记 `FAILED`，重跑会重发已发布的视频（spec §3.6 最危险状态）。

✅ **P-7 已落地**（强提醒 + 用户选择）。定时发布回读「找到 + 一致」→ 记 `SUCCEEDED` + `video_id` + message 注明预约时间（ADR-015 决策 8）。

### 6.7 环节 5 上传（序 7，半自动）

**形态：本地工具 + AI 会话，不写浏览器自动化代码**（[ADR-015](../../docs/adr/015-uploader-semi-auto.md) 决策 1）。不建 `uploader.py`。

| 步 | 谁 | 做什么 |
|---|---|---|
| 1 | 代码 | 批次规划 → 有 `warned` 即停 |
| 2 | 代码 | 读 `<key>.json` 生成填表载荷；`title` 空即停 |
| 3 | 代码 | 烧封面首帧 → `<key>.mp4`（[ADR-014](../../docs/adr/014-cover-burn-first-frame.md)） |
| 4 | AI | `DOM.setFileInputFiles` 注入文件路径（绕 user activation，全自动选文件）；核平台侧时长与本地一致 |
| 5 | AI | 填表 + 回读字段值；字段映射来自 config |
| 6 | **人** | **点发布**（放行权在人，决策 3） |
| 7 | AI | 回读「作品」列表 → 判据见决策 6 |
| 8 | 代码 | 落账（append-only，一条一记） |

**停线**：登录态失效 / 平台拒收 / 回读找不到 / 标题不符 / 人选错片 / 账号级弹窗 —— 全停剩余，零自动重试（spec §3.4）。
**回读失败不记 `FAILED`**，记 `SUBMITTED_UNVERIFIED`。

CLI：`scripts/run_upload_prepare.py`（步骤 1–3，纯本地）+ `scripts/record_upload.py`（已有，步骤 8）。

---

## 附录 A. 未决项

**未决项台账在 [docs/README.md](../../docs/README.md)（唯一权威位置）。** 本文件只链接，不复述。

本阶段（1.0）涉及的：**T2 / T16 / T17 / T18 / TODO-F1**（待验证）。Step 2 涉及 **T4 / T5 / T7 / T8**。已关闭且结论已写进本文件的有 **P-7**（§6.6 幂等语义）、**P-7a**（强提醒 + 用户选择，已落地）、**P-8**（§4 刻意不装）、**P-6 / C3**（§5.3 状态机 `deferred/`）。

## 附录 B. 实施顺序

**原则**：主流程先跑通，匹配作为后处理最后接。匹配不阻塞主流程，所以它没有理由排在前面；主流程一旦能出片，匹配随时可以补。

| 序 | 步骤 | 依赖 | 阻塞主流程 |
|---|---|---|---|
| 0 | ADR-004 的 12 项手工验证 | 需你配合登录 | — |
| 1 | 下载回放 | 序 0 | ✅ |
| 2 | 抽帧 + 场景切分 | 1 | ✅ |
| 3 | 切片落盘 | 2 | ✅ **主流程终点** |
| **3.5** | **预选择（配额挑款）** | 2 + chat 分析 | ✅ **必须在付费之前** |
| **3.6** | **文案生成（title/description/hashtags）** | 3.5 + analysis | ✅ 必须先于包装（meta 要写文案） |
| **4.5** | **包装（smartedit + 标题覆盖）** | 3.5 | ❌ 8 豆/条 |
| 4 | 款图库同步 | — | ❌ |
| 5 | LLM 匹配 | 3 + 4 | ❌ |
| 6 | 上传账本 | 3 | ❌ |
| **7** | **上传器（半自动）** | 3.5 + 4.5 + 6 + 表单探查 | ❌ **不阻塞主流程；真发布须单独授权** |

**⚠️ 序 3.5 与 4.5 是 ADR-013 / ADR-012 插入的**（2026-12-08）：

- **3.5 预选择必须在付费之前**（ADR-013 决策 1）—— 一旦 ``smartedit`` 提交，
  8 豆已扣、不可退。配额 **3–5 条/场**（23 豆/条 = 8 包装 + 15 封面），是**供给上限**（保证每条高质量），非预算硬约束。
- **4.5 包装** = 开拍 ``smartedit``（8 豆）+ 本地标题覆盖（0 豆）。

**当前状态：1.0 全链路闭环，已发布。** 序 0–7 全部实现并端到端走通（宋锦一条，2026-12-10 预约发布 18:00）。已 merge main + 打 tag `v1.0`（2026-12-10），下一步进 2.0。
