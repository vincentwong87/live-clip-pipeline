# RES-037 —— match 环节「款号两模式」落地（manual 默认 / llm 可切，取消 off）

> **范围**：prompt-03-phase2-match-mode.md §33（§2 改动范围 / §3 红线 / §4 验收）
> **决策依据**：[ADR-038](../../docs/adr/038-llm-visual-one-shot.md) 决策 6
> **前置**：[RES-036](036-s32-visual-oneshot-implementation.md)（三合一实现 + 分辨率根因）
> **日期**：2026-12-14

> ⚠️ **本轮不写测试**（§3 红线 2）—— 单测交 04、自动化测试交 05。
> ⚠️ **本轮不碰 `cover.py`**（§3 红线 3）—— manual 档靠 `cover_frame=None` 走既有物理量兜底。
> ⚠️ **`match.py` 核心函数一行不删**（§3 红线 1）—— 只加 `usage` 字段与 `call_llm_with_usage` 换用。

---

## 0. 一句话结论

**两档 mode 全部落地**：默认切 `manual`（零 LLM、款号由人送开拍前标注），`llm` 档保留全部核心能力但**砍掉「无匹配 → 加密抽帧重跑」**（失败直接交人工），`off` 档**删除并改为非法值报错停**。

**manual 档已真跑验收通过**（零 token）：标注组落 `confirmed`、未标注组落 `manual_pending`、同款去重只对 `confirmed` 生效、`cover_frame` 全 null、`usage_total` 全 0。
**非法 mode（`off` / `bogus`）确认 `raise HardFailure`** —— 不再静默短路。
**llm 档离线 stub 验收通过**：7 组 = 7 次抽帧（interval 全 1.0，**无 0.5s 二次抽帧**）+ 7 次 LLM 调用，usage 逐组落盘并汇总。
⚠️ **llm 档真跑未做** —— MiniMax Token Plan 额度又见底（429），按 prompt §4 验收 3 留待额度恢复后补。

---

## 1. 改动清单

| 文件 | 改动 |
|---|---|
| `src/liveclip/core/config.py` | `mode` 默认 `"llm"` → `"manual"`；docstring 改写两档语义（`off` 已取消）；`retry_on_no_match` 默认 `True` → `False`；`retry_frame_interval` / `retry_on_no_match` 标「已废弃」 |
| `config.toml` | `[steps.match] mode = "manual"`；`retry_on_no_match = false`；两处注释重写 |
| `src/liveclip/steps/match.py` | 删 `off` 分支；加 `manual` 分支（`_run_manual` / `_load_manual_sku` / `_to_manual_record`）；非法 mode 报错停；llm 档删「加密重跑」块；`params` 加 `mode`；**usage 逐组落盘 + `usage_total` 汇总**；款号不在图库时告警 |
| `src/liveclip/match.py` | `FrameMatch` 加 `usage: LLMUsage \| None` 字段 + `to_dict()` 输出；`match_frames` 改用 `call_llm_with_usage`（`call_llm` 本身**不动**，其他调用方零影响） |

**未动**：`cover.py` / `match.py` 的 `match_frames`·`parse_visual_response`·`parse_match_response`·`build_candidate_pages`·`build_frame_grid`·`_as_bool`·`frame_no_to_sec`·证据链 prompt·16 格/页 + 460px 常量 / `tests/`。

---

## 2. 验收结果

### 2.1 manual 档（真跑，零 LLM）✅

造 `data/recut/s25/match/manual_sku.json`（标 22/18 两组，留 42 不标），跑
`scripts/run_step.py match --root data --session s25 --only-styles 42,22,18`：

```
[match] 人工标注档完成：已标注 2，待人工标注 1（零 LLM 调用）
```

| 组 | assignment.status | cover_frame | usage |
|---|---|---|---|
| 22 | `confirmed`（`101-25C10`） | `null` | `null` |
| 18 | `confirmed`（`101-25C10`） | `null` | `null` |
| 42 | `manual_pending`（款号空） | `null` | `null` |

- **同款去重只对 `confirmed` 生效** ✅：`kept=[22]`、`dropped=[18]`（22 分更高）；
  `manual_pending` 的 42 **不参与**去重（款号还没定，去重会把不同款误并）
- **`cover_frame` 全 null** ✅ ⇒ 下游 `cover.py:pick_frame` 自动走物理量兜底（清晰度+稳定性），**无需改 cover.py**
- **`video_description` 空、`selected_frames` 空** ✅
- **`usage_total` = `{input:0, output:0, total:0}`** ✅ ⇒ **零 LLM 调用、零 token**（真跑日志无 M4 请求）
- **款号不在图库时告警** ✅（只告警、**不改归属**）：标 `TYPO-999` ⇒
  「人工标注的款号 TYPO-999 不在款图库里（可能写错），请复核」—— 零成本（读本地索引，不调 LLM）

### 2.2 非法 mode 报错停 ✅

| mode | 结果 |
|---|---|
| `off` | `硬失败：match.mode='off' 非法。合法取值：('manual', 'llm', 'embedding') —— ⚠️ off 档已于 2026-12-14 取消（ADR-038 决策 6）…` |
| `bogus` | 同上，报错信息一致 |

⇒ **不再静默短路**（原 `off` 分支是直接 `return StepOutcome(ok)`）。

### 2.3 缺标注文件不报错 ✅

删掉 `manual_sku.json` 后重跑 ⇒ 3 组全落 `manual_pending`、`dedup.kept=[]`、
只打一条 warning「未找到人工标注文件 …（不阻塞）」⇒ **不阻塞主流程**。

### 2.4 llm 档（离线 stub，零 token）✅

stub 掉 `call_llm_with_usage`，跑全 Top7（42/15/3/22/18/28/24）：

| 场景 | LLM 调用 | 抽帧调用 | 落盘 |
|---|---|---|---|
| 全部有匹配 | 7 次 | `[(42,1.0),(15,1.0),(3,1.0),(22,1.0),(18,1.0),(28,1.0),(24,1.0)]` | `confirmed` + 去重只留打分最高 |
| **全部无匹配** | **7 次** | **同上，interval 全 1.0** | `out_of_library` + sku「待确认」 |

⇒ **无匹配时不再触发 0.5s 加密重跑**（此前会多一次 `_extract_frames(interval=0.5)` + 一次 M4），
7 次调用不会变 14 次。核心识别链路（抽帧 → 三合一 → 解析 → 去重 → 落盘）**未被破坏**。

⚠️ **llm 档真跑未做** —— 额度 429（`MiniMax Token Plan 用量上限`），
按 prompt §4 验收 3「等明天额度恢复再跑」留待补。

---

## 3. usage 落盘（补上一轮的坑）

上一轮 RES-036 §6 记的坑：`match_result.json` 只落 `params`、**不落 usage** ⇒ 成本对账只能靠估
（重蹈 RES-021「旧分析侧无 usage 落盘」覆辙）。本轮补：

- `match_frames` 改用 `call_llm_with_usage` ⇒ `FrameMatch.usage` 有值
- 逐组落 `usage`（input/output/reasoning/cached/total/finish_reason）
- 顶层落 `usage_total` 汇总（manual 档恒为 0）
- ⚠️ **不落 usage 到 `match_result.json` 之外的新文件**（prompt §5 硬要求）

---

## 4. 交 04 / 05 的补测清单（不在本轮做）

- `MatchConfig`：`mode` 默认 `"manual"`；`retry_on_no_match` 默认 `False`
- `steps.match.run`：非法 mode（含已取消的 `off`）⇒ `HardFailure`，**不得静默短路**
- `_load_manual_sku`：键为数字 `42` 与字符串 `"group42"` 两种都认；值空串跳过；
  文件不存在 / 非 dict / 非法 JSON ⇒ 返回空表**不抛异常**
- `_to_manual_record`：标注 ⇒ `confirmed` + `sku`；未标 ⇒ `manual_pending` + `sku=""`；
  `cover_frame`/`cover_sec` 为 `None`、`video_description` 为 `""`、`usage` 为 `None`
- `_dedup_by_sku`：`manual_pending` **不参与**去重（只认 `confirmed`）
- manual 档：款号不在图库 ⇒ **只 warning 不改归属**（`assignment.status` 仍是 `confirmed`）
- `_write_result`：`params.mode` 落档；`usage_total` 汇总正确
- llm 档：**无匹配时不触发第二次 `_extract_frames`**（不再有 0.5s 加密抽帧）
- `match_frames`：`usage` 有值且 `to_dict()` 正确输出；`call_llm` 本身行为不变
- 集成（05）：manual 档端到端 —— 造标注文件 → 跑 match → 核对落盘结构 + 零 token

---

## 5. 遗留问题

| # | 问题 | 状态 |
|---|---|---|
| 1 | **llm 档真跑复验**（prompt §4 验收 3）：切回 `llm` 跑 42/22/18，确认款号与之前一致（42→`101-25B31`、22/18→同款 `101-25C10`）且**无二次抽帧** | ⏸ **额度 429**，额度恢复后一条命令即可：`python3 scripts/run_step.py match --root data --session s25 --only-styles 42,22,18`（需先临时改 `config.toml` 的 `mode`） |
| 2 | **`manual_sku.json` 谁填、什么时候填** —— ADR-038 决策 6 说「人送开拍前标注」，但**送开拍流程本身尚未接通**（本轮只是 match 步骤能读这个文件） | ⏸ 属 01/02 的流程问题，**不是 03 的活** |
| 3 | **`manual_pending` 的下游消费** —— 款号空的组在「选片新鲜度调权」「发布回填账本」两处怎么算，当前无实现 | ⏸ 两处都还没到实现阶段（阶段 2 后续） |
| 4 | `manual_sku.json` 的**校验** —— 当前只告警不改归属（款号不在图库 ⇒ warning），因为「误匹配不可逆」是 ADR-038 的核心顾虑 | ✅ 本轮加了**只告警**的零成本校验（读本地索引，不调 LLM）；⚠️ **强制校验（拒绝写错款号）需 02 拍板** |
