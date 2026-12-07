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

| 路径 | 内容 |
|---|---|
| `specs/001-live-clip-pipeline/spec.md` | 需求 spec（只讲 what / why） |
| `docs/adr/` | 架构决策留档 |
| `src/liveclip/` | 核心库：纯计算 + 本地文件 IO，**不含模型调用** |
| `scripts/` | CLI 入口，可直接 `uv run python scripts/<name>.py` |
| `tests/` | 测试断言由人写，AI 不改 |
| `data/`、`runs/` | 本地数据，**不入 git**（红线：代码备份，数据不备份） |

## 核心模块

| 模块 | 对应 spec 环节 | 职责 |
|---|---|---|
| `liveclip.probe` | 环节 1 | 媒体探测：时长 / 分辨率 / 音轨（PyAV） |
| `liveclip.ffmpeg` | 环节 1/2/3 | 定位并调用 imageio-ffmpeg 自带二进制 |
| `liveclip.segment` | 环节 2 | 款清单校验与切分计划生成 |
| `liveclip.audit` | 环节 3/4 | 成片机械校验 + append-only 审核结论落盘 |
| `liveclip.report` | 全环节 | 运行报告（显式列出全部成功/警告/失败条目） |
| `liveclip.upload` | 环节 5 | 上传幂等账本与逐条记录 |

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
