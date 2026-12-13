# RES-036 —— ADR-038 三合一视觉匹配落地（实现完成 + 真跑被外部额度阻塞）

> **范围**：prompt-03-phase2-visual-oneshot.md §32（§3.1~§3.5 实现 / §4 架构衔接 / §5 边界）
> **决策依据**：[ADR-038](../../docs/adr/038-llm-visual-one-shot.md) 决策 1~5
> **前置**：[RES-035](035-llm-visual-one-shot-validation.md)（六测 + 黄金标准 + AB 对照 —— 证据来源）
> **日期**：2026-12-13

> ⚠️ **本轮不写测试**（§5 硬边界）—— 单测交 04、自动化测试交 05。
> ⚠️ **本轮不真出封面图**（§5 成本边界）—— 开拍 15 豆/次，出图留正式出片环节。
> ⚠️ **真跑三 case 被外部阻塞** —— MiniMax Token Plan 额度耗尽（见 §5），**非代码问题**。

---

## 0. 一句话结论

**ADR-038 五项决策全部实现完毕，离线链路验证全通**（读打分 → Top N 组 → 1s 密集抽帧
→ 三合一调用 → 解析 → 同款去重 → 落盘，全链路用 stub 走通，48 帧密集抽帧符合决策 2）。

⚠️ **真跑三个验收 case 未完成** —— MiniMax 账号 Token Plan 用量已触顶
（`429 rate_limit_error / 2056 已达到 Token Plan 用量上限`），**M4 与 M3.1-Flash
两个模型都是同一个错误** ⇒ 账号级配额耗尽，非模型/代码问题。额度恢复后重跑即可。

---

## 1. 实现落点（5 个改动点全落）

| prompt § | 落点 | 状态 |
|---|---|---|
| §3.1 帧选择 | `src/liveclip/match.py` `build_frame_grid`（列数自适应）+ `src/liveclip/steps/match.py` `_extract_frames` | ✅ |
| §3.2 证据链 + 三合一 prompt | `src/liveclip/match.py` `MATCH_PROMPT` | ✅ |
| §3.3 多色并排候选 | `src/liveclip/match.py` `CandidateUnit` / `_compose_unit_images` + `src/liveclip/feishu.py` 多图 index | ✅ |
| §3.4 封面帧衔接 | `src/liveclip/cover.py` `pick_frame` | ✅ |
| §3.5 解析与归属 | `src/liveclip/match.py` `parse_visual_response` / `frame_no_to_sec` | ✅ |

### 1.1 §3.1 帧选择 —— LLM 自选取代物理量预筛

- `_extract_frames()`：`ffmpeg -vf fps=1,scale=480:-2` **抽全片所有帧**，
  **不做物理量打分、不预筛**（`measure_frame_quality` / `select_frames` 从选帧链路彻底退出）。
- 实测 group42（素材 47.04s）→ **48 帧**，帧号 ↔ 时间对应 = 第 (n-1)×interval 秒
  （`fps` 滤镜从 t=0 等间隔取 ⇒ 与 `frame_no_to_sec` 换算一致）。
- `build_frame_grid()` 列数**自适应**（≤9→3 / ≤36→6 / >36→8）——
  固定 6 列会把 48 帧拉成又高又窄的长条，缩放后细节全丢。
- ⚠️ `frames_per_call` **已停用**（ADR-009 决策 1/3 被 ADR-038 取代），
  但**字段保留** —— 删掉会让既有 `config.toml` 报「未知字段」而启动失败。

### 1.2 §3.2 三合一 prompt

一次调用输出：`selected_frames` / `视频中商品描述` / `cover_frame` + `cover_desc` /
`候选编号` + `置信度` + `理由` / `若无匹配`。

- **证据链硬要求**：理由必须逐条写「图A 的 X 特征 ↔ 图B 该编号的 X 特征」，
  至少覆盖**门襟扣型 / 领型 / 纹样·面料**各一条；**对不上必须如实写「对不上」并降置信度或判无匹配，禁止脑补**。
- **颜色是变体不是款差异** —— 已在 prompt 里显式声明。
- **封面帧构图要求**：主体居中、主播仅在边缘或不入画、衣服完整可见。
- **无「展示起点」字段** —— RES-035 §3 已坐实该字段不稳定（42 组 1s/2s 抽帧差 29s）。
- ⚠️ **措辞避坑**：`FORBIDDEN_FIELDS` 含「款号」，prompt 若写「款号归属」会被
  `sanitize_for_llm` 的正则连同后文删掉 ⇒ 改写为「**匹配结果**」。
  实测 `sanitize_for_llm(MATCH_PROMPT) == MATCH_PROMPT`（✅ 未被误删）。

### 1.3 §3.3 多色并排候选

- **写端**：`save_gallery_index` 分两种结构 —— 单图款照旧
  `{"sku","file","sha256","source"}`；多图款 `{"sku","files":[...],"sha256":{名:摘要},"source"}`。
- **读端**：`load_gallery_files()` **兼容三种形态**（旧扁平多条 / 单图新 / 多图新），
  统一归并为「一个款号 → 一张或多张图」。
- **变体图收编**：磁盘上的 `<sku>_<后缀>.jpg` 自动归入该款
  （分隔符用 `_` 而非空 —— 否则 `101-25B3` 会把 `101-25B31.jpg` 误吞成自己的变体）。
  ⇒ `101-25B31.jpg`（红）+ `101-25B31_black.jpg`（黑）自动归并为一款两图。
- **并排渲染**：`_compose_unit_images()` 两步法 —— 各自归一化 → `hstack`。
  ⚠️ **实测坑**：`scale+pad` 写进同一个 `filter_complex` 的两路，第二路会报
  「Padded dimensions cannot be smaller than input dimensions」（pad 在多输入图里
  拿不到正确参考尺寸）⇒ 改为**先各自 `-vf` 归一化成 PNG，再 `hstack`**。
  ⚠️ **不能用 `concat`** —— concat 是「把帧当视频序列接起来」，对静态图会竖着堆成一列。
- **实测**：168 款 → 只有 `101-25B31` 是多图款；候选拼图第一格呈现**红黑并排**，
  **编号 A = 一个款号**（验收标准 3 ✅）。

### 1.4 §3.4 封面帧衔接

`pick_frame(video, out_path, *, cover_frame=None, frame_interval=1.0)`：

- **LLM 帧号优先** → `frame_no_to_sec()` 换算秒 → 抽那一帧。
- **物理量降级为兜底** —— 仅在 `cover_frame` 缺失**或帧号超出片长**时走
  「清晰度 + 稳定性」最高帧。
- 帧号 → 秒的换算**由代码算**（ADR-038 决策 5），模型不报秒。

### 1.5 §3.5 解析与归属

- `parse_visual_response()` → `VisualParse`（assignment / confidence / reason /
  video_description / selected_frames / cover_frame / cover_sec / cover_desc / no_match）。
- `frame_no_to_sec(frame_no, *, interval=1.0)` = `(n-1) × interval`；
  **加密重跑（0.5s）时映射同步变密** ⇒ `frame_interval` 一路从 config 传到解析层。
- 款号归属沿用 `Confirmed` / `NeedsConfirm` 代数类型不变（判定规则抽成共享 helper
  `_assignment_from_payload`，`parse_match_response` 变成薄封装）。
- ⚠️ **修了一处布尔解析隐患**：模型可能回字符串 `"false"` / `"否"`，
  而非空字符串在 Python 里 `bool()` 就是 True ⇒ 「明确说不是」会被读成「是」。
  新增 `_as_bool()` 显式处理。

---

## 2. §4 架构衔接点（3 条全落）

| # | 衔接点 | 实现 |
|---|---|---|
| 1 | 输入换成**选片后的 Top N 组** | 读 `data/recut/<session>/scoring/quality_score.json` → 按 `final_score` 降序取 Top N（`cfg.top_n`，默认 **7**，给同款剔除留缓冲）；视频 = `group<NN>_素材.mp4`；组号口径 = `group_id`（与 subcopy 的 `only_styles` 同口径） |
| 2 | **同款去重后置** | `_dedup_by_sku()`：只对**已确认**款号归并，同款只留 `final_score` 最高的，其余进 `dropped`（带 `kept_group_id`）；`needs_confirm` / `out_of_library` **不参与**（款号还没定，去重会把不同款误并） |
| 3 | **无匹配分两路** | `no_match` → 用 `retry_frame_interval`（0.5s）**加密抽帧重跑一次**；仍无匹配才归「库外」，款号字段标「**待确认**」交人工 |

**配置外置**（`config.toml [steps.match]`）：`top_n` / `frame_interval` /
`retry_frame_interval` / `retry_on_no_match` / `reasoning_effort` 全部可配。

**落盘**：`data/recut/<session>/match/match_result.json`（与选片产物同源，
`Workspace.recut` 新增属性）。

---

## 3. 离线链路验证（stub 掉 LLM，全链路走通）

用 stub 替换 `call_llm` 跑 `match` 步骤（组 42 / 22 / 18）：

- ✅ 读打分 → 选组 → 抽帧（48 帧）→ 拼帧图 → 拼候选图 → 调用 → 解析 → 记录 → 去重 → 落盘。
- ✅ **同款去重生效**：三个组都被判到同一款号 ⇒ `kept=[42]`（打分最高），
  `dropped=[22, 18]`（带 `kept_group_id=42`）。
- ✅ 记录字段齐：`reason` / `video_description` / `selected_frames` / `cover_frame` /
  `cover_sec` / `cover_desc` / `no_match` / `retried`。
- ✅ **无「展示起点」字段**（验收标准 1 的一半 ✅）。
- ✅ `mypy` 4 文件零错误。

> ⚠️ 验证脚本写在 `/tmp`，**不进仓库**（§5 边界：只写实现不写测试）。

---

## 4. ⚠️ 真跑被外部阻塞（429）

第一次真跑（`group42`）即被拦：

```
[match] 匹配失败（款号保持为空，不阻断）: 调用 LLM 失败：HTTP 429
{"type":"error","error":{"type":"rate_limit_error",
 "message":"已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056)"}}
```

排查结论：

| 检查 | 结果 |
|---|---|
| 代码路径 | ✅ 正常（stub 下全通） |
| 端点 / 凭据 | ✅ 正常（`https://api.minimaxi.com/v1/chat/completions`，`~/.workbuddy/models.json` 读得到） |
| `MiniMax-M4` 单次文本调用 | ❌ 429（同一错误） |
| `MiniMax-M3.1-Flash` 单次文本调用 | ❌ 429（同一错误） |
| 判定 | **账号级 Token Plan 配额耗尽** —— 非模型、非代码、非配置 |

⇒ **额度恢复后重跑即可**，不需要改代码。三个验收 case 的重跑命令：

```bash
.venv/bin/python scripts/run_step.py match --root data --session s25 --only-styles 42,22,18
```

验收时逐条核对（prompt §6）：

1. `group42` → 命中 **101-25B31**，理由含「图A↔图B 门襟扣型/领型对应」证据链，
   `cover_frame` 有值（可反推秒），`视频中商品描述` 有内容，无「展示起点」字段。
2. `group22` 与 `group18` → 各自判到**同一款 101-25C10**。
3. 候选拼图 → `101-25B31` 红黑并排成一个单元（离线已验 ✅，真跑只需确认编号映射）。

---

## 5. 本轮改动清单（2 个 commit，已 push）

| commit | 内容 |
|---|---|
| `87e1caa` | docs：ADR-038 定稿 + RES-035 验证 + ADR-009 决策 1/3 取代标注 + 台账 + CHANGELOG |
| `2c58a4a` | feat：match 三合一实现（match.py / steps/match.py / cover.py / feishu.py / gallery.py / config / workspace / run_step.py） |

---

## 6. 交 04 / 05 的补测清单（不在本轮做）

- `parse_visual_response`：`"若无匹配": "false"` 字符串不应判为 True（`_as_bool`）。
- `frame_no_to_sec`：interval 0.5 时 `(n-1)×0.5`；`None` → `None`。
- `_assignment_from_payload`：置信度「低」+ 单候选 ⇒ 不得判 `Confirmed`。
- `load_gallery_files`：三种 index 形态（旧扁平 / 单图新 / 多图新）读出同一款多图；
  `<sku>_*` 变体收编；`101-25B3` **不得**吞掉 `101-25B31.jpg`。
- `_dedup_by_sku`：只对 `confirmed` 去重；同款保留 `final_score` 最高者。
- `_compose_unit_images`：多图并排产出单张图、编号只对应一个款号。
- 集成（05）：`match` 步骤端到端 —— 打分产物 → Top N → 结果落 `match/match_result.json`。
