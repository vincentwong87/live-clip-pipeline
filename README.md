# liveclip — 直播切片流水线

把一场 TikTok 直播回放自动变成 N 条待审的挂车短视频。

**当前版本**：**2.0**（开发分支 `release/V2.0`，尚未打 tag）· 1.0 已发布（tag `v1.0`，2026-12-10）

| 我要看 | 去哪 |
|---|---|
| **怎么装、怎么跑** | 本文（下节） |
| 这次版本带来了什么 | [RELEASE_NOTES.md](RELEASE_NOTES.md) |
| 需求与边界（what / why） | [specs/](specs/) · 技术方案（how）见各 `plan.md` |
| 架构取舍与未决项台账 | [docs/README.md](docs/README.md) |
| 决策论证 | [docs/adr/](docs/adr/) |

## 环境

依赖用 **uv**，不用 pip：

```bash
uv sync          # 装依赖（锁版本，uv.lock 入 git）
uv run pytest    # 跑测试
uv run ruff check .
uv run mypy
```

若当前网络访问 `pypi.org` 受限，可用镜像（不改仓库配置）：

```bash
UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple uv sync
```

Python 版本要求：**≥ 3.11**（见 `pyproject.toml`）。
2.0 新增本地 ASR 依赖（`funasr` / `torch` / `torchaudio`），`uv sync` 会一并装上，**不需要系统 ffmpeg**。

## 外部依赖（跑通整条流水线前必须就绪）

本仓库只管代码，**不打包外部服务与凭据**。缺任一，对应环节直接失败：

| 依赖 | 用于环节 | 配置方式 | 缺失后果 |
|---|---|---|---|
| Python 3.11+ + uv | 全部 | `uv sync` | 装不上 / 跑不起来 |
| **本地 ASR 模型** | 2.0 理解通道 | `[steps.asr]` 配 `iic/SenseVoiceSmall`（首次运行需下载权重，离线环境需预置） | 转写失败 |
| **MiniMax M3.1-Flash** | 2.0 分析 / 组级文案 / 封面文案 | `~/.workbuddy/models.json`，条目 `{ "id": "MiniMax-M3.1-Flash", "apiKey": "...", "url": "..." }` | analyze / subcopy / cover 失败 |
| **MiniMax M4** | 2.0 款号匹配 / 封面视觉识别 | `~/.workbuddy/models.json`，条目 `{ "id": "MiniMax-M4", ... }` | match / cover 视觉部分失败 |
| 飞书自建应用 | 选品表只读 | 环境变量 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`（对下表的 base_id/table_id 有读权限） | gallery 拉不到选品清单 |
| 飞书 Base / 表 ID | 选品表只读 | 环境变量 `FEISHU_BASE_ID` / `FEISHU_TABLE_ID`（**仓库不写真值**；`config.toml [steps.gallery]` 留空即用环境变量） | gallery 拉不到选品清单 |
| 开拍（AI 视频生成服务） | 成片生成 + 封面出图 | `config.toml [steps.package]`（成片 8 豆/条）/ `[steps.cover]`（出图 15 豆/条，提交即扣） | package 无成片 |
| TikTok 账号 + Chrome | 5 发布 | Chrome 带 `--remote-debugging-port=9222` 且已登录（见 [docs/README.md](docs/README.md)「运行前置」） | 发布连不上 9222 |
| 回放直链 | 1 下载 | 环境变量 `LIVECLIP_REPLAY_URL` + `LIVECLIP_REPLAY_ID`（签名 URL 不进命令行） | download 无 URL |

ffmpeg **不在**此列——用 imageio-ffmpeg 自带二进制（spec §4.2 红线），无需系统安装；可用 `LIVE_CLIP_FFMPEG` 覆盖。

## 快速上手

一条成片从回放到发布的完整链路。`run_batch.py` 是串流程薄编排（subprocess 顺序调用 + 人工关口断点，ADR-018），也可按步骤单独跑。各脚本参数以 `--help` 为准。

```bash
# 0. 起 Chrome（登录态）+ 设环境变量
export LIVECLIP_REPLAY_URL="<签名直链>" LIVECLIP_REPLAY_ID="<回放ID>"
export FEISHU_APP_ID="<app_id>" FEISHU_APP_SECRET="<app_secret>"
export FEISHU_BASE_ID="<base_id>" FEISHU_TABLE_ID="<table_id>"

# 1. 下载回放（本地文件则用 ingest_local.py 导入）
uv run python scripts/download_replay.py --replay-id <回放ID> --url <直链>

# 2. 串流程（后半段默认走 2.0 recut 线）
uv run python scripts/run_batch.py --session <场次ID> --replay <回放ID> --url <直链> --account <账号>

# 3. 上传准备（纯本地，出 title/description/hashtags/payload）
uv run python scripts/run_upload_prepare.py --session <场次ID> --account <账号>

# 4. 发布（半自动，HITL 点发布）—— 机制见 STD-009
#    当前：AI 会话按 STD-009 操作浏览器填表，人确认后点「预约发布」

# 5. 记账 + 验幂等 + 归档
uv run python scripts/record_upload.py --account <账号> --result '<json>'
uv run python scripts/check_upload_ledger.py
uv run python scripts/archive_session.py --session <场次ID>
```

### 2.0 常用开关

| 开关 | 作用 |
|---|---|
| `--dry-run` | 只打印要执行的命令序列，**不真跑** |
| `--line recut` / `--line preselect` | 后半段走 2.0 主线（默认）/ 1.0 兜底线（保留不删） |
| `--max-items N` | 成本闸门，最多出几条成片（8 豆/条，默认 5，`0` = 不限） |
| `--skip-existing` | 重跑/续跑时跳过已出片条目，不重复烧豆 |
| `--resume-from <step>` | 从某一步续跑（人工确认后重跑用） |
| `--apply-labels` | manual 档人工标完款号后续跑（配 `--resume-from match`） |
| `--session` 给多次 | **多场批量**，按给定顺序逐场跑；排期自动错峰 |

### 两条线怎么选

- **`recut`（默认，2.0 主线）**：续切 → 相邻卖点组 → 组级文案 → 八维打分排序 → 款号匹配 → 15s 精剪成片 → 打包 → 封面。
- **`preselect`（1.0 兜底）**：按款粗切 → 预选 → 文案 → 包装。保留不删，用于对照与回退。

前半段（下载 → 切分 → 预筛 → ASR → 分析）两条线共用。

> 发布（步骤 4）是**写操作、放行权在人**：填表后必须停在点发布前，人工页面确认后带 `--confirm` 才点（[STD-009](docs/standards/009-tiktok-publish-sop.md) §2.5）。

## 目录结构

**代码与文档（入 git）**

| 路径 | 内容 |
|---|---|
| `specs/001-live-clip-pipeline/` | 1.0 需求基线（已冻结）+ `plan.md` |
| `specs/002-live-clip-pipeline-v2/` | 2.0 需求 + `plan.md`（实施计划） |
| `RELEASE_NOTES.md` | 版本级摘要（每次拿到什么、怎么跑、有什么限制） |
| `docs/standards/` | 长期约定（怎么做事，不会被 supersede） |
| `docs/research/` | 调研证据 |
| `docs/adr/` | 架构决策留档（会被取代） |
| `src/liveclip/core/` | 工具层：纯计算 + 本地文件 IO（config/workspace/errors/report/ffmpeg/probe/hashing/meta/outcome/retry/memguard），**不含模型调用** |
| `src/liveclip/` | 业务层（拍平）：audit/burn/copy/cover/cut/download/feishu/frames/gap/l1/ledger/match/package/preselect/segment/upload **+ prescreen/asr/analyze/subclip/subcopy/scoring/trim15/concat/entrypoint/publish/glossary/framesignals/lowinfo** |
| `src/liveclip/steps/` | 编排层：实现 `run(ws, cfg, report) -> StepOutcome` 契约 |
| `scripts/` | CLI 薄壳，只做参数解析 + 退出码 |
| `tests/` | 测试断言由人写，AI 不改 |
| `archive/` | 一次性诊断脚本留档（结论已进 docs/research/） |
| `config.toml` | 全部阈值与策略配置（不进代码） |

**数据（全部不入 git）**

`data/` 是唯一数据根，由 `Workspace` 派生（`src/liveclip/core/workspace.py`）。四类生命周期（ADR-020）：

| 类别 | 路径 | 处置 |
|---|---|---|
| **持久** | `data/ledger/` | **本地保留，不入 git**（含真实 video_id / 款号 / 发布记录） |
| **交付** | `data/sessions/<session_id>/clips/_packaged/`、`data/reports/` | 本地保留 |
| **中间** | `data/sessions/<session_id>/raw/<replay_id>.mp4`、`segments/`、`clips/_dense`/`_pending`/`_cover`、`unmatched/` | 默认归档，`--purge` 删 |
| **缓存** | `data/cache/` | 可再生，随时可删 |

**场次内聚**（ADR-018 决策 9）：一场直播的所有中间态与交付态都在
`data/sessions/<session_id>/` 下 —— 多场并行互不覆盖，归档/删除 = 挪一个目录。
**账本 `data/ledger/` 保持全局**（查重 / 上传幂等 / 删除回填都是跨场的）。

**归档**：`scripts/archive_session.py --session <session_id>` 把中间态挪进 `data/archive/<session_id>/`，保留 `_packaged` + `ledger` + `reports`。

**路径约定**：所有 CLI 的 `--root` 默认 `data`，不在仓库根另建数据目录。
文件命名规则（`<replay_id>.mp4` / `<起>-<止>`）属各步骤业务语义，不由 `Workspace` 派生。

## 核心模块

| 模块 | 对应环节 | 职责 |
|---|---|---|
| `liveclip.core.probe` | 1 | 媒体探测：时长 / 分辨率 / 音轨（PyAV） |
| `liveclip.core.ffmpeg` | 1/2/3 | 定位并调用 imageio-ffmpeg 自带二进制 |
| `liveclip.download` | 1 | 分片下载 + Range 续传 + 片级重试 |
| `liveclip.gap` | 2 | 空档检测（信号 → 组合策略 → 切分，三层） |
| `liveclip.cut` | 2 | 按计划切片落盘 |
| `liveclip.prescreen` | 2 | **2.0** 零成本本地信号预筛（兜底闸门，淘汰留痕 + 强制保留） |
| `liveclip.asr` | 2 | **2.0** 本地 ASR 转写（SenseVoice），落盘一次四处只读 |
| `liveclip.steps.analyze` | 2 | **2.0** LLM 逐段理解，产出 dense_ranges（款号不进 LLM） |
| `liveclip.subclip` | 2 | **2.0** 按 dense 续切，切点吸附句边界 |
| `liveclip.steps.subcopy` | 3 | **2.0** 相邻卖点组级文案（gap≤50 聚类 + 术语词表层纠错） |
| `liveclip.steps.scoring` | 3 | **2.0** 八维质量分排序（取代闸门淘汰） |
| `liveclip.match` | 3 | **2.0** 款号 + 封面帧 + 画面描述（llm / manual 两档） |
| `liveclip.trim15` + `concat` | 3 | **2.0** Top3 卖点 × 15s 滑窗精剪 + 去重叠拼接 |
| `liveclip.cover` | 3 | **2.0** 双图视觉识别 + 11 字段框架 + 品类自判 |
| `liveclip.audit` | 3/4 | 成片机械校验 + append-only 审核结论落盘 |
| `liveclip.core.report` | 全环节 | 运行报告（显式列出全部成功/警告/失败条目） |
| `liveclip.upload` | 5 | 上传幂等账本与逐条记录 |
| `liveclip.core.workspace` | 全环节 | 落盘路径派生（只到目录层，无行为） |
| `liveclip.preselect` | 1.0 兜底线 | 款级预选（保留不删，见 `--line preselect`） |
| `liveclip.package` | 3 | 开拍 smartedit 包装成片（8 豆/条） |

## 实现状态

| 环节 | 状态 | 保留 |
|---|---|---|
| 1 下载 | ✅ 已实现 | 回放直链仍需人工抓取（浏览器 CDP 或手动复制，见 RES-007） |
| 2 切分 / 预筛 / ASR / 理解 / 续切 | ✅ 2.0 已实现 | 预筛淘汰率 0.0% 是**健康态**（真实回放无黑屏/断流），不是失效 |
| 3 选片 / 文案 / 精剪 / 打包 / 封面 | ✅ 2.0 已实现 | 依赖开拍服务（成片 8 豆 + 出图 15 豆）；llm 档款号自动匹配率 4/7 |
| 4 待审 / 质检 | ✅ 已实现 | 放行判据可配置，**定义权始终在人** |
| 5 上传 / 发布 | ✅ 半自动闭环 | HITL 点发布；AI 质检通过可自动放行 |

## 约束（来自 spec §4）

- 视频处理统一用 `imageio-ffmpeg` 的二进制，不依赖系统 ffmpeg。
- 本地运行不进容器。
- 上传前必须人工显式确认；上传是写操作，**零自动重试**。
- 审核结论 append-only 单独落盘，不随目录重跑而丢失。
- 测试断言由人写，AI 不许改。
