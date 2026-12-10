# 测试指南

> 本文是「怎么给这个项目写测试」的操作手册。**权威规范在 [STD-002](../docs/standards/cross-cutting-and-testing.md)**（测试分层 + marker 约定 + 退出码 + 断言红线）。本文只写操作步骤和本项目特有的判据，不复述规范。

## 1. 跑测试

```bash
# 全量（CI 同款：排除 network 标记的用例）
uv run pytest -m "not network"

# 本地全量（含 network 用例，需外部服务就绪）
uv run pytest

# 单文件 / 单用例
uv run pytest tests/test_upload.py
uv run pytest tests/test_upload.py::test_same_sha_different_style_code_is_not_two_uploads

# 覆盖率报告
uv run pytest -m "not network" --cov=liveclip --cov-report=term-missing
```

## 2. marker 约定（详见 STD-002 §3.1）

| marker | 含义 | CI |
|---|---|---|
| `slow` | 需要真实媒体解码（scan / cut / compose），素材由 conftest 用 lavfi 现场合成 | ✅ 跑 |
| `network` | 需要外部服务 / 网络 / 模型（飞书 API / LLM / 下载 / 本地 ASR） | ❌ CI 排除，仅本地跑 |

**新增任何网络 / 模型依赖的测试，必须标 `@pytest.mark.network`**，否则 CI 会去下载 / 调网，违背「CI 不下载任何东西」。

## 3. conftest 提供的 fixture

| fixture | 作用 |
|---|---|
| `ffmpeg_path` | imageio-ffmpeg 自带的 ffmpeg 路径（不依赖系统 ffmpeg） |
| `make_video(duration, with_audio, name)` | 合成测试视频（lavfi 现场生成，无音轨 / 有音轨） |
| `sample_clip` | 假成片文件（任意字节，只要能算 hash），用于审核 / 审计测试 |

## 4. P0 判据清单（本项目特有的业务边界）

这两类判据是「错了代价最大」的边界，改动相关代码必须回归对应文件。

### 4.1 上传幂等（tests/test_p0_upload_idempotency.py）

幂等键 = `(source_sha256, account)`（ADR-015 决策 5）。5 条：

1. 款号不同但 sha 相同 → 判已上传（**款号不是幂等键**，是元数据）
2. 「发过但已删」≠「发过」（D-3）→ 平台侧删除回填后可重传
3. `FAILED` 记录不阻塞
4. `PENDING` 记录不阻塞
5. `SUBMITTED_UNVERIFIED`（回读未确认）**必须拦截** —— 最危险的半发布态，可能已点发布但回读失败，重跑会重发

### 4.2 预选择判据（tests/test_p0_preselect.py）

6 个剔除原因（断言用 `RejectReason` 常量，不靠字符串）：

| 原因 | 判据 |
|---|---|
| R1 | 段内重叠 ≥2 款 |
| R2 | 空镜 / 低运动占比 > 30% |
| R3 | 闲聊占比 > 50% |
| R4 | 无卖点（卖点密集区间缺失或 < 3s） |
| R5 | 已剪过（edited_count ≥ 1，按 SKU 跨场累计） |
| R6 | 卖点密集区间 < 20s |

配额截断（Step 4，3 条）：截断记 overflow、不足不补、score 降序取前 N。

## 5. 分工边界（不可越界）

| 角色 | 职责 |
|---|---|
| 03 编码 | 只写实现，**不碰测试** |
| 04 单测 | 为 03 的实现补单测（tests/ 下 test_*.py） |
| 05 自动化 | 集成 / 端到端自动化 + CI 配置 |

**红线（STD-002 §5）**：测试断言不许 AI 改。AI 发现断言固化了错误行为，只能报告，由人决定。

## 6. 新增测试 checklist

1. 放对文件：`tests/test_<模块>.py`
2. 依赖网络 / 模型 → 标 `@pytest.mark.network`
3. 用 conftest fixture 造素材，不要写死真实文件路径
4. 断言用常量（`RejectReason` / 枚举），不靠字符串
5. 跑 `uv run pytest -m "not network"` 确认全绿再提交
