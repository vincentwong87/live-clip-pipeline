# liveclip — 直播切片流水线

把一场 TikTok 直播回放自动变成 N 条待审的挂车短视频。

**版本**：3.0 开发中（`release/v3.0`：快手素材 → 剪辑 → 国内三平台带货（抖音 / 视频号 / 小红书））· **2.4 已发布**（PR #16；tag `v2.4`）· 2.3 已发布（PR #15；tag `v2.3`）· 2.1 已发布（PR #10；tag `v2.1`）· 2.0 已发布（tag `v2.0`）· 1.0 已发布（tag `v1.0`）
**去哪看**：版本摘要 [RELEASE_NOTES.md](RELEASE_NOTES.md)｜需求 [specs/](specs/)｜决策与台账 [docs/README.md](docs/README.md)

## 环境

依赖用 **uv**（Python ≥ 3.11）：

```bash
uv sync
uv run pytest && uv run ruff check . && uv run mypy
```

访问 `pypi.org` 受限时可临时用镜像：`UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple uv sync`。
2.0 起本地 ASR 依赖（`funasr` / `torch`）随 `uv sync` 安装；**不需要系统 ffmpeg**（用 imageio-ffmpeg 自带二进制）。

## 外部依赖（缺任一项，对应环节失败）

| 依赖 | 用于 | 配置 |
|---|---|---|
| 本地 ASR 模型 `iic/SenseVoiceSmall` | 转写 | `config.toml [steps.asr]`（首次需下载权重） |
| MiniMax M3.1-Flash / M4 | 分析、文案、匹配、封面视觉 | `~/.workbuddy/models.json` |
| 飞书自建应用 + Base/表 ID | 选品表只读 | `~/.workbuddy/secrets.env`（STD-012，环境变量作临时覆盖） |
| 开拍服务 | 成片包装（8 豆/条）、封面出图（15 豆/条） | `config.toml [steps.package]` / `[steps.cover]` |
| TikTok 账号 + Chrome（9222 端口已登录） | 发布 | 见 [docs/README.md](docs/README.md)「运行前置」 |
| 回放直链 | 下载 | 环境变量 `LIVECLIP_REPLAY_URL` / `LIVECLIP_REPLAY_ID` |

## 快速上手

```bash
# 1. 下载回放（本地文件可用 ingest_local.py）
uv run python scripts/download_replay.py --replay-id <回放ID> --url <直链>

# 2. 串流程（默认走 2.0 recut 主线；--dry-run 先看命令序列）
uv run python scripts/run_batch.py --session <场次ID> --replay <回放ID> --url <直链> --account <账号>

# 3. 上传准备（本地生成 title/description/hashtags/payload）
uv run python scripts/run_upload_prepare.py --session <场次ID> --account <账号>

# 4. 发布（默认 recheck：填到点发布前停下，人确认后点；机制见 STD-009）
uv run python scripts/run_publish.py --session <场次ID> --account <账号> --mode recheck

# 5. 对账回填 / 记账 / 归档
uv run python scripts/reconcile_upload.py --account <账号>
uv run python scripts/record_upload.py --account <账号> --result '<json>'
uv run python scripts/archive_session.py --session <场次ID>
```

资产候选（每场自动产出术语/纠错候选）：`uv run python scripts/apply.py list` 看清单 → `confirm <id>` / `reject <id>` / `edit <id> --word ...`，确认后下一场生效（唯一写入口；台账 `data/assets/ledger.jsonl`）。

**常用开关**（`run_batch.py`）：`--dry-run` 只打印不执行｜`--line recut|preselect` 主线/1.0 兜底｜`--style original|dense` 风格二选一（默认 original，dense 显式指定）｜`--max-items N` 成本闸门｜`--skip-existing` 跳过已出片｜`--resume-from <step>` 续跑｜`--apply-labels` manual 档标完款号续跑｜多次 `--session` 多场批量。

**换账号**：账号级规则（话题固定格 / 发布位置 / 错峰时间槽 / 每日上限 / 词库指针）集中在 `config.toml [accounts.<名>]`；加一段 + 传 `--account <名>` 即可，缺配硬报错。

**两条线**：`recut`（默认，2.0 主线：续切 → 卖点组 → 文案 → 打分排序 → 款号匹配 → 精剪成片 → 打包 → 封面）与 `preselect`（1.0 兜底）。前半段（下载 → 切分 → 预筛 → ASR → 分析）共用。

> 发布是写操作、放行权在人：默认停在点发布前，人工确认后才点（[STD-009](docs/standards/009-tiktok-publish-sop.md)）。

## 目录

| 路径 | 内容 |
|---|---|
| `specs/001-*` `specs/002-*` `specs/003-live-clip-pipeline-v21/` | 1.0 冻结基线｜2.0 需求与 plan｜2.1 需求 |
| `docs/` | `standards/` 长期约定 · `research/` 调研证据 · `adr/` 决策留档 · `README.md` 索引与未决项台账 |
| `src/liveclip/core/` | 工具层（配置 / 工作区 / ffmpeg / 报告 / 重试等） |
| `src/liveclip/` · `steps/` | 业务模块与编排层（每步 `run(ws,cfg,report) -> StepOutcome`） |
| `scripts/` | CLI 薄壳；`tests/` 测试 |
| `config.toml` | 全部阈值与策略 |
| `data/`（不入 git） | 唯一数据根：`sessions/<id>/` 一场一目录，`ledger/` 全局账本（查重/幂等/回填跨场） |

## 约定

- 视频处理统一用 imageio-ffmpeg 自带二进制，不依赖系统 ffmpeg；本地运行不进容器。
- 上传是写操作：必须人工确认、零自动重试；审核结论 append-only 落盘。
- 文本精度 100% 不放宽（面料术语/封面/字幕不允许错字）；AI 不改测试断言。
