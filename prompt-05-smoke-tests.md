# Prompt：2.0 集成/端到端冒烟测试（smoke）—— 主链路接线回归 + 预筛端到端（交 05，自动化测试类，用 Flash 模型）

## 背景（已拍板，不要再来问）

- 2.0 代码已闭环（任务一~十），单测已闭环（04，369 passed，commit `8e45fd2`）。
- 台账 P-4/P-5/P-9「自动化测试交付暂停」→ **用户 2026-12-16 拍板「现在补」**，恢复 05。
- **05 职责 = 集成/端到端冒烟测试**，与 04（函数级单测）互补，**边界必须分清**：

| 层 | 谁测 | 测什么 |
|---|---|---|
| 函数级 | 04（已做） | `_build_steps` 返回列表 / `_evaluate_release` / `_publish_gate_state` / `_check_resume_match_mode` **单独调对不对**（见 `tests/test_orchestration.py`） |
| **接线级** | **05（本轮）** | **`run_batch.main()` 真跑起来**，这些函数被真实编排循环按序调用、产物真在盘上流转、关口真触发、resume 真跳过 |

> ⚠️ **05 不要重测 04 已测的函数**（`test_orchestration.py` 已覆盖 `_build_steps`/`_evaluate_release` 13 例/`_publish_gate_state`/`_check_resume_match_mode`/dedup 消费）。05 测的是「真跑」这一层——把编排循环真的驱动起来，验证接线不断。

## 文件范围（白名单：只碰这些，清单外别找；按任务 grep 定位只读关键段）

| 文件 | 定位（grep 关键词 / 行号） | 读它干嘛 |
|---|---|---|
| `scripts/run_batch.py` | `def _build_steps`(356) / `GATE_`(71-73) / `STEP_`(101-107) / `def _check_resume_match_mode`(562) / `def _publish_gate_state`(625) / `def _stop_at_gate`(1023) / `_MATCH_CONSUMING_STEPS`(553) | 编排主循环 + 关口 + resume 的**真实执行路径**（05 要 mock 驱动它） |
| `scripts/run_upload_prepare.py` | `def _evaluate_release`(338) | D-2 条件关口判定（GATE_PUBLISH 处被调） |
| `src/liveclip/cover.py` | `def extract_visual_attrs`(895) / `kaipai chat`(1577) / `kaipai download`(1616) | cover 的外部依赖 mock 注入点（LLM 视觉 + 开拍出图） |
| `docs/research/011-prescreen-gold-data.md` | §二 端到端级 / §3.1 合成样片命令 / §3.2 跑样片链路 | 任务二（预筛端到端）的 ffmpeg 命令 + ps4/ps5 期望 |
| `docs/research/048-recut-line-orchestration.md` | §8.10 任务九验证 | 编排层步骤序 + D-2 关口的实测口径 |
| `config.toml` | `[steps.match]` / `[steps.grouping]` / `[gate]` | 匹配/切组/放行判据配置默认值 |
| `data/sessions/7716544547778398996/` | `segments/` `clips/_packaged/*.json` | **只读参照真实产物 schema**（subcopy.json / match_result.json / quality_score.json 结构），smoke 用 tmp_path 构造最小 fixture、**不依赖这个真实 session** |

> **读法纪律**：每个文件先 grep 定位函数名/行号，再 `Read` 带 `offset/limit` 只读那一段，**不要 `Read` 整个文件**（run_batch.py/cover.py 都是千行级大文件，全读烧上下文）。

## 任务一（P0 必做）：2.0 recut 线 smoke —— mock 掉 LLM/开拍，真跑编排层接线

**目标**：验证 `run_batch --line recut` 的「一键」真的能把后半段串起来——产物真流转、关口真触发、resume 真跳过。**不烧豆、不调网络。**

**编排链路（recut 线 llm 档，实测口径）**：
```
recut_candidates → subcopy → scoring → match → trim15concat → package --recut-session → cover → upload_prepare【GATE_PUBLISH 条件关口】
```

**mock 策略（05 自己设计具体实现，这里定方向）**：
1. **前半段 LLM step 用 `--resume-from` 跳过**：subcopy（MiniMax）/ match llm 档（M4）调 LLM，smoke 不真跑它们——在 tmp_path 构造 `scoring/quality_score.json` + `match/match_result.json` 最小 fixture（schema 参照真实 session），从 `match` 或 `scoring` 之后 resume。
2. **cover 的外部依赖 monkeypatch**：`extract_visual_attrs`（M4 视觉）→ 返回 fixture vision_attrs；`kaipai chat/download`（开拍出图）→ stub 成成功。cover 是后半段唯一调 LLM/开拍的 step，mock 掉它后后半段全程本地。
3. **真跑纯本地 step**：trim15concat（ffmpeg 切+拼）、package（ffmpeg 封装）、upload_prepare（纯检查 + 读质检清单）——这些不调 LLM，真跑验证产物流转。

**验收点**：
1. 从 fixture 起跑，**产物真的流转**：match 产物 → trim15concat 精剪 → package `_packaged/*.mp4` → cover 封面 → upload_prepare 报告；
2. **resume 真跳过**：`--resume-from match` 时，recut_candidates/subcopy/scoring **不执行**（断言它们没被调/没重写产物）；
3. **GATE_PUBLISH 条件关口真触发**：全 auto 组 → 不停、跑完退出码 0；构造 1 条 `needs_confirm` 款号 → 停（`_stop_at_gate` 命中 GATE_PUBLISH）；
4. `--skip-existing` 不重跑已落盘产物。

## 任务二（P1 可选，有余力做）：预筛端到端（RES-011，纯 ffmpeg 0 LLM）

**目标**：验证 preselect 线（1.0 兜底，ADR-044 决策 6 保留）的 A-1 预筛在真实视频输入下按期望判定。**纯本地 ffmpeg，0 豆，命令已固化在 RES-011 §3.1/§3.2。**

- 用 RES-011 §3.1 的命令合成 `ps4`（半废段）/ `ps5`（全废段）样片（`imageio_ffmpeg` 的 ffmpeg，不依赖系统 PATH）；
- 按 §3.2 跑 `ingest_local → segment → cut → prescreen`；
- 断言：ps4 = 保留 1 + 软标记 1（F2）+ 硬淘汰 0；ps5 = 硬淘汰 1（P1）+ 软删除到 `clips/_rejected/`。

> 若本轮赶收尾，任务二可延后——它不是 2.0 recut 主链路，是 preselect 兜底线的回归。

## 红线

1. **不真调 LLM / 开拍 / 网络**（烧豆 = 越界）——所有外部依赖 mock/stub 掉；
2. **不碰 `src/` `scripts/` 实现**，只写 `tests/`；
3. **不改 ADR / spec / 文档**（那是 02 的活）；
4. **账本不删不改**（`data/ledger/` 是已发事实账）；
5. **暴露实现 bug 交 proposal**：不自己改实现，整理成「哪个函数 / 期望 vs 实际 / 复现」清单交回 02。

## 交付清单

- [ ] 任务一：`tests/test_smoke_recut.py`（或按你判断拆分），pytest 全绿 + 不调 LLM/网络（可用 `pytest -m "not network"` 之类标记隔离，具体自定）
- [ ] 任务二（若做）：`tests/test_smoke_prescreen.py` + 合成样片命令固化成 fixture/conftest helper
- [ ] 全量 `pytest tests/` 全绿（含 04 的 369 用例不回归）
- [ ] proposal 清单（若有实现 bug）
