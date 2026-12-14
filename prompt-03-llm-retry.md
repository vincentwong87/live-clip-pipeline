# 交 03：MiniMax 额度恢复重试（三处 LLM 环节）+ recheck 人工兜底

## 一句话

MiniMax Token Plan 额度已恢复。RES-043 里三处当时由「对话层顶替」的 LLM 环节，现在各重跑**一次**，验证真 LLM 路径。**失败没关系，留档交人，不反复重试、不 fail-stop 卡死整个流程**；发布环节走 recheck（人点发布）。

## 背景（不用重新调研）

RES-043 真发验证时撞上 MiniMax 账户级 429（Flash + M4 同 429），三处 LLM 环节降级为对话层顶替，代码路径不变。现在额度恢复，重跑复现即可。权威记录见 [RES-043 §2 / §7](../../docs/research/043-real-publish-hashtag5-cover-basis.md)。

**本次涉及的场次 / key / 款号（沿用 RES-043，别自己另找）**：

| 项 | 值 |
|---|---|
| 场次（回放 ID） | `7716544547778398996` |
| recut-session | `s25` |
| 目标组 | group10 |
| 成片 key | `7716544547778398996@1157.700` |
| 款号（manual 档已确认） | `101-25C23` |

## 重跑三处（每处只重试一次）

### ① 款号 match llm 档

```bash
uv run python scripts/run_step.py match --only-styles 10
```

- 用 M4 视觉模型判定 group10 款号（**不给 `--apply-labels`**，让 LLM 自己判）。
- **预期**：LLM 判定 = `101-25C23`，与 manual 档一致。
- **失败（又 429 或其他）**：把 429 / 报错现场留档（日志 + 关键行），**继续用 manual 档已确认的 `101-25C23`，不阻塞**。

### ② 封面钩子文案（Flash）

```bash
uv run python scripts/run_cover.py --session 7716544547778398996 --recut-session s25 --only 7716544547778398996@1157.700
```

- **不给 `--cover-lines`**，让 Flash 按 `COVER_COPY_PROMPT` 真生成主/副标题钩子。
- **预期**：真钩子（不是「四经绞罗·版型」式卖点罗列、不是技术术语）；副标题从 basis 取（ADR-040 决策 4）。
- **失败**：留档，钩子沿用对话层已产出的（`不是印的，是织出来的` / `贝壳磨成粉贴上去`），不阻塞。

### ③ 封面视觉属性（M4）

```bash
uv run python scripts/run_cover.py --session 7716544547778398996 --recut-session s25 --only 7716544547778398996@1157.700 --vision
```

- **不给 `--vision-attrs`**，让 M4 真提取下装 7 字段。
- **预期**：color / silhouette / fabric_texture / hem / length / waist / leg 七字段齐全，无缺失无模糊。
- **失败**：留档，视觉属性沿用对话层已产出的，不阻塞。

## 硬约束（重要）

1. **每处只重试一次**。失败就停手留档，**不要反复重试**（额度可能没完全恢复，反复撞 429 没意义），**不要 fail-stop 卡死后续环节**——这就是「人工兜底」。
2. **发布环节用 recheck 模式**（默认，**不加 `--mode auto`、不加 `--confirm`**），停在点发布前，人点发布。代码里「recheck 失败 = 人工兜底、脚本不自动动作」已经是这个口径（`run_publish.py` L237-252），照用即可。
3. **不碰已闭环的代码**：`publish.py` 的填正文 / hashtag 点选 / 开关（AI 声明）/ dismiss / close_tab / set_location、`copy.py` 固定 5 格、`reconcile_upload.py`——都已验证对，**别改坏**。
4. **只跑不写测试**（补测清单交 04/05）。
5. 若又撞 429 或发现新 bug，**如实留档 + 台账**，不自己发明兜底逻辑。

## 验收判据（跑完贴回来）

1. **match llm 档**：判定款号 = ？（应 = `101-25C23`）；若 429，贴 429 关键行。
2. **封面钩子**：LLM 生成的「主 | 副」标题原文贴回来。
3. **封面视觉**：7 字段贴回来。
4. 若一路跑通到 publish recheck：把 `read_form()` 回读贴回来（caption + mention 数 + location + switches），我确认后再交你点发布。

## 交付

- 跑完按上面判据贴结果；失败的环节贴留档现场。
- 不 commit 临时日志；只 commit 代码改动（本次预期**零代码改动**，纯重跑验证）。
