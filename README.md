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

**数据（不入 git，唯一例外：`data/ledger/`）**

`data/` 是唯一数据根，由 `Workspace` 派生（`src/liveclip/core/workspace.py`）。四类生命周期（ADR-020）：

| 类别 | 路径 | 处置 |
|---|---|---|
| **持久** | `data/ledger/` | **入 git**（幂等闸门，红线例外） |
| **交付** | `data/clips/<replay_id>/_packaged/`、`data/reports/` | 本地保留 |
| **中间** | `data/raw/<replay_id>.mp4`、`data/segments/`、`data/clips/<replay_id>/_dense`/`_pending`/`_cover`、`data/unmatched/` | 默认归档，`--purge` 删 |
| **缓存** | `data/cache/` | 可再生，随时可删 |

**归档**：`scripts/archive_session.py --session <replay_id>` 把中间态挪进 `data/archive/<replay_id>/`，保留 `_packaged` + `ledger` + `reports`。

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

## 尚未实现（受 spec 开放问题阻塞）

| 能力 | 阻塞原因 |
|---|---|
| 环节 1 自动化下载 | spec Q3：回放页面路径与保留期未定 |
| 环节 3 成片生成 | spec Q2/Q5：30s 结构模板未定 |
| 环节 5 浏览器上传 | spec Q10：账号类型未定（能否挂车）；Q9 商品 ID 来源 |

## 约束（来自 spec §4）

- 视频处理统一用 `imageio-ffmpeg` 的二进制，不依赖系统 ffmpeg。
- 本地运行不进容器。
- 上传前必须人工显式确认；上传是写操作，**零自动重试**。
- 审核结论 append-only 单独落盘，不随目录重跑而丢失。
- 测试断言由人写，AI 不许改。
