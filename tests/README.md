# 测试指南

> 本文是「怎么给这个项目写测试」的操作手册 + 分层方案 + 用例清单。**权威规范在 [STD-002](../docs/standards/cross-cutting-and-testing.md)**（测试分层 + marker 约定 + 退出码 + 断言红线）。本文只写操作步骤和本项目特有的判据，不复述规范。

## 0. 测试分层方案（方案 B：轻目录 + marker）

| 层 | 目录 | 归属 | 粒度 | 跑法 | 失败语义 |
|---|---|---|---|---|---|
| unit 单测 | `tests/`（根） | 04 | 函数/模块级，进程内 mock | 每次改代码：`pytest -m "not network and not e2e"` | 某函数坏了，好定位 |
| e2e 端到端 | `tests/e2e/` | 05 | 完整 `run_batch` 链路，子进程 + sitecustomize 打桩 | 发布前 / CI：`pytest -m e2e` | 链路断在哪要排查 |

**设计取舍**：只按目录分两层、用 marker 做 CI 过滤，**不按层拆包**（`tests/e2e/` 不加 `__init__.py`，测试文件裸 import 同目录设施）。e2e 文件保留原文件名、只挪目录，避免无谓的 import 改动和 git 历史折腾。

### marker 对照表

| marker | 含义 | 目录归属 | CI |
|---|---|---|---|
| `slow` | 需要真实媒体解码（`scan` / `cut` / `compose`），素材由 conftest 用 lavfi 现场合成 | `tests/`（unit 层） | ✅ 随 test job 跑 |
| `network` | 需要外部服务 / 网络 / 模型（飞书 API / LLM / 下载 / 本地 ASR） | 任意 | ❌ CI 排除，仅本地跑 |
| `e2e` | 完整 `run_batch` 链路或整段流水线（子进程 + sitecustomize 打桩），慢 | `tests/e2e/` | ✅ 单独 e2e job（timeout 30min，不带 coverage） |

**`slow` 与 `e2e` 的区别**：`slow` = 仍在 unit 层的「需要真实媒体解码」的单测（pid 内同步调用）；`e2e` = 独立成层的完整链路测试（起子进程、真产物流转、真关口触发）。e2e 用例**不叠加 `slow`**（不造成 filter 语义交叠）。

## 1. 跑测试

```bash
# 单测（每次改代码跑，CI test job 同款：排除 network 与 e2e）
uv run pytest -m "not network and not e2e"

# e2e（发布前 / CI e2e job：完整链路，慢）
uv run pytest -m e2e

# 全量（含 e2e，排除 network）
uv run pytest -m "not network"

# 本地全量（含 network 用例，需外部服务就绪）
uv run pytest

# 单文件 / 单用例
uv run pytest tests/test_upload.py
uv run pytest tests/test_upload.py::test_same_sha_different_style_code_is_not_two_uploads
uv run pytest tests/e2e/test_smoke_recut.py

# 覆盖率报告（单测层）
uv run pytest -m "not network and not e2e" --cov=liveclip --cov-report=term-missing
```

## 2. marker 约定（详见 STD-002 §3.1）

| marker | 含义 | CI |
|---|---|---|
| `slow` | 需要真实媒体解码（scan / cut / compose），素材由 conftest 用 lavfi 现场合成 | ✅ 随 test job 跑 |
| `network` | 需要外部服务 / 网络 / 模型（飞书 API / LLM / 下载 / 本地 ASR） | ❌ CI 排除，仅本地跑 |
| `e2e` | 端到端 / 集成测试（完整链路，子进程 + 打桩），慢 | ✅ 单独 e2e job 跑 |

**新增任何网络 / 模型依赖的测试，必须标 `@pytest.mark.network`**，否则 CI 会去下载 / 调网，违背「CI 不下载任何东西」。

## 3. conftest 提供的 fixture

`tests/conftest.py` 对 `tests/e2e/` 自动生效（pytest 向上查找），无需重复定义。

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
| 04 单测 | 为 03 的实现补单测（`tests/` 根下 `test_*.py`，unit 层） |
| 05 自动化 | 集成 / 端到端自动化（`tests/e2e/` 下 `test_*.py`）+ CI 配置 |

**红线（STD-002 §5）**：测试断言不许 AI 改。AI 发现断言固化了错误行为，只能报告，由人决定。

## 6. 用例清单

合计 **378** 例（unit 369 + e2e 9）。用例数由 `uv run pytest --collect-only -q` 统计。

| 测试文件 | 覆盖点 | 用例数 | marker |
|---|---|---|---|
| `tests/test_audit.py` | 待审目录机械校验（元数据齐备 / 命名合规）、审核日志 append-only、sha256 一致性 | 13 | — |
| `tests/test_burn.py` | 封面烧帧 ffmpeg 参数（SAR 统一、保留编码与音轨、成片可播放） | 3 | slow（部分） |
| `tests/test_check_dependencies.py` | 依赖准入机械化门禁（每个依赖须写明用途 / 环节） | 9 | — |
| `tests/test_cover.py` | 封面：四品类字段归属、套装 / 分层判据、文案与 prompt、时间轴（不调真实 LLM / 开拍） | 45 | — |
| `tests/test_cut.py` | 切片落盘：起止对齐、时长与音轨、非法区间 / 缺源硬失败 | 6 | slow（部分） |
| `tests/test_deletion.py` | D-3 平台侧删除回填：「发过但已删」≠「发过」（不硬剔除、不拦重传） | 7 | — |
| `tests/test_download.py` | 回放下载：分片 + Range + 位图落盘、失败处理（MockTransport 替换传输层） | 13 | — |
| `tests/test_gap.py` | 空档检测（纯函数）：运动量主信号、分层组合、切分边界 | 25 | — |
| `tests/test_match_result.py` | 匹配结果收敛：dedup 消费容错（缺失 / 损坏 → 空集不阻断） | 8 | — |
| `tests/test_memguard.py` | 内存分级 tier 与 ASR 预检护栏（低内存硬失败） | 19 | — |
| `tests/test_meta.py` | 同名元数据 sidecar：空值原则（无来源留空不编造） | 4 | — |
| `tests/test_orchestration.py` | 编排层纯函数：双线步骤序、关口条件、resume 语义、失败中止（不真跑 pipeline） | 46 | — |
| `tests/test_p0_preselect.py` | P0 预选择判据：R1–R6 原因编号正确 + 配额截断（见 §4.2） | 9 | — |
| `tests/test_p0_upload_idempotency.py` | P0 上传幂等边界：幂等键 / D-3 / 半发布态拦截（见 §4.1） | 5 | — |
| `tests/test_package.py` | 环节 3 包装：smartedit 参数、调用顺序、记账时机、失败处理（mock 开拍） | 32 | slow（部分） |
| `tests/test_preselect.py` | 预选择全流程：R1–R5、打分归一化、配额截断、空输入 / 全剔除 | 48 | — |
| `tests/test_probe.py` | 媒体探测（时长 / 分辨率 / 音轨，不依赖系统 ffmpeg） | 7 | — |
| `tests/test_report.py` | 运行报告：显式列出失败款数（不能只报完成） | 6 | — |
| `tests/test_scoring.py` | 2.0 选片打分：八维权重 / 校准阈值、时长超限不降分、选组拆筐 | 11 | — |
| `tests/test_segment.py` | 按款切分校验规则与失败分级 | 14 | — |
| `tests/test_steps.py` | 步骤层：segment / cut 步骤落盘位置与硬失败判据 | 6 | slow（部分） |
| `tests/test_trim15.py` | 15s 精剪：两级命中判据、去重叠、句边界吸附、窗口合并 | 20 | — |
| `tests/test_upload.py` | 上传账本幂等：写操作零自动重试、已上传强提醒 + 用户选择（不硬拒） | 13 | — |
| `tests/e2e/test_smoke_prescreen.py` | 预筛端到端接线：ps4 软标记 / ps5 硬淘汰 + 软删除 / 零 LLM 验证 | 3 | e2e |
| `tests/e2e/test_smoke_recut.py` | recut 线接线：产物真流转、resume 真跳过、GATE_PUBLISH 条件关口、skip-existing、零开拍 / 零网络 | 6 | e2e |

## 7. 新增测试 checklist

1. 放对目录：unit 单测 → `tests/test_<模块>.py`；e2e → `tests/e2e/test_<场景>.py`
2. 依赖网络 / 模型 → 标 `@pytest.mark.network`
3. 完整链路 / 子进程 → 标 `pytestmark = pytest.mark.e2e`（不叠加 `slow`）
4. 用 conftest fixture 造素材，不要写死真实文件路径
5. 断言用常量（`RejectReason` / 枚举），不靠字符串
6. 跑 `uv run pytest -m "not network"` 确认全绿再提交
