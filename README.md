# liveclip — 直播切片流水线（spec 001）

把一场 TikTok 直播回放自动变成 N 条待审的挂车短视频。

本仓库只实现 `specs/001-live-clip-pipeline/spec.md` 已定稿的部分，不改 spec。
架构取舍见 [`docs/README.md`](docs/README.md)；依赖准入见 [`docs/standards/dependency-admission.md`](docs/standards/dependency-admission.md)。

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

## 外部依赖（跑通整条流水线前必须就绪）

本仓库只管代码，**不打包外部服务与凭据**。缺任一，对应环节直接失败：

| 依赖 | 用于环节 | 配置方式 | 缺失后果 |
|---|---|---|---|
| Python 3.11+ + uv | 全部 | `uv sync` | 装不上 / 跑不起来 |
| MiniMax LLM 凭据 | 3 款匹配、2.6 文案 | `~/.workbuddy/models.json`，条目 `{ "id": "MiniMax-M4", "apiKey": "...", "url": "..." }` | match / copy 直接失败 |
| 飞书自建应用 | 选品表只读 | 环境变量 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`（对下表的 base_id/table_id 有读权限） | gallery 拉不到选品清单 |
| 飞书 Base / 表 ID | 选品表只读 | 环境变量 `FEISHU_BASE_ID` / `FEISHU_TABLE_ID`（**仓库不写真值**；`config.toml [steps.gallery]` 留空即用环境变量） | gallery 拉不到选品清单 |
| 开拍（AI 视频生成服务） | 3 成片生成 | `config.toml [steps.package]`（8 豆/条，提交即扣） | package 无成片 |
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

# 2. 串流程：切分 → 匹配 → 预选择 → 包装（批量主入口）
uv run python scripts/run_batch.py --session <场次ID> --replay <回放ID> --url <直链> --account <账号>

# 3. 上传准备（纯本地，出 title/description/hashtags/payload）
uv run python scripts/run_upload_prepare.py --session <场次ID> --account <账号>

# 4. 发布（半自动，HITL 点发布）—— 机制见 STD-009；脚本化进行中
#    当前：AI 会话按 STD-009 操作浏览器填表，人确认后点「预约发布」

# 5. 记账 + 验幂等 + 归档
uv run python scripts/record_upload.py --account <账号> --result '<json>'
uv run python scripts/check_upload_ledger.py
uv run python scripts/archive_session.py --session <场次ID>
```

> 发布（步骤 4）是**写操作、放行权在人**：填表后必须停在点发布前，人工页面确认后带 `--confirm` 才点（[STD-009](docs/standards/009-tiktok-publish-sop.md) §2.5）。

## 目录结构

**代码与文档（入 git）**

| 路径 | 内容 |
|---|---|
| `specs/001-live-clip-pipeline/` | `spec.md`（what/why）+ `plan.md`（how） |
| `docs/standards/` | 长期约定（怎么做事，不会被 supersede） |
| `docs/research/` | 调研证据 |
| `docs/adr/` | 架构决策留档（会被取代） |
| `src/liveclip/core/` | 工具层：纯计算 + 本地文件 IO（config/workspace/errors/report/ffmpeg/probe/hashing/meta/outcome），**不含模型调用** |
| `src/liveclip/` | 业务层（拍平）：audit/burn/copy/cover/cut/download/feishu/frames/gap/l1/ledger/match/package/preselect/segment/upload |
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

**场次内聚**（2.0，ADR-018 决策 9）：一场直播的所有中间态与交付态都在
`data/sessions/<session_id>/` 下 —— 多场并行互不覆盖，归档/删除 = 挪一个目录。
**账本 `data/ledger/` 保持全局**（查重 / 上传幂等 / 删除回填都是跨场的）。

**归档**：`scripts/archive_session.py --session <session_id>` 把中间态挪进 `data/archive/<session_id>/`，保留 `_packaged` + `ledger` + `reports`。

**路径约定**：所有 CLI 的 `--root` 默认 `data`，不在仓库根另建数据目录。
文件命名规则（`<replay_id>.mp4` / `<起>-<止>`）属各步骤业务语义，不由 `Workspace` 派生。

## 核心模块

| 模块 | 对应 spec 环节 | 职责 |
|---|---|---|
| `liveclip.core.probe` | 环节 1 | 媒体探测：时长 / 分辨率 / 音轨（PyAV） |
| `liveclip.core.ffmpeg` | 环节 1/2/3 | 定位并调用 imageio-ffmpeg 自带二进制 |
| `liveclip.download` | 环节 1 | 分片下载 + Range 续传 + 片级重试 |
| `liveclip.gap` | 环节 2 | 空档检测（信号 → 组合策略 → 切分，三层） |
| `liveclip.cut` | 环节 2 | 按计划切片落盘 |
| `liveclip.segment` | 环节 2 | 款清单校验（V1b 前的历史实现） |
| `liveclip.match` | 环节 3 | 帧 ↔ 候选图匹配（**V1b，暂冻**） |
| `liveclip.audit` | 环节 3/4 | 成片机械校验 + append-only 审核结论落盘 |
| `liveclip.core.report` | 全环节 | 运行报告（显式列出全部成功/警告/失败条目） |
| `liveclip.upload` | 环节 5 | 上传幂等账本与逐条记录 |
| `liveclip.core.workspace` | 全环节 | 落盘路径派生（只到目录层，无行为） |

## 实现状态

| 环节 | 状态 | 保留 |
|---|---|---|
| 1 下载 | ✅ 已实现 | 回放直链仍需人工抓取（浏览器 CDP 或手动复制，见 RES-007） |
| 2 切分 / 匹配 / 预选择 | ✅ 已实现 | 匹配 LLM 款号、预选权重是实测前的先验 |
| 3 成片（开拍） | ✅ 已实现 | 依赖开拍服务，8 豆/条（ADR-012） |
| 5 上传 / 发布 | ✅ 半自动闭环 | HITL 点发布，脚本化进行中（STD-009） |

## 约束（来自 spec §4）

- 视频处理统一用 `imageio-ffmpeg` 的二进制，不依赖系统 ffmpeg。
- 本地运行不进容器。
- 上传前必须人工显式确认；上传是写操作，**零自动重试**。
- 审核结论 append-only 单独落盘，不随目录重跑而丢失。
- 测试断言由人写，AI 不许改。
