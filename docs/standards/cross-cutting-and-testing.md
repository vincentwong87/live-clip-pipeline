# STD-002 — 横切约定与测试分层

**性质**：常驻规范（长期有效，不会被 supersede）
**生效**：2026-12-06
**适用范围**：全部模块
**来源**：原 ADR-006 的决策 4（横切四文件）与决策 5（测试分层）。这两条是长期工程约定，不是"当时面临选择"，故从 ADR 层迁至 standards 层。

---

## 1. 横切四文件（不做框架）

| 文件 | 职责 | 判据 |
|---|---|---|
| `config.py` | `tomllib`（标准库）→ frozen dataclass | **默认值只允许出现在 dataclass 定义处**。判据："改这个值等于改产品定义吗？"是 → config |
| `workspace.py` | 路径派生，无行为无校验 | 租户语义见 ADR-003 |
| `errors.py` | `HardFailure` / `LocalFailure` 基类 + 退出码映射（0/1/2） | 各模块自有异常归位到这两个基类 |
| 报告 | 每个 step 拿一个 `ReportWriter`，`main()` 负责 `write()` + 退出码 | **step 内禁止 `print`** |

**为什么只有四个**：这四件是"晚加要全量改签名"的（一旦每个模块签名都带路径参数）。其余横切需求（中间件链、事件总线）明确不做。

**不引 pydantic**：产物只有 5 个，新依赖 + mypy strict 额外配置不划算。

## 1.1 配置解析优先级（CLI 覆盖 config）

三级覆盖顺序，**前者覆盖后者**：

| 优先级 | 来源 | 说明 |
|---|---|---|
| 高 | CLI 显式参数 | `--location` / `--mode` / `--allow-reupload` 等运行态参数。**带参即覆盖，不带参读 config** |
| 中 | config.toml 显式值 | 本文件省略即用默认值 |
| 低 | dataclass 默认值 | **默认值只有一处真相**（见上表 config.py 行） |

两条口径：

1. **「带参覆盖」≠「每个字段都要 CLI 参数」**。覆盖粒度分两类：
   - **运行态参数**（一次一变）：逐字段 CLI 覆盖——换发布地点、切 mode、改是否允许重传。
   - **账号级策略**（`schedule_slots` / `max_per_day` / `glossary` / `hashtag_base`，换账号才变）：**不做逐字段 CLI 覆盖**，用 `--account <name>` 切段整体覆盖（ADR-048）。换账号 = 整体换，不是逐字段传参。
   - **本次需求级**（`style`，original/dense 剪辑风格，每次跑都可能变）：是「这一次怎么剪」的需求选择，不是账号策略——加 `--style` CLI 覆盖、默认值落步骤段（ADR-048 修订，2026-12-18）。
2. **就近注释只做指针**：`config.toml` 顶部注释可写「CLI 覆盖 config，详见 STD-002 §1.1」，但**不全文复述**——权威位置在这里，复述即制造第二真相。

**判据**：给一个新参数，先问「它是运行态（一次一变）还是账号策略（换账号才变）？」前者加 CLI 参数，后者进 `[accounts.*]` 段。

## 2. 退出码语义（全局统一）

| 码 | 含义 |
|---|---|
| 0 | 成功（含"幂等命中已跳过"） |
| 1 | 有硬失败 / 业务失败 |
| 2 | 参数错误 |

**禁止**：不同 CLI 对同一个码给不同含义。幂等命中**不是**失败。

## 3. 测试分层

| 层 | 内容 | CI |
|---|---|---|
| 纯函数 | `segment` / `report` / `audit_directory`（假 mp4 字节）/ `upload` 全部 / 相似度聚合（喂数组）/ `config` 解析 | ✅ |
| ffmpeg 编码类 | `scan` / `cut` / `compose`，lavfi 现场合成素材 | ✅ 标 `slow` |
| 外部依赖 | 浏览器下载/上传（cookie + 住宅 IP）、飞书 API、Whisper / LLM | ❌ |

**做法是接口隔离，不是 mock 浏览器**：`download.py` 只暴露 `fetch_replay(url, dest) -> Path`，测试用写假 mp4 的 `FakeDownloader`。

**CI 不下载任何东西**：测试素材由 lavfi 现场合成。

### 3.1 marker 约定

| marker | 含义 | CI |
|---|---|---|
| `slow` | 需要真实媒体解码（`scan` / `cut` / `compose`）。合成素材由 conftest 用 lavfi 现场生成，**CI 也能跑** | ✅ 跑 |
| `network` | 需要外部服务/网络/模型（飞书 API / LLM / 下载 / 本地 ASR 模型） | ❌ **CI 排除**，只在本地跑 |
| `e2e` | 完整链路端到端（`run_batch` 真跑、子进程 + sitecustomize 打桩，慢；位于 `tests/e2e/`） | ✅ **单独 e2e job** 跑（timeout 30min，不带 coverage） |

**规则**：

1. **新增任何依赖网络/模型的测试必须标 `network`**，否则 CI 会去下载/调网，直接违背「CI 不下载任何东西」。
2. marker 必须在 `pyproject.toml` 的 `[tool.pytest.ini_options].markers` 里**注册**——项目开了 `--strict-markers`，未注册的 marker 会直接报错。
3. CI 分层跑：`test` job 带 `-m "not network and not e2e"`（单测层，带 coverage），`e2e` job 带 `-m e2e`。新增 marker 时，CI 命令与注册表要同步改。
4. **按方案 B 分两层**（用户 2026-12-16 定）：unit 单测在 `tests/` 根，e2e 在 `tests/e2e/` 并标 `e2e` marker；e2e 不叠加 `slow`。`e2e` 已隐含「重/慢」语义，双 marker 冗余。

## 4. 合成失败不许 skip

`conftest.py` 里素材合成失败若走 `pytest.skip`，CI 可能"全绿但一个媒体用例都没跑"。**必须 fail**。

## 5. 测试断言的红线

**测试断言不许 AI 改。** AI 发现断言把错误行为固化了，只能报告，不能自行修改——须由人决定。
