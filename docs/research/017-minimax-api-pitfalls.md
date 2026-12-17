# 017 — MiniMax API 调用坑清单（官方文档核对）

> 日期：2026-12-12
> 证据来源：platform.minimax.cn 官方文档「对话补全」「定价概览」（一手，强度 = 高）
> 触发背景：RES-019 降耗对比中发现 `reasoning_effort` 默认 max 的坑，用户要求「类似问题都查一下」，遂系统核对 chat/completions 全部请求参数。

## 一句话结论

MiniMax-M4 / M3.1-Flash 是「强制思考」的推理模型，多个常见参数**被固定或弃用**。项目代码里 `temperature=0.0`（静默失效）和 `max_tokens`（已弃用）两处都在踩坑，且都不报错、静默失效。

## 坑清单（全部官方一手）

| # | 参数 | 官方行为 | 项目现状 | 影响 |
|---|---|---|---|---|
| 1 | `temperature` | **固定为 1，传入值不生效** | `match.py:572` 传 `0.0`（想确定性） | ⭐ **静默失效**：实际一直 temperature=1（随机采样），输出不可复现 |
| 2 | `max_tokens` | **已弃用**，改用 `max_completion_tokens` | 全程用 `max_tokens` | 用了弃用参数 |
| 3 | `reasoning_effort` | 五档 low/medium/high/xhigh/max，**省略默认 max** | 没传 → 全程 max 档 | 思考 token 按最贵档烧（RES-019 已在测） |
| 4 | `thinking` | M4/Flash **强制开启**，传 `disabled` 返 HTTP 400 | 没传（默认 adaptive） | 思考关不掉，只能调 effort |
| 5 | `reasoning_split` | M4/Flash **不支持设为 false** | 没传 | — |
| 6 | usage 字段 | ~~无 `reasoning_tokens`~~ **实际返回**（⚠️ RES-019 实测修正，见文末） | 已落盘该字段（非零值） | 见文末「实测修正」 |
| 7 | prompt caching | 自动命中，响应 `prompt_tokens_details.cached_tokens`；缓存读取 0.30 元 vs 输入 5 元（16 倍） | 未主动利用 | 优化点：稳定前缀放前面省输入成本 |
| 8 | 系统前缀 | 每次请求附加 ~200 token | — | 可忽略 |

## 重点坑详述

### 坑 1：`temperature=0.0` 静默失效（最危险）

官方原文：「temperature 默认值:1，固定为 1，传入的值不会生效」。

`match.py` 传 `temperature: 0.0` 的意图是确定性输出（greedy decoding），但 M4 固定
temperature=1，**这个 0.0 被静默忽略**，实际一直是随机采样。

后果：
- 同一输入两次调用，输出措辞/卖点可能有差异，**不可复现**。
- 与 RES-012（SenseVoice 非确定性）是同一类「静默失效」——代码以为确定，实际随机。
- 对「评测集 / gold data」的稳定对比是致命的（用户 2.0 规划的重点）。

⚠️ MiniMax chat/completions **没有 `seed` 参数**，M4 无法靠参数实现确定性输出。
降低随机性的唯一手段是 `reasoning_effort=low`（思考少 → 输出更套路化、更稳）。

### 坑 2：`max_tokens` 已弃用

官方原文：「max_tokens 已弃用，请改用 max_completion_tokens」。

`match.py` / `analyze.py` / `copy.py` 全程用 `max_tokens`。`max_completion_tokens` 的语义
同样是「生成长度上限（含思考 token）」，切换不改变「思考 token 计入上限」这个行为，
只是参数名换新。

## 处置建议

1. `reasoning_effort`：RES-019 已在测（low/medium/max × M4/Flash），按结果定生产档位。
2. `temperature=0.0`：删掉（传了无效还误导），确定性需求改为「effort=low + 评测集用语义对比而非逐字对比」。
3. `max_tokens` → `max_completion_tokens`：随 RES-019 一起切，属 03 实现。
4. `reasoning_tokens` 字段：~~移除~~ **保留并落盘**（RES-019 实测返回非零值），降耗对比**单列 reasoning_tokens**。
5. prompt caching：把术语表/系统提示等稳定内容放 prompt 前缀，命中缓存省输入成本（次要杠杆）。

## 实测修正（2026-12-12，RES-019 真跑推翻坑 6）

坑 6「无 `reasoning_tokens` 字段」**是误判**——当时依据的是官方文档的响应**示例**（只列了
`prompt_tokens`/`completion_tokens`/`total_tokens`），把「示例没列」当成了「字段不存在」。

RES-019 真跑实测（`/tmp/res019/saveC-Flash-low/copy_usage.json`）单条 usage 实际返回：

```json
{
  "input_tokens": 1195, "output_tokens": 591, "reasoning_tokens": 438,
  "cached_tokens": 198, "total_tokens": 1786,
  "finish_reason": "stop", "reasoning_included_in_output": true
}
```

结论：**reasoning_tokens / cached_tokens 字段实际存在且非零**，且 `reasoning_included_in_output`
标志确认 reasoning 已含在 output 内（Flash-low 单款 reasoning 占 output 74%）。这两个字段
正是量化降耗的关键——降耗对比必须**单列 reasoning_tokens**，不能删。

教训：**「官方文档示例没列」≠「字段不存在」**，尤其 OpenAI 兼容接口常把 breakdown 字段
（`prompt_tokens_details` / `completion_tokens_details`）放在示例之外。下结论前应先真跑拿
真实响应。
