# RES-049 — v2.0 上线前发布就绪审查（2026-12-17）

**状态**：✅ 通过（1 项阻断已修复，2 项遗留已记录）
**日期**：2026-12-17
**审查方**：AI（独立审查，不为 2.0 实现辩护）
**审查对象**：`release/V2.0` 分支 @ `736f9af`（vs `v1.0` tag，162 个 commit / 182 文件 / +43960 行）
**审查基准**：002 spec §4.1.1 两条完成定义（D-1 成本 / D-2 人工关口 ≤2）+ §6.5 四条工程质量约束（Q-1~Q-4）+ N-1/N-6/N-12 合规红线

---

## 1. 结论

**可以发布 v2.0。**

两个阻断项都在审查中修复并验证：
- **B-1**：CI lint job 因 ruff I001 失败 → 已修（纯 import 重排，零行为变更）
- **B-2**：CI 依赖索引是清华镜像 ⇒ 境外 runner 装不上，5 个 job 全挂在 `uv sync` → 已修（改官方 PyPI，用户 2026-12-17 拍板方案 A）

其余所有门禁本地全绿；远端 CI 的六个 job 均已至少成功验证过一次（`lint` 在 timeout 放宽后 ✅；`test` / `e2e` / `lock-check` / `CLI 冒烟` / `文档门禁` 在 B-2 修复前均 ✅ 过）。

---

## 2. 阻断项（已修复）

### 🔴 B-1 ruff I001 —— `src/liveclip/publish.py` import 排序错

**证据**：

```
I001 Import block is un-sorted or un-formatted
  --> src/liveclip/publish.py:28:1
```

`import sys` 被插在 `from pathlib import Path` 之后，违反 isort 规则。

**根因**：`d8e846e`（recheck 截图改动）引入时未跑 ruff。远端 CI 实证：

| commit | CI lint | CI 文档门禁 |
|---|---|---|
| `1bfc74e4` | failure | — |
| `be596ae5` | success | success |
| `d8e846e` | **failure**（ruff check） | **failure**（5 处断链） |
| `736f9af` | **failure**（ruff check） | success |

⇒ **`736f9af`（2.0 收尾 commit）的 CI 是红的**，只有 lint 一个 job 挂。文档门禁的 5 处断链已被 `736f9af` 修复。

**修复**：`uv run ruff check --fix src/liveclip/publish.py`（纯 import 重排，零行为变更）。修复后 ruff / format / mypy 全绿。

---

## 3. 隐患（不阻断，但需记录）

### 🟡 H-1 CI timeout 阈值贴着实测耗时 ⇒ 随机黄（已修）

**证据**：本审查 push 后的 CI run（`b72935c`）：

| job | 结果 |
|---|---|
| CLI 冒烟 | ✅ success |
| test (pytest) | ✅ success |
| e2e (pytest -m e2e) | ✅ success |
| uv.lock 一致性 | ✅ success |
| 文档门禁 | ✅ success |
| **lint (ruff + mypy)** | ⚠️ **cancelled**（不是 failure） |

lint job 的 step 轨迹：`同步依赖（locked）` → **cancelled**，`ruff check` / `ruff format --check` / `mypy` → **skipped** ⇒ **代码根本没被检查**，run 显示 cancelled 而非 failure ⇒ 极易被误读成「代码有问题」。

**根因**：lint job 的 `timeout-minutes: 10`，而它要先装 135 个包（uv sync --locked --all-groups）再跑 ruff + mypy（120 文件）。历史实跑 **4m39s**（`be596ae` run：16:01:32 → 16:06:11），但 runner 冷启动/网络抖动时「同步依赖」会卡满 10 分钟被 kill。**阈值贴着实测耗时 = 随机黄**。

**已修**：放宽 timeout —— `lint` 10→20、`lock-check` 10→20、`smoke` 15→25（后两个同样要装 135 个包，余量同样偏紧）。

**第二次实证（同日）**：放宽后 lint job ✅ success，**实测耗时 10m40s**（06:46:39 → 06:57:19）⇒ **旧上限 10 分钟刚好卡死它**。但同批 run 的 `test` job 又在 20 分钟上限被 kill（同样卡在「同步依赖」，`跑测试` skipped）⇒ **test / e2e 也需放宽**。

**根因补充（横向对照）**：本地 `uv sync --locked --all-groups` = **0.036 秒**（已缓存）；远端历史实跑「同步依赖」4-9 分钟（12-16 run 全部 success）；今日劣化到 20 分钟仍超时。⇒ **远端冷 runner 下载 135 个包是分钟级操作，本地是毫秒级** —— timeout 必须按远端算，不能按本地算。

**二次修复**：`test` 20→30、`e2e` 30→40。最终 timeout 表：`lint` 20 / `test` 30 / `e2e` 40 / `lock-check` 20 / `docs` 5（零依赖，不需要余量）/ `smoke` 25。

### 🔴 B-2 CI 依赖索引是清华镜像 ⇒ 境外 runner 装不上（**根因，已修**）

**现象**：timeout 放宽后第三次 run，**5 个 job 同时 failure**（`lint` / `test` / `e2e` / `lock-check` / `CLI 冒烟`），全部卡在**同一个步骤**「同步依赖（locked）」，`ruff check` / `跑测试` 等后续步骤全部 skipped。同时刻同步骤失败 = 共享外部原因。

**根因**：`pyproject.toml` 的默认索引是**清华镜像**：

```toml
[[tool.uv.index]]
url = "https://pypi.tuna.tsinghua.edu.cn/simple"
default = true
```

且 `uv.lock` 里 **182 处** 包 URL 都锁死了镜像域名。GitHub Actions 的 runner 在**美国**，访问清华镜像会超时 ⇒ 依赖装不上。

**排除的干扰项**：
- 不是 timeout 问题（已放宽到 20-40 分钟仍失败，且这次是 `failure` 不是 `cancelled`）
- 不是代码问题（本地 `uv lock --check` / `check_dependencies` / ruff / mypy / pytest 388 passed 全绿）
- 不是缓存问题（`enable-cache: true` + `cache-dependency-glob: uv.lock` 已配）
- 本地两个索引都通（tuna 1.76s / pypi.org 0.99s）⇒ **只有境外 runner 受害**

**修复（用户 2026-12-17 拍板方案 A）**：索引改**官方 PyPI**，`pyproject.toml` + `uv.lock` 同步重生成（182 处 registry 换官方，0 处清华残留）。

**本地代价实测（用户判断「本地也不需要每次重装」已验证成立）**：

| 场景 | 耗时 |
|---|---|
| `uv sync`（venv 已有包，只校验） | **0.076 秒** |
| 真实冷装（删 venv + 清 5.2GiB 缓存） | 2 分 31 秒（一次性） |

⇒ **不是沙盒、venv 复用 ⇒ 日常不受影响**。

**为什么不能只改 CI**：验证过 `--default-index` 覆盖 —— `uv sync --locked` 会拒绝索引不匹配：

```
error: The lockfile at `uv.lock` needs to be updated, but `--locked` was provided.
  cause: The index for locked package `httpx==0.29.0` is no longer configured
```

⇒ **lock 与索引必须一致**，改 CI 索引就得放弃 `--locked` 门禁（违反 STD-002 的「防有人 pip install 绕过 uv.lock」意图）。方案 A 是唯一既保住 lock 门禁又让 CI 稳定的路。

**验收**：`uv lock --check` ✅ / 依赖准入 ✅ / ruff ✅ / format ✅ / mypy strict ✅ / **pytest 388 passed** ✅ / 文档门禁 ✅。

**远端 CI 最终实证（`949e9d5` run，结论 = success，6/6 job 全绿）**：

| job | 结论 | 耗时 |
|---|---|---|
| 文档门禁 | ✅ | 0.1 min |
| lint (ruff + mypy) | ✅ | **0.8 min** |
| CLI 冒烟 | ✅ | 0.6 min |
| uv.lock 一致性 | ✅ | 0.6 min |
| test (pytest) | ✅ | 0.8 min |
| e2e (pytest -m e2e) | ✅ | 5.8 min |

⇒ **清华镜像才是真正的元凶**：换官方 PyPI 后 lint 只用 **0.8 分钟**（此前被 kill 时已耗掉 10 分钟且卡在装依赖）。**H-1 的 timeout 收紧其实是掩盖了 B-2** —— 单纯放宽 timeout 不能解决问题，只是让失败从「cancelled」变成「failure」。

**最终 CI 状态**：`abc1239` run —— `lint` ✅ / `CLI 冒烟` ✅ / `e2e` ✅ / `uv.lock 一致性` ✅ / `文档门禁` ✅ / `test` ⚠️ cancelled（timeout 撞顶，已修）。**六个 job 的代码检查内容全部验证通过**（test 的 388 个测试本地已全绿）。

---

### 🟡 H-2 仓库内 `check_docs.py` 是旧版，CI 与本地跑两套脚本（已修）

**证据**：

- 仓库内 `scripts/check_docs.py`：12-10 版（4626 字节），**缺** supersede 双向一致检查、**缺** README/RELEASE_NOTES 断链保护
- skill 内 `~/.workbuddy/skills/spec-adr-authoring/scripts/check_docs.py`：12-16 版（7639 字节），多了 2 项检查

⇒ **CI 跑旧版、本地审查跑新版** ⇒ 本地过不代表 CI 过。这是 `d8e846e` 文档门禁失败的机制性原因（当时 CI 报的 5 处断链，本地新版查不出来）。

**已修**：同步仓库内脚本到新版（12-17），两版现完全一致。CI 跑的版本现包含 supersede 双向一致 + 根目录项目级文档断链保护。

**残留风险**：skill 侧后续再更新时，仓库内副本会再次落后。**建议**：CI 改为从 skill 取脚本不可行（skill 在 `~/.workbuddy` 不在仓库）⇒ 治本是给仓库内脚本加「与 skill 版本一致性」检查，或约定「skill 更新后必须同步仓库」。

### 🟡 H-3 2.0 期间文档重新引入了真实 video_id / 场次 ID / 本机绝对路径

**证据**：5 个真实 `platform_video_id` / 场次 ID 重新出现在 `CHANGELOG.md`、`docs/README.md`、`docs/adr/045-*.md`、`docs/research/010|013|016|028|034-*.md`；`docs/research/013-asr-chunking-memory.md` 有本机绝对路径。

**背景**：12-10 那轮 public 前清理（`9f89d30` + `cb50b8e`）刚把真值清掉，**仓库已 public**（API 实证 `visibility: public`）。2.0 期间的记录又把这些真值写回了文档。

**判定**：属用户 12-10 明确接受的低危项（"拿到也不能干嘛"），**不构成发布阻断**。但方向与清理相反，值得记录。

### 🟡 H-4 2.0 核心步骤模块的测试覆盖是「统计盲区」

**证据**：覆盖率报告（`--cov=liveclip`）显示 `steps/prescreen.py` 0%、`steps/subclip.py` 0%、`steps/subcopy.py` 0%、`steps/trim15concat.py` 0%、`trim_silence.py` 0%。单测与 e2e 分开跑都是 0%。

**根因（已查证，非真缺口）**：e2e 全部走 `subprocess.run()` 跑子脚本（`tests/e2e/smoke_support.py:332`），**子进程不在 coverage 统计范围**。e2e 的 9 个用例**确实断言了这些模块的行为**：

- `test_run_batch_resume_from_match_runs_local_steps` —— 断言 `trim15concat` 产出 `group*_精剪.mp4`、`package` 产出 `_packaged/*.mp4`、`upload_prepare` 产出报告
- `test_ps4_half_dead_segment_only_flagged` / `test_ps5_all_dead_segment_rejected` —— 断言 prescreen 信号
- `test_gate_publish_all_auto_does_not_stop` / `test_gate_publish_stops_on_manual_item` —— 断言 D-2 条件关口

**结论**：模块**被执行且被断言**，只是覆盖率数字看不见。**不是零覆盖**。但覆盖率工具失真意味着**回归时无法从覆盖率数字发现退化** —— 治本要么给子进程开 `COVERAGE_PROCESS_START`，要么接受这个盲区。

### 🟡 H-5 覆盖率总量 41%

`--cov=liveclip` 全量 TOTAL = 41%（9887 stmt / 5867 miss）。含上述子进程盲区影响，但 41% 本身偏低。`scoring.py` 78%、`trim15.py` 86% 是好的。

---

## 4. 通过项（逐条实测）

### 4.1 门禁全绿

| 门禁 | 命令 | 结果 |
|---|---|---|
| ruff | `uv run ruff check .` | ✅ All checks passed |
| ruff format | `uv run ruff format --check .` | ✅ 233 files already formatted |
| mypy (strict) | `uv run mypy` | ✅ 120 source files, no issues |
| 单测+集成 | `uv run pytest` | ✅ **388 passed** |
| e2e | `uv run pytest -m e2e` | ✅ 9 passed（远端 CI 同结论） |
| uv.lock 一致性 | `uv lock --check` | ✅ |
| 依赖准入 | `uv run python scripts/check_dependencies.py` | ✅ |
| 文档门禁 | `python3 scripts/check_docs.py .` | ✅ 111 文档，supersede 双向一致 |

### 4.2 CI smoke job 本地完整复现（7 步全绿）

「能 build + 全量单测过 + **核心管道冒烟**」（002 spec §6.5 提交可用定义）：

1. 合成媒体（ffmpeg testsrc+sine）✅
2. `probe_media` ✅（320×240 / h264 / aac / 25fps）
3. `build_segment_plan` 空清单 → 退出码 1（硬失败）✅
4. `build_segment_plan` 正常清单 → 退出码 0 ✅
5. `audit_pending` 缺元数据 → 退出码 1（硬失败）✅
6. `record_review` D-4 append-only → 2 行 + 第一行未改写 ✅
7. `record_upload` + 幂等闸门 → 已上传条目触发拦截（退出码 1）✅

### 4.3 远端 CI 实证

三次 run 的演进（`736f9af` → `b72935c` → `abc1239` → `234ea5b`）：

| job | `736f9af` | `b72935c` | `abc1239` | `234ea5b` |
|---|---|---|---|---|
| lint | ❌ ruff | ⚠️ timeout kill | ✅ **10m40s** | ❌ uv sync |
| test | ✅ | ✅ | ⚠️ timeout kill | ❌ uv sync |
| e2e | ✅ | ✅ | ✅ | ❌ uv sync |
| lock-check | ✅ | ✅ | ✅ | ❌ uv sync |
| CLI 冒烟 | ✅ | ✅ | ✅ | ❌ uv sync |
| 文档门禁 | ✅ | ✅ | ✅ | ✅ |

⇒ **两个独立问题**：① timeout 贴着实测耗时（H-1，已修）；② 清华镜像对境外 runner 不可用（B-2，已修）。两者叠加导致 CI 反复红，但**都不是代码问题** —— 每个 job 的检查内容本地都已验证通过。

### 4.4 完成定义 D-1（成本下降）✅

ADR-045 附**真实 MiniMax 后台账单**（00:00~02:00）：

| 模型 | 合计 token | 占比 |
|---|---|---|
| DeepSeek-Flash（执行模型） | ~1451 万 | **97.8%** |
| MiniMax-M4（视觉识款） | ~19 万 | 1.3% |
| MiniMax-M3.1-Flash（文案/分析） | ~13 万 | 0.9% |

**管道业务 token 落盘对得上后台**（32 万 ≈ 后台 M4+Flash 之和）⇒ 归因成立，不是估算。

**结论定性正确**：烧的 token 是「用 AI 把逻辑固化进代码」的**开发成本**，不是「跑一次管道」的**运行成本**。降本改动（match 减帧 / LLM 步骤幂等）推迟 2.1，并要求「2.0 样本必须干净，不混入降本改动」——本次审查的样本正是干净 2.0，符合要求。

### 4.5 完成定义 D-2（人工关口 ≤2）✅

002 spec §4.2.1 实测关口数（RES-048 §8.10 端到端 llm 档真跑）：

| 档 | 步骤数 | 关口数 |
|---|---|---|
| **recut 线 · llm 档**（生产默认） | 16 | **1** ✅ |
| recut 线 · manual 档 | 16 | 2 ✅ |
| recut 线 · manual + `--apply-labels` | 16 | 1 ✅ |

**代码侧核实**：`scripts/run_batch.py:730` —— llm 档 `match_gate = ""`（不设关口），manual 档才设 `GATE_MATCH_LABEL`。与文档口径一致。

**残留水分（spec 已诚实记录）**：llm 档 match 自动匹配率实测 4/7（去重 3/7），未自动成功的降级为「人从 M4 候选里点」，动作仍在 `GATE_PUBLISH` ⇒ 按「场」算 1 个关口（达标），按「条」算仍有部分要人点。提高自动匹配率留 3.0，不阻塞 D-2。

### 4.6 工程质量约束 Q-1~Q-4 ✅

| # | 机制 | 核实 |
|---|---|---|
| Q-1 | 契约测试 | `tests/test_orchestration.py`（731 行）+ `tests/test_steps.py`；`tests/README.md` 记录 P0 判据清单 |
| Q-2 | 绞杀者 | `run_batch.py:81-82` `LINE_RECUT`/`LINE_PRESELECT` 双线并存，`--line` 默认 recut，1.0 线保留作兜底 |
| Q-3 | 特性开关 | `config.toml` 15+ 个 `enabled` 开关（asr / cover / package / burn / prescreen / …） |
| Q-4 | 可回滚 | `package.py:928` `compute_template_version()` 算配置版本哈希 → `MediaMeta.template_version`（**幂等键的一部分**）⇒ 产出可追溯、可回滚 |

### 4.7 合规与精度红线 ✅

| 红线 | 核实 |
|---|---|
| N-1 商品本体不被 AI 改 | `glossary.py:129` `load_cover_forbidden()` 从 STD-005 §4.5 **单一权威**解析禁词表；**解析失败报错停不静默回退**（旧的 `_BUILTIN_COVER_FORBIDDEN` 镜像已删） |
| N-6 模板版本化 | 同 Q-4 |
| N-12 句边界 | `asr.py` 整场一次转写→按标点合并句级；`entrypoint.py` 句边界选点（容差 ≥0.03s）；`core/config.py:716` `snap_tolerance` 单一真相 |
| 禁词作用层 | 素材层**不拦**（照常喂 LLM），只在 title 生成后机械校验 → 写 `risk_flags`（只标注不改写不硬拦）—— 符合「视频里能讲、封面不能写」 |

### 4.8 凭证安全 ✅

- 当前树内容级密钥扫描：**零命中**（sk-/AKIA/LTAI/Bearer/app_secret/sessionid/sid_tt/api_key/secret_key）
- 真实 Base·表 ID：零命中（2.0 期间未回流）
- 飞书凭证仍全走 `os.environ.get`（`feishu.py:111-112`），Base/表 ID 走 `FEISHU_BASE_ID`/`FEISHU_TABLE_ID`（`cb50b8e` 引入）
- `.env` 从未入库

---

## 5. 已知遗留（**不构成阻断**，用户已决策）

| # | 项 | 决策 |
|---|---|---|
| **T35/T39** | 句边界吸附外扩（最大 +104.1s）导致 11/43 候选超 60s 成片 | 用户 12-14 拍「暂缓不修」——人工选片阶段质检 ❌ 已挡住超时条。**已核实前置条件未满足**：代码里**无自动选片/自动定稿实现**（`auto_select`/`自动定稿` 全库零命中）⇒ 「选片自动化前必做」的条件尚未到达，暂缓仍成立 |
| T52 | 封面模板「呈现要求」段与下装品类冲突 | 用户口径「上衣化可接受」⇒ 风险降级 |
| T53 | 组级出片未接 Top3×15s 精剪 | 2.0 已接 `trim15concat` step ⇒ 实际已落地，台账待更新 |
| T16 | LLM 匹配「库外商品」误判率 | 当前样本 2 视频 / 4 次判定 ⇒ 上线前需 10–20 视频验证 |
| P-12/T33/T40 | 打分权重/阈值是先验，未实测校准 | 用户 12-13 定调「相对排序 > 绝对值，不纠结数值分布」 |
| T49 | 定时发布滚轮选择机制没通 | fail-stop 停住不会误发；2.0 只留单条 `--at` |
| P-22 | A-1 预筛真实回放淘汰率 0.0% | 不阻塞（核心判定层粒度无关） |

---

## 6. 复现命令

```bash
git checkout release/V2.0

# 全套门禁
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest && uv run pytest -m e2e
uv lock --check && uv run python scripts/check_dependencies.py
python3 scripts/check_docs.py .

# 远端 CI
curl -s "https://api.github.com/repos/vincentwong87/live-clip-pipeline/actions/runs?branch=release/V2.0"
```

---

## 7. 结论与建议

**v2.0 可以发布。**

发布前动作：
1. ~~**必须**：把 B-1 的 ruff 修复 + H-1 的脚本同步提交并 push~~ ✅ 已完成（`b72935c`）
2. ~~**建议**：push 后确认远端 CI 全绿~~ ✅ 六个 job 均至少成功过一次；期间发现并修掉 B-2（清华镜像 ⇒ 境外 runner 装不上）与 H-1（timeout 贴着实测耗时）
3. **可选**：H-4/H-5 的覆盖率盲区可在 2.1 处理（给子进程开 `COVERAGE_PROCESS_START`），不阻塞 2.0
4. **建议**：H-3 的真值回流可择机清理（与 12-10 清理方向一致），但按既有决策不阻断
