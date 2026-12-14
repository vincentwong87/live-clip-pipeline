# prompt-03：端到端重跑（必须走 run_batch）+ 内存预检护栏

## 背景：上次有两个硬伤，这次必须纠正

上次端到端验证没达标，两个问题（都是执行纪律问题，不是代码 bug）：

1. **绕过了 run_batch 编排层** —— 你上次直接调 `run_preselect.py`，没走 `run_batch.py`。导致编排层的 17 步顺序、两个人工关口、`--resume-from` 断点、报告生成**全都没被测到**。这次目标就是验证「编排层能串起来」，所以**必须用 `run_batch.py` 跑，禁止逐个手动调脚本**。

2. **137 死因没查清** —— 你上次说「退出码 137 / Signal SIGTERM，不是 OOM killer，重跑即好」。这里有两个硬伤：① 137 = SIGKILL（128+9），不是 SIGTERM（那是 143），你把两个混了；② 「重跑即好」是糊弄，违背排查纪律。

## 任务一：查清 137 根因（先做，别急着跑）

上次「内存爆」的真相至今没查清。回答清楚下面四个问题，**不许用「重跑即好」带过**：

1. 哪个步骤、哪个脚本、哪条命令退出码 137？
2. 确切信号是 **SIGKILL（退出码 137）还是 SIGTERM（退出码 143）**？两者差 6，别混。
3. 「safe-delete 护栏」是哪个函数、在哪个文件？为什么拦退第 1 轮 download（退出码 1）？
4. 结论：这个 137 是**内存被杀**，还是**护栏/别的逻辑主动杀的**？

排查方向（供参考，别照抄下结论）：
- macOS 上 OOM killer 很少见（走 memory pressure / jetsam，不是 Linux 的 OOM killer），所以 137 更可能是**主动 kill**（护栏、超时、或进程管理）。
- 可查 `log show --predicate 'process == "python3"' --last 30m` 看系统侧有没有 kill 记录。
- 如果查不清，就把**确切的命令 + 完整 stderr 末 20 行 + 退出码**原样贴回来，不要自己总结。

## 任务二：实现内存分级 + 预检护栏（README 台账 T56）

**背景**：这条和 137 独立成立——不管 137 是不是内存导致，低配机器（8GB 云主机/笔记本）跑 ASR 都需要提前拒绝，而不是跑到一半被杀。这是「发布前必须解决」项。

### 最小规格（做什么）

1. **新增内存检测纯函数**（零外部依赖，可单测）：
   - 检测物理内存：macOS `sysctl -n hw.memsize` / Linux 读 `/proc/meminfo` 的 `MemTotal`
   - 按内存映射 tier：`<8G → low`、`8~16G → mid`、`>16G → high`
   - 常量：ASR 最低门槛 = **4GB**

2. **tier 只覆盖 3 个真正敏感的旋钮**（别加多余的）：

   | 旋钮 | low | mid | high |
   |---|---|---|---|
   | download 并发 | 2 | 4 | 6 |
   | asr.chunk_seconds | 90 | 180 | 180 |
   | cut/subclip/trim 的 ffmpeg preset | ultrafast | veryfast | veryfast |

   ⚠️ 注意：`download 并发` 目前是代码默认值 6（`DEFAULT_HLS_CONCURRENCY`），**没外置到 config**——实现 tier 时先把它外置或让 tier 直接映射，别留两套默认值。

3. **预检拒绝（护栏）**：`run_batch` 启动时 + `asr` 步骤 run 前，检测物理内存 **< 4GB → 直接报错拒绝**，报清楚「内存不足（X GB），ASR 需 ≥4GB，请换机或跳过 analyze」，**不许跑到一半被 137 杀**。

4. **覆盖优先级**（从高到低）：CLI 显式传参 > 环境变量 `LIVE_CLIP_MEM_TIER`（手动锁 low/mid/high）> 自动探测 > config.toml 默认。config.toml 现有值**不动**，作为 mid/high 基线。

### 红线（别做的）

- **不做** download 并发之外的凑数优化（它 6 并发 × 8MB = 48MB，调它收益≈0，别为了「看起来在做内存优化」加无关旋钮）。
- **不改** ASR 的 180s 分片默认（那已经是 RES-013 的质量/内存平衡点），只有 low 档才降到 90。

## 任务三：用 run_batch 重跑端到端

### 第一步：清理脏产物（先列后删，清单贴进报告）

上次残留的脏产物全在 `data/sessions/7716544547778398996/` 下，直接整个删掉：

- `data/sessions/7716544547778398996/`（含 subclips.json 51 vs dense.json 24 vs `_dense` 75 个 mp4 混杂的脏数据）

**红线不碰**：`data/ledger/`（账本：B31 succeeded + C23 pending）、`data/cache/feishu_img/`、`data/live_list.json`、`data/archive/`。

### 第二步：确认 config

- `[steps.match].mode` = `llm`（验证视觉匹配）
- `[steps.upload].mode` = `recheck`（不动）
- `[steps.upload].account` 保持空，用 CLI `--account local-test` 传

### 第三步：走 run_batch（禁止绕过）

```bash
uv run python scripts/run_batch.py --root data --session 7716544547778398996 \
  --replay 7716544547778398996 \
  --url "$(python3 -c "import json;print(json.load(open('data/live_list.json'))[0]['m3u8_url'])")" \
  --account local-test --submit
```

- 先 `--dry-run` 预览 17 步顺序，贴给我看，再真跑。
- 在【关口 1：预选确认】停 → 把 `preselect.json` 交回确认。
- **如果 run_batch 卡住或报错：把报错原文 + 退出码贴回来，不许绕过它手动调脚本。** 这是本次的核心验证对象。

### 第四步（关口 1 确认后，人指示再跑）

不抢跑。等人在关口 1 确认 preselect 后，再往下 `--resume-from copy --submit`。

## 硬约束（红线汇总）

1. **必须走 `run_batch.py`**，禁止绕过编排层手动调脚本。
2. **报错必须查根因**，报「确切命令 + stderr + 退出码」，不许「重跑即好」。
3. 账本不删、不改；`reconcile` 回填等真发布后单独跑，本次不跑。
4. 任何一步失败：记退出码 + stderr，不静默跳过、不自己改断言。
5. `[steps.match].mode` 跑完恢复 `manual`（除非人另有指示）。

## 报告要求（贴回给我）

1. **任务一结论**：137 是哪个脚本、确切信号（KILL/TERM）、根因（内存杀 / 主动杀）、safe-delete 护栏是哪个函数。
2. **任务二产出**：新增/改动的文件清单、tier 映射落在哪、预检拒绝的报错文案、单测在哪（单测交 04，你只写实现）。
3. **任务三进度**：清理清单、run_batch 的 `--dry-run` 17 步预览、真跑每步退出码、关口 1 停点是否正常、preselect 候选（几款 + 各自 title/款号）。
4. 任何偏离上述约束的地方，逐条列出来。
