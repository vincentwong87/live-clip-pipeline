# RES-038 —— manual 档改「两段式交互标注」（删 manual_sku.json，加 --apply-labels 补标入口）

> **范围**：prompt-03-phase2-match-mode.md（第二轮修订；§2 改动范围 / §3 红线 / §4 验收）
> **决策依据**：[ADR-038](../../docs/adr/038-llm-visual-one-shot.md) 决策 6（2026-12-14 **二次修订**）
> **前置**：[RES-037](037-s33-match-mode-manual-llm.md)（上一轮 manual/llm 两模式 —— 本轮改的是它的 manual 档）
> **日期**：2026-12-14

> ⚠️ **本轮不写测试**（§3 红线 2）—— 单测交 04、自动化测试交 05。
> ⚠️ **本轮不碰 `cover.py`**（§3 红线 3）—— manual 档靠 `cover_frame=None` 走既有物理量兜底。
> ⚠️ **llm 档一行不碰**（§3 红线 4）—— 决策 1~5 原样；离线 stub 回归确认未被破坏。
> ⚠️ **本轮不真跑 llm 档**（§1.2）—— 额度未恢复，留待补。

---

## 0. 一句话结论

**manual 档从「读用户手写文件」改成「两段式交互标注」**：段1 脚本出待标注清单（含代表画面），
段2 对话层 AI 问用户、人答、AI 通过 `--apply-labels` 参数填回。**`manual_sku.json` 删除，用户永远不碰文件。**

**manual 段1 + 段2 均真跑验收通过（零 token）**；**llm 档离线 stub 回归通过**（5 组 = 5 次抽帧、interval 全 1.0、无二次抽帧）。

⚠️ **代表画面不做自动挑帧**（用户 2026-12-14 明确指示：「我看视频就行，你不用帮我挑选帧，你也选不好」）⇒ 改为**等间隔取中点帧**，款号判断权完全在人。

---

## 1. 改动清单

| 文件 | 改动 |
|---|---|
| `src/liveclip/steps/match.py` | **删** `_load_manual_sku`（文件读取）、`MANUAL_SKU_REL` 常量；**加** `parse_labels`（`--apply-labels` JSON 解析，键兼容 `42` / `"group42"`）、`_pick_representative_frame`（等间隔中点帧）、`_write_pending_list`（落 `match/manual_pending.json`）；`_run_manual` 加 `labels` 参数并分两段；`_to_manual_record` 改为「段1 直接产 manual_pending / 段2 直接产 confirmed」（不再有「扁平映射 → assignment」转换层）；`run()` 加 `labels` 参数 + 「llm 档带 labels ⇒ HardFailure」；`_write_result` 加 `labels_source` 参数 |
| `scripts/run_step.py` | 加 `--apply-labels` 参数（JSON 字符串）；透传到 `match.run(labels=...)`；非 match 步骤传了 ⇒ HardFailure；顺手把该文件的 6 条 mypy 基线错误修掉（`assert isinstance` 收窄类型，替掉失效的 `# type: ignore`） |
| `src/liveclip/core/config.py` | **仅 docstring**：`manual` 档描述从「人送开拍前标注、零抽帧」改为「对话层交互标注、零 LLM」（原描述已与实现不符） |

**未动**：`cover.py` / `config.toml` / `match.py` 的任何核心函数（`match_frames`·`parse_visual_response`·
`parse_match_response`·`build_candidate_pages`·`build_frame_grid`·`_as_bool`·`frame_no_to_sec`·
证据链 prompt·16 格/页 + 460px 常量） / `tests/`。

---

## 2. 验收结果

### 2.1 manual 段1（出待标注清单，零 LLM）✅

```bash
.venv/bin/python scripts/run_step.py match --root data --session s25 --only-styles 42,22,18
```

```
[match] 人工标注档完成：已标注 0，待人工标注 3（零 LLM 调用）
  成功 1  警告 3  失败 0
```

| 验收项 | 结果 |
|---|---|
| `match/manual_pending.json` 生成 | ✅ `[{group_id, final_score, frame}]` 三条齐全 |
| 每组有代表画面路径 | ✅ `data/recut/s25/match/frames/group{18,22,42}.jpg` 实际落盘 |
| `match_result.json` 全 `manual_pending` | ✅ 三组 `{"status":"manual_pending","sku":""}` |
| `cover_frame` 全 null | ✅ |
| **零 LLM 调用** | ✅ `usage_total = {input:0, output:0, total:0}`，日志无 M4 请求 |
| `params.labels_source` | ✅ `"pending"` |

### 2.2 manual 段2（补标回填，零 LLM）✅

```bash
.venv/bin/python scripts/run_step.py match --root data --session s25 \
  --only-styles 42,22,18 --apply-labels '{"42":"101-25B31","22":"101-25C10","18":"101-25C10"}'
```

```
[match] 人工标注档完成：已标注 3，待人工标注 0（零 LLM 调用）
```

| 验收项 | 结果 |
|---|---|
| 指定组变 `confirmed` | ✅ 42→`101-25B31`、22→`101-25C10`、18→`101-25C10` |
| 未在参数里的组保持 `manual_pending` | ✅（另跑 `{"42":..,"18":..}` 时 22 保持 pending） |
| 同款去重 | ✅ `kept=[22, 42]`、`dropped=[18]`（22 分 91.13 > 18 分 89.5） |
| `params.labels_source` | ✅ `"interactive"` |
| **不落 `manual_sku.json`** | ✅ 磁盘 `match/` 目录只有 `frames/` + `manual_pending.json` + `match_result.json` |
| 零 token | ✅ `usage_total` 全 0 |

### 2.3 错误处理 ✅

| 场景 | 结果 |
|---|---|
| `mode = "off"` | ✅ 硬失败，**退出码 1**，报「`off` 档已于 2026-12-14 取消…」 |
| `--apply-labels '{bad json'` | ✅ 硬失败，退出码 1，报 JSON 格式错并给正确示例 |
| 非 match 步骤传 `--apply-labels` | ✅ 硬失败，报「只支持 match 步骤」 |
| llm 档传 `--apply-labels` | ✅ 硬失败，报「只对 manual 档有效」 |

### 2.4 llm 档回归（离线 stub，零 token）✅

| 检查 | 结果 |
|---|---|
| llm 档仍走 `_run_llm` | ✅ 5 组确认 / 0 待确认 / 0 失败 |
| **无二次抽帧** | ✅ 抽帧记录 `[(3,1.0),(15,1.0),(18,1.0),(22,1.0),(42,1.0)]` —— interval 全 1.0，**无 0.5s** |
| llm 调用次数 | ✅ 5 次 = 5 组（一次调用一批） |
| manual 段2 零抽帧零 LLM | ✅ 抽帧 0 次、LLM 0 次 |

**ruff check 全绿 + ruff format 已对齐 + mypy 两个改动文件零错。**

---

## 3. ⚠️ 代表画面：不做自动挑帧（用户 2026-12-14 指示）

用户原话：「**我看视频就行，你不用帮我挑选帧，你也选不好，不要在这里浪费时间**」。

⇒ 段1 的代表画面改为**等间隔取中点帧**（`dur/2` 处抽 1 帧），**不跑任何选帧算法**。
款号判断权完全在人 —— 脚本只负责给出「一条组 → 一张画面」的索引。

**实测反证（为什么物理量挑帧不可用，留档避免以后再走一遍）**：

group42 组素材 48.5s，前 40s 是**干花装饰**、41~48s 才是商品画面。逐 0.5s 量了三组物理量：

| 信号 | 干花段（0~8s） | 商品段（41~48s） | 能否区分 |
|---|---|---|---|
| 边缘密度（现有清晰度代理） | **13.6~14.5** | 11.7~12.3 | **方向相反** ❌ 干花纹理比衣服更锐 ⇒ 清晰度峰值落在装饰段 |
| 稳定性（帧间差） | 0.3~1.2（极静） | 2.5~12.4 | ❌ 与「是否展示商品」无关 |
| 色彩离群度（YUV 与全片均值距离） | 7.4~7.5 | 8.8 | ❌ 离群 Top6 里 4 个仍落在干花段 |
| 中心区域边缘密度 / 全图 | 1.56~1.64 | 1.05~1.19 | ❌ 商品段更低，但 18~40s 段同样低（1.14~1.24），区分度不足 |
| 场景切换（`select='gt(scene,0.25)'`） | group42 **零切换** | — | ❌ 42 组无切换点可用 |

⇒ 物理量/启发式信号**都不能可靠定位「商品正在被展示」的时刻**，即便找到也是巧合而非判据。
**结论交给人眼是最优解**，不再投入。

---

## 4. 落盘契约

### `match/manual_pending.json`（段1 产物）

```json
[
  { "group_id": 18, "final_score": 89.5,  "frame": "data/recut/s25/match/frames/group18.jpg" },
  { "group_id": 22, "final_score": 91.13, "frame": "data/recut/s25/match/frames/group22.jpg" },
  { "group_id": 42, "final_score": 92.29, "frame": "data/recut/s25/match/frames/group42.jpg" }
]
```

**不含款号** —— 清单只回答「哪条组 ↔ 哪张画面」，款号由段2 的参数回填。

### `match_result.json` 的 `params`

| 字段 | 段1 | 段2 | llm 档 |
|---|---|---|---|
| `mode` | `manual` | `manual` | `llm` |
| `labels_source` | `pending` | `interactive` | `""` |

### 命令行契约

```bash
# 段1：出待标注清单（零 LLM）
run_step.py match --root data --session s25 --only-styles 42,22,18

# 段2：补标回填（零 LLM），键兼容 "42" 与 "group42"
run_step.py match --root data --session s25 --only-styles 42,22,18 \
  --apply-labels '{"42":"101-25B31","22":"101-25C10","18":"101-25C10"}'
```

---

## 5. 交 04 / 05 的补测清单（不在本轮做）

- `parse_labels`：键兼容 `"42"` / `"group42"`；非法 JSON / 非对象 / 非字符串值 / 非法组号 ⇒ `HardFailure`；空字符串款号被跳过。
- `_write_pending_list`：清单结构 `[{group_id, final_score, frame}]`；组素材缺失时 `frame=""`；**不含款号字段**。
- `_pick_representative_frame`：抽不出时返回 `None`（不抛异常、不阻断标注）。
- **段1 与段2 的分岔**：段1 全 `manual_pending` + 落清单 + `labels_source="pending"`；段2 只把参数里的组改 `confirmed`、其余保持 pending、**不落清单**、`labels_source="interactive"`。
- `_to_manual_record`：manual_pending 组的 `cover_frame` 为 `None`、`usage` 为 `None`。
- `_dedup_by_sku`：**只对 `confirmed`** 去重；`manual_pending` 不参与。
- 回归：`--apply-labels` 在非 match 步骤 / llm 档 ⇒ `HardFailure`；非法 `mode` ⇒ `HardFailure` 且退出码 1。
- **磁盘断言**：跑完段2 后 `match/` 目录下**不得存在 `manual_sku.json`**。
- 集成（05）：段1 → 读清单 → 段2 补标 → 端到端 `match_result.json` 的 `assignment.sku` 正确。

---

## 6. 遗留问题

1. **llm 档真跑复验仍欠** —— MiniMax Token Plan 额度未恢复（上轮 429）。恢复后跑
   `run_step.py match --root data --session s25 --only-styles 42,22,18`（需把 `config.toml` 的 `mode` 临时切回 `"llm"`），
   核对 42→`101-25B31`、22/18→同款 `101-25C10`，且日志无第二次抽帧。
2. **代表画面只是「索引」不是「答案」** —— 用户要自己看视频判断款号。若日后想自动化，
   需要的是**商品识别**能力（VLM / 人脸服装检测），不是帧质量启发式（见 §3 实测）。
3. **`manual_pending.json` 与 `match_result.json` 的组集合可能不同步** —— 段2 若用不同的
   `--only-styles` 跑，段1 的清单不会自动更新。当前靠调用方传一致的 `--only-styles` 保证。
