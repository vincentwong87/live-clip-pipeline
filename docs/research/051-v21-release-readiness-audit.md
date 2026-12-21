# RES-050 — v2.1 上线前发布就绪审查

**审查对象**：`release/v2.1` @ `815503d`（vs `origin/main` = `67aaf775`，64 commit / 96 文件 / +14818 −1060）
**审查基准**：003 spec §6 成功线 **S-1~S-7**（2.1 自己定的判据）+ §7 约束 + 继承 2.0 的 §6.5 提交可用定义 + STD-011~012
**审查方式**：AI 独立审查，全部结论本地实跑或远端 API 实证，不给橡皮章
**日期**：2026-12-21

---

## 0. 结论

**可以发布 v2.1。** 无阻断项。

- 全套门禁本地全绿 + 远端 CI 6/6 job 全绿（`815503d` run，结论 = success）
- **CI smoke job 7 步本地完整复现全绿**（2.0 定的「提交可用定义」三要件之一）
- S-1~S-7 逐条核实，**2 项 ✅ 达成、3 项 ◐ 部分（spec 自己已如实标注）、1 项 ⏸ 降级（2.2 补验）**
- 凭证零命中；**STD-012 凭证链实测可跑**（`~/.workbuddy/secrets.env` 权限 600 / 四变量齐全 / env > 文件 > 报错）
- 2.1 改动**无任何文件删除** ⇒ 2.0 既有功能不退化（S-7 末项）

⚠️ 5 项遗留不阻断（§5），其中 H-1 是**仓库早已 public 的既有问题**，2.1 期间未新增。

---

## 1. 门禁（全部本地实跑）

| 项 | 结果 |
|---|---|
| `ruff check` | ✅ All checks passed |
| `ruff format --check` | ✅ 267 files already formatted |
| `mypy`（strict） | ✅ no issues found in **143 source files** |
| `pytest`（全量） | ✅ **747 passed** in 186.51s |
| `pytest -m e2e` | ✅ **11 passed**（prescreen 3 + recut 8）in 163.71s |
| `uv lock --check` | ✅ Resolved 135 packages |
| 依赖准入 | ✅ 通过 |
| 文档门禁 | ✅ 122 文档（断链 / 空文件 / 孤儿 / ADR 状态 / supersede 双向一致） |

## 2. 远端 CI 实证

`815503d` run（`50803099541`）结论 = **success**，6/6 job：

| job | 结论 | 耗时 |
|---|---|---|
| 文档门禁 | ✅ | 0.1 min |
| lint (ruff + mypy) | ✅ | 0.7 min |
| test (pytest) | ✅ | 0.7 min |
| uv.lock 一致性 | ✅ | 0.5 min |
| CLI 冒烟 | ✅ | 0.8 min |
| e2e | ✅ | 5.0 min |

**前序 run 的失败已闭环**：`8a7452b` 的 e2e failure（04 的单测 commit）由紧邻的 `815503d`（05 修 e2e 红）修复；再往前三个 run 的 `cancelled` 是并发 push 触发的取消，非代码问题。**修复链连续、无遗漏**。

## 3. CI smoke job 本地完整复现（7 步）

| 步骤 | 判据 | 实测 |
|---|---|---|
| 1 合成媒体 | ffmpeg 生成 3s 样本 | ✅ 合成完成 |
| 2 probe_media | 探到音轨/帧率 | ✅ 音频轨 True / 帧率 25.000 |
| 3 空清单硬失败 | 退出码 ≠ 0 | ✅ EXIT=1 |
| 4 正常清单 | 生成 plan | ✅ EXIT=0 |
| 5 audit_pending 缺元数据 | 退出码 ≠ 0 | ✅ EXIT=1（「缺少同名元数据文件」） |
| 6 record_review append-only | 2 行且首行未改写 | ✅ 行数=2 / 首行「冒烟通过」未改写 |
| 7 上传幂等闸门 | 已上传条目应拦截 | ✅ EXIT=1（「强提醒 —— 已上传过，等你选」） |

## 4. S-1~S-7 逐条核实

| 成功线 | spec 自标 | 本次核实 | 依据 |
|---|---|---|---|
| **S-1** 词库不退化 | ⏸ 降级 | ✅ 降级诚实 | 基线已落盘 `data/spike/dense/full-e2e/s1_baseline.json`（122 未命中词 / 128 次 / max 2 次 / 候选 120）；「人审候选 + 对比基线」待 2.2 benchmark |
| **S-2** 候选可验 | ✅ | ✅ | apply CLI 唯一写入口；首跑收词 23 / 拒 97 全部留痕（`data/assets/ledger.jsonl`，confirm 1 / reject 1） |
| **S-3** 换账号不换代码 | ◐ | ◐ 属实 | `[accounts.tiktok_xys]` 配置段 + `load_account_config()` + **缺账号硬报错实测**（`ConfigError: 未配置账号 nonexistent_account`）+ 平台白名单（仅 tiktok）；**真实第二账号真跑未做**（spec 已标注） |
| **S-4** 可回退可审计 | ◐ | ◐ 属实 | 台账 `data/assets/ledger.jsonl` + git 回退机制就绪；**完整回退演练未做**（spec 已标注） |
| **S-5** 盘点闭环 | ✅ | ✅ | `docs/assets-inventory.md` 12 项四档归位（自动迭代 7 / 仅收集 1 / 保持人工 3 / — 1），有 ADR-049 判据支撑 |
| **S-6** 风格可切换 | ◐ | ◐ 属实 | dense 真跑端到端出片实证充分（`data/spike/dense/full-e2e/` 精剪成片 20+ 个 + FINDINGS）；**同场 original 对照抽检未单独做**（spec 已标注） |
| **S-7** 三个缺陷修复 | ✅ | ✅ | B-1（`86506c4` 预筛分辨率硬淘汰 P4）/ B-2（`86506c4` 成片 <15s 判 dropped + `5219426` 下限改 3s）/ B-3（`367ed05` 逐片 offset 映射 + 封面 `-loop 1`）—— **B-3 有定量实证**：NCC 互相关 0.998/0.9998，新切法偏差 **−5.8ms**（判据 ±0.1s），旧切法 −9.41s 复现原 bug（`data/spike/b3-verify/FINDINGS.md`） |

**2.1 两个核心新能力已落到 CLI**：`--account`（换账号）、`--style {original,dense}`（风格切换）—— `run_step.py` / `run_batch.py` 均已暴露。

## 5. 遗留（不阻断）

| # | 问题 | 判断 |
|---|---|---|
| **H-1** | 真实场次 ID（5 个 / 85 处）在 `archive/spikes/` + `docs/research/` | ⚠️ **既有问题，非 2.1 新增** —— 2.0 时点已有同样 5 个 ID，2.1 期间**未引入新 ID**。仓库 12-10 后已 public。按既有决策（不重写历史）暂不处理 |
| **H-2** | 本机绝对路径 2 处（`docs/research/013` 的复现命令、`tests/e2e/smoke_support.py` 注释） | 属"提及"非真值；仓库已 public，风险低于 H-1 |
| **H-3** | S-3 / S-4 / S-6 三个 ◐ | spec **自己如实标注**（非隐瞒），且都写明缺什么、为什么。可接受；S-1 明确交 2.2 benchmark |
| **H-4** | 本地 `main` 落后 173+ commit（`1869139` vs 远端 `67aaf775`） | 远端 main 已是最新，本地不同步不影响合并；快进本质是 merge，按用户级红线 AI 未代做 |
| **H-5** | STD-012 §3 第③层「提交前 pre-commit 扫密钥特征值」标「待做（可选，低优先）」 | 当前靠人工审查 + CI；已知且明写为可选，不阻断 |

## 6. 合规与安全

| 项 | 结果 |
|---|---|
| 当前树密钥扫描（`sk-` / `AKIA` / `LTAI` / `Bearer` / `app_secret` / `sid_tt` / `sessionid` 等） | ✅ 零命中 |
| 2.1 期间**全历史 blob** 扫描（`git grep` 带 commit 参数） | ✅ 零命中 |
| 手机号 / 邮箱（严格边界正则） | ✅ 零命中 |
| STD-012 凭证落地实证 | ✅ `~/.workbuddy/secrets.env` 存在、权限 `600`、四变量齐全；`_credentials()` 读序 = env > 文件 > 报错，**清空环境变量后仍能从文件读到**（实测 app_id `cli_a5...` / secret 长度 32） |
| README「外部依赖」表含凭证权威路径 | ✅ 含 `~/.workbuddy/secrets.env`（STD-012 要求路径写死在 README） |
| 2.1 期间文件删除 | ✅ **零删除** ⇒ 2.0 既有功能不退化（S-7 末项） |
| ADR 状态一致性 | ✅ 门禁过；superseded（005）/ deprecated（010）标注齐全；新增 ADR-046~050 均为 accepted |

## 7. 复现命令

```bash
# 全套门禁
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest && uv run pytest -m e2e
uv lock --check && uv run python scripts/check_dependencies.py
python3 scripts/check_docs.py .

# CI smoke 7 步见 .github/workflows/ci.yml 的 smoke job（可逐条照跑）

# STD-012 凭证链
env -u FEISHU_APP_ID -u FEISHU_APP_SECRET uv run python -c \
  "from liveclip.feishu import _credentials; print(_credentials()[0][:6])"

# 账号配置缺配硬报错
uv run python -c "
from pathlib import Path
from liveclip.core.config import load_account_config
load_account_config(Path('config.toml'), 'nonexistent_account')"   # 期望 ConfigError
```
