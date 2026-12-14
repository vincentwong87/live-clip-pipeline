# 交接提示词 —— 封面生成独立改造（`prompt-03-cover.md`）

> **交接目标**：封面（cover）从 match 交接里**独立出来**，一次做完四件事——① **画面来源改「商品图参考（首选）+ 切片帧兜底」**；② **保真清单精简为「第一眼大结构」**；③ **文案改「LLM 钩子生成」**；④ **`pick_frame` 物理量兜底退役**。
> **依据**：ADR-040（封面整体方案）+ ADR-039（文案 hashtags，被 ADR-040 决策 4 演进）+ ADR-038 决策 6（封面帧跟 mode 走，降级为切片帧兜底场景）。
> **基线**：match 侧已实现「manual 两段式交互标注」（RES-038，commit `f52a0fe`）：段1 抽候选帧、段2 `--apply-labels` 填回款号 + `cover_sec`。**本轮不动 match 侧，只改 cover 侧**。concat 帧率修复在另一个 prompt（`prompt-03-phase2-match-mode.md`），本轮不碰。
> **当前分支**：`release/V2.0`。**只在本分支 feature 上 commit，不碰 main、不 merge、不 tag。**

---

## 0. 先读这几份（换模型后必须重新对齐上下文）

你（03）是从 MiniMax 模型换到积分制模型接手的，**看不到之前的对话**，先按顺序读对齐：

1. `docs/adr/040-cover-product-image-first-eye-fidelity-hook.md` —— **本轮权威决策**（封面定位/画面来源/保真清单/文案钩子/独立）。
2. `docs/adr/039-cover-copy-source-hashtags.md` —— 上一版封面文案（副标题 hashtags），决策 1 被 ADR-040 决策 4 演进。
3. `docs/adr/018-cover-generation.md` —— 封面生成路线（开拍 chat 出图 + 本地写文案）。
4. `docs/research/006-cover-generation-routes.md` —— 开拍 chat 契约 + 三行文案来源规则 + 纹样失真天花板。
5. `src/liveclip/cover.py` —— 你要改的文件（现全文）。
6. `src/liveclip/match.py` 的 `frame_no_to_sec`（封面帧帧号→秒，切片帧兜底要用）。
7. 两个 skill 的 `SKILL.md`（钩子方法论来源）：`~/.workbuddy/skills/video-script-dissect/SKILL.md` + `~/.workbuddy/skills/tiktok-viral-hunter/SKILL.md`。

**为什么换模型不影响之前的成果**：代码里 `call_llm` 调的模型是运行时配置（`config.toml`），跟你会话用哪个模型无关。你换模型只改变「写代码时烧谁的额度」，不改变代码行为。

---

## 1. 封面定位（先认清，别做反）

**封面 = 吸引点击，不是展示细节。** 封面停留时间短，第一眼能看见的才值得强约束，细节（省道、偏移幅度、盘扣数量、下摆弧度）既不必要、AI 也保不住（RES-006 §6 纹样失真天花板）。

⇒ 保真只到「第一眼大结构」，文案只求「钩子」，不追求 1:1 还原、不放技术术语。

---

## 2. 画面来源：商品图参考（首选）+ 切片帧兜底

封面重绘的参考图按优先级选：

| 优先级 | 参考图 | 何时用 |
|---|---|---|
| 1（首选） | **sku 商品图** `data/cache/feishu_img/<sku>.jpg` | sku 在图库有图 |
| 2（兜底） | **切片帧**（`cover_frame` 帧号 or `cover_sec` 秒抽帧） | sku 无商品图 |

**为什么商品图强**（ADR-040 背景）：干净、完整、无水印、设计点（门襟偏移、盘扣样式）清楚，开拍照图重绘比照切片帧准得多。v3 实证：喂商品图后门襟「斜线转直」大走势保住，而 v1 喂切片帧（物理量挑到空人台帧）直接虚构一件衣服。

**多色款选变体图**：商品图文件名可能有多色变体（如 `101-25B31.jpg` 红 + `101-25B31_black.jpg` 黑）。**本轮先做「显式颜色参数」**——接线桥/函数接收「成片颜色」入参，用来选变体图；**缺省（无颜色入参）用主图 `<sku>.jpg`**。颜色的自动获取（从 manual 标注顺带填 / 从图库带出）**留到后续，记台账，不阻塞本轮**。

---

## 3. 保真清单精简为「第一眼大结构」（商品图参考时用）

原「八项全维度穷举清单」太长（AI 抓不住重点），精简为**第一眼能看见的 5 项**，写进封面 prompt：

1. **颜色**（精确到具体色，不准「红色」这种模糊词）
2. **款式大轮廓**（上衣/下装、领型、袖长）
3. **门襟走势**（对襟/偏襟、斜线转直这种一眼特征——本款灵魂，最重要）
4. **盘扣**（有/无）
5. **面料质感**（织造/印花，一眼区分）

**双向硬约束保留**：参考图里有的（颜色/款式/门襟）逐项保持；参考图里没有的（立领/口袋/腰带/印花）一律不加（针对 v1「无中生有」）。

**不纠结的细节**：省道、偏移幅度、盘扣数量/样式、下摆收省幅度、纹理密度——这些不进保真清单。

---

## 4. 文案：LLM 钩子生成（取代 hashtags 机械取词）

### 4.1 为什么改

hashtags 是「卖点词」（四经绞罗、版型），不是「钩子句」。机械取词产出的是准确的卖点罗列（「四经绞罗 · 版型」），但**不是吸引点击的钩子**。封面要的是「这条裤子显瘦到不敢信」这种钩子，不是「香云纱 · 垂感」这种说明书。

### 4.2 实现：新增一次 Flash 调用

新增函数 `generate_cover_copy(title, hashtags) -> tuple[主标题, 副标题]`：

- **调 Flash LLM**（不碰视觉 M4）：模型档复用 `[steps.analyze]` 的 `MiniMax-M3.1-Flash` + `reasoning_effort=low`（或新增 `[steps.cover]` 配置段，你定，但**必须是 Flash 档**）。
- **输入**：`title`（款式名）+ `hashtags`（经「品类/泛词黑名单」过滤后的卖点词）。
- **输出**：JSON `{"title": "...", "subtitle": "..."}`，解析失败 `raise CoverError`。

**品类/泛词黑名单**（过滤 hashtags 里的非卖点词，落到 `config.toml` 或代码常量，可配置；沿用 ADR-039 决策 1 的清单）：

- 品类/穿搭词：女装、男装、上衣、裤子、裙、连衣裙、半身裙、外套、卫衣、T恤、衬衫穿搭、穿搭、服饰、中式服饰、传统服饰、新中式、汉服、旗袍、马面裙、国风
- 泛词：面料、面料手感、舒适、优雅、高级、高级感、气质、百搭

**⚠️ 黑名单红线**：「显瘦」「显高」「垂感」「透气」「手工」这类是**卖点不是泛词**，**绝不能进黑名单**。黑名单只放「明确是品类/穿搭/泛泛形容词」的词。

### 4.3 钩子生成 prompt（完整模板，落地为代码常量，可调）

```
你是短视频封面文案专家。给这条卖衣服的切片写封面主标题和副标题，唯一目标是让人想点进来。

款式：{title}
核心卖点：{hashtags_joined}

要求（逐条遵守）：
1. 主标题 = 钩子（痛点/结果/数字/反差/疑问，任选其一），6~12 字，写「最有冲突感或利益点」的那一句，不是写「这是什么」。
2. 副标题 = 补一个卖点或承诺，不超过 10 字。
3. 不出现技术术语（省、制版、工艺词这类客户看不懂的词）。
4. 不标题党到与内容脱节（钩子可以夸张，但不能说内容里根本没有的东西）。
5. 不要 AI 味（「惊艳」「一眼」「高级感」这类泛词一律不用）。
6. 主副标题都严格控制在字数上限内。

只输出 JSON，不要任何解释：{"title": "...", "subtitle": "..."}
```

**⚠️ 红线（写进实现）**：
- 款号 sku **不进这个 prompt**（只传 title/hashtags，沿用数据外传红线）。
- 钩子文案生成后，同样要过 `scan_risk` 合规红线（功效宣称/绝对化/无源数字，命中即停不改写）——**这个沿用现有 `build_cover_prompt` 里的逻辑**。

---

## 5. `pick_frame` 物理量兜底退役（切片帧兜底场景）

**背景**：v1 实锤——`pick_frame` 现在的「`cover_frame=None` → 清晰度+稳定性物理量挑帧」会挑到「空人台 + 花艺」帧（画面无衣服），开拍据此虚构衣服。物理量分不清「花艺/空镜段 vs 商品段」（RES-038 §3 实测 5 信号全失效）。

**改法**：
- `pick_frame` 新增 `cover_sec: float | None = None` 参数（直接按秒抽帧；manual 档 = match 段2 填回的 `cover_sec`）。
- `cover_frame`（帧号，llm 档）与 `cover_sec`（秒，manual 档）**至少显式给一个**。
- 两个都 `None` ⇒ `raise CoverError`（报错交人工，**删掉物理量兜底分支**，不再自动挑帧）。
- 保留 `measure_frame_quality` / `select_frames` 函数本身（别的环节可能还用），只删 `pick_frame` 里调它们做封面兜底的那段。

**注意**：`cover_sec` 的来源是 match 段2 人挑候选帧后由对话层 AI 反查的秒数（已在 match prompt 定义，`match_result.json` 组记录里有 `cover_sec` 字段）。**本轮 cover 侧只读这个字段，不重复实现候选帧抽取**。

---

## 6. 改动范围（文件级，按顺序）

### 6.1 `src/liveclip/cover.py`

1. **新增 `resolve_cover_reference(sku, color=None) -> Path | None`**：查 `data/cache/feishu_img/<sku>.jpg`（有 color 时优先 `<sku>_<color>.jpg`），存在返回路径，否则 `None`。**不存在的 sku 返回 None，不报错**（走切片帧兜底）。
2. **新增 `generate_cover_copy(title, hashtags) -> tuple[str, str]`**：调 Flash LLM 生成钩子文案（§4）。
3. **改造 `cover_lines`**：从「副标题 = description 切短语 / hashtags 取前 2」改为「调 `generate_cover_copy`」；返回值仍是 `(主标题, 副标题)`。**`_split_phrases` 删除**（description 已退出封面文案链路，ADR-039 决策 3）。
4. **改造 `build_cover_prompt`**：三行 → 两行（删小字行）；新增「商品图参考 + 第一眼保真清单」的结构（当喂的是商品图时）；文案部分用钩子文案。`fabric_term`/`color_and_style` 从「手写死」改为「由商品图选择逻辑或入参提供」。
5. **改造 `pick_frame`**：物理量兜底退役 + 加 `cover_sec`（§5）。
6. **改造 `generate_cover`**：`frame` 参数语义不变（喂参考图），但调用方传入的是「商品图 or 切片帧」（§2 的优先级在**调用方/接线桥**做，不在 `generate_cover` 里做）。

### 6.2 出片接线桥（`scripts/_e2e_group42.py` 这类，或未来的正式 CLI）

封面调用链改成：

```
sku + 颜色 → resolve_cover_reference(sku, color)
  ├─ 有商品图 → 喂商品图
  └─ None → pick_frame(video, out, cover_frame=..., cover_sec=...)
→ generate_cover_copy(title, hashtags) → (主标题, 副标题)
→ build_cover_prompt(...) → prompt
→ generate_cover(reference, prompt, dest) → chat 出图
```

**本轮如果你不动出片接线桥，可以只改 `cover.py`，把接线桥的调用顺序写进报告，留后续串**。但 `cover.py` 的四个函数（resolve/钩子/cover_lines/pick_frame）必须可用、可单测。

---

## 7. 红线（改的时候别碰）

1. **不碰 `src/liveclip/match.py` 核心函数**：`match_frames`、`parse_visual_response`、`build_candidate_pages`、`frame_no_to_sec`、证据链 prompt、16格/460px。这些是 llm 档真跑验收过的。
2. **不碰测试**：单测是 04 的活。你只写实现，不写/不改 `tests/`。
3. **`cover.py` 只改五个函数**：`resolve_cover_reference`（新增）、`generate_cover_copy`（新增）、`cover_lines`、`build_cover_prompt`、`pick_frame`、`generate_cover`。`scale_cover` / `_download` / `_artifact_url` / `_session_id` / `_url_from_*` 及其余**不碰**。
4. **款号 sku 禁传**：不进 `generate_cover_copy` 的 LLM prompt（只传 title/hashtags）。
5. **不碰 match 侧**（`steps/match.py`）——候选帧抽取、`cover_sec` 填回已经在 match 侧实现好了，cover 侧只读 `match_result.json` 的 `cover_sec`/`cover_frame`。
6. **合规红线**：钩子文案过 `scan_risk`，命中即停不改写。

---

## 8. 验收标准（改完自查）

1. **画面来源解析**：`resolve_cover_reference("101-25B31")` 返回 `data/cache/feishu_img/101-25B31.jpg`；`resolve_cover_reference("101-25B31", color="black")` 返回 `.../101-25B31_black.jpg`；`resolve_cover_reference("不存在的sku")` 返回 `None`（不报错）。
2. **钩子文案**：`generate_cover_copy("四经绞罗小衫，版型合体还有省", ["四经绞罗","版型","省","女装"])` → 返回 `(主标题, 副标题)`，主标题是钩子（不是「四经绞罗·版型」这种罗列），无技术术语、无 AI 味、无标题党脱节；**LLM prompt 里无 sku**。
3. **cover_lines 改造**：不再从 description 切短语（`_split_phrases` 已删）；返回 `(主标题, 副标题)` 二元组。
4. **build_cover_prompt 两行**：模板里无「第三行（小字）」，无 `tagline` 校验；商品图参考时模板含「第一眼保真清单 5 项 + 双向约束」。
5. **pick_frame 兜底退役**：`pick_frame(video, out, cover_sec=25.0)` 抽第 25s 帧；`pick_frame(video, out)`（两参都 None）`raise CoverError`，不再物理量兜底。
6. **不碰 match 侧**：`git diff --stat` 里 `steps/match.py` 零改动；`match.py` 核心函数零改动。

---

## 9. 交付

- 实现落在 `src/liveclip/cover.py`（五个函数）+ 出片接线桥（可选，本轮不强求）。
- `config.toml`：新增 `[steps.cover]` 段（模型档 Flash + 钩子生成参数），或复用 `[steps.analyze]` 档（你定，说明理由）。
- 钩子生成 prompt 落为代码常量（`COVER_COPY_PROMPT` 之类），方便后续调。
- commit 到 `release/V2.0`（feature 侧），message 语义化（如 `feat(cover): 商品图参考 + 第一眼保真清单 + LLM 钩子文案，物理量兜底退役`）。
- 完成后把「改动清单 + 验收结果 + 遗留问题」整理成报告交回来。
