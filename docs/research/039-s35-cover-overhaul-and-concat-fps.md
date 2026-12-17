# RES-039 —— 封面整体方案落地 + match 两段式补 cover_sec + concat 帧率规范化

> **范围**：`prompt-03-phase2-match-mode.md`（第五轮）+ `prompt-03-cover.md`（封面独立交接）
> **决策依据**：[ADR-040](../../docs/adr/040-cover-product-image-first-eye-fidelity-hook.md)（封面整体方案）
> + [ADR-039](../../docs/adr/039-cover-copy-source-hashtags.md)（文案，决策 1 被 040 演进）
> + [ADR-038](../../docs/adr/038-llm-visual-one-shot.md) 决策 6（三次修订）
> **前置**：[RES-038](038-s34-manual-interactive-labeling.md)（manual 两段式交互标注）
> **日期**：2026-12-14

> ⚠️ **本轮不写测试**（两份 prompt 的红线）—— 单测交 04、自动化测试交 05。
> ⚠️ **本轮不真出封面图**（15 豆/次）—— 只验到「参考图解析 + 文案 + 提示词」层。
> ⚠️ **llm 档真跑复验仍欠额度** —— 留待恢复后补。

---

## 0. 一句话结论

**三个独立改动全部落地并验收**：
① **match 段1 候选帧 1 张 → N 张**（等间隔覆盖全片）+ 段2 `--apply-labels` 支持**对象形态**填回 `cover_sec`；
② **concat 加 `fps=30`** ⇒ 源 29.59fps VFR → 产物 **30fps CFR**（smartedit `indeterminate` 的根因修复）；
③ **cover.py 四个函数改造**：商品图参考（首选）+ 切片帧兜底、**物理量兜底退役**、**两行提示词 + 第一眼保真清单**、**LLM 钩子文案生成**（真跑 Flash 产出真钩子）。

---

## 1. 改动清单

### 1.1 match 侧（`steps/match.py` + `run_step.py`）

| 改动 | 说明 |
|---|---|
| `_pick_representative_frame` → `_sample_candidate_frames` | **等间隔抽 N 张**候选帧（覆盖全片、**不做质量判断**）。N = `DEFAULT_CANDIDATE_FRAMES = 6`，`run_step.py --candidate-frames` 可调 |
| 清单结构 | `[{group_id, final_score, frame}]` → **`[{group_id, final_score, frames: [...]}]`** |
| `parse_labels` | 返回值 `dict[int, str]` → **`dict[int, LabelInput]`**；值支持**字符串**（只款号）或**对象**（`{"sku": ..., "cover_sec": 25.0}`）两种形态 |
| `LabelInput`（新增 dataclass） | `sku: str` + `cover_sec: float \| None` |
| `_to_manual_record` | 加 `cover_sec` 参数 ⇒ 组记录落 `cover_sec`（manual 档的封面帧契约，与 llm 档的 `cover_frame` 不冲突） |
| `run()` / `_run_manual()` | 加 `labels` / `frame_count` 参数 |

### 1.2 concat 侧（`concat.py`）

**一行改动**（红线 5：只改 `-vf` 一处）：

```diff
-"scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
+"fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
```

`reencode=False`（`-c copy`）分支**不改** —— 流复制不该动帧率。

### 1.3 cover 侧（`cover.py`）

| 函数 | 改动 |
|---|---|
| `resolve_cover_reference`（**新增**） | 查 `<gallery>/<sku>.jpg`（有 `color` 时优先 `<sku>_<color>.jpg`）；**不存在的 sku 返回 None 不报错** |
| `generate_cover_copy`（**新增**） | 调 **Flash**（`MiniMax-M3.1-Flash` + `effort=low`）生成钩子；输入 title + **过滤黑名单后**的 hashtags；输出 JSON `{"title","subtitle"}`；解析失败/合规命中 ⇒ `CoverError` |
| `COVER_COPY_PROMPT`（**新增常量**） | 钩子生成 prompt 全文（可调） |
| `COVER_BLACKLIST_TERMS`（**新增常量**） | 品类/穿搭词 + 泛词黑名单（**整词匹配**，不误杀「省」） |
| `cover_lines` | 三元组 → **二元组**；不再从 description 切短语；改调 `generate_cover_copy` |
| `_split_phrases` + `_PHRASE_SEPARATORS` + `_LEADING_CONNECTIVES` | **删除**（description 已退出封面链路，ADR-039 决策 3） |
| `build_cover_prompt` | 三行 → **两行**（删小字行）；新增 `product_reference` 参数 ⇒ True 时加「第一眼保真清单 5 项 + 双向约束」 |
| `pick_frame` | 加 `cover_sec` 参数；**物理量兜底删除** —— 两参皆 None ⇒ `CoverError`；帧/秒越界 ⇒ `CoverError` |
| `cover.py` 头部 | 删 `from liveclip.frames import measure_frame_quality, select_frames`（**函数本身保留**，别的环节可能还用） |

### 1.4 配置与接线桥

| 文件 | 改动 |
|---|---|
| `core/config.py` | 新增 `CoverConfig`（model=Flash / max_tokens=4000 / effort=low / gallery_dir） |
| `config.toml` | 新增 `[steps.cover]` 段 |
| `scripts/run_cover.py` | 加 `--sku` / `--color` / `--cover-sec`；**参考图优先级**（商品图 → 切片帧）；`cover_lines` 新签名；**删 `dense.json` 依赖**（2.0 已无此文件）⇒ 改读 `copy.json` |

**未动**：`match.py` 的任何核心函数（`match_frames`·`parse_visual_response`·`parse_match_response`·
`build_candidate_pages`·`build_frame_grid`·`_as_bool`·`frame_no_to_sec`·证据链 prompt·16 格/460px 常量）/
`cover.py` 的 `scale_cover`·`_download`·`_artifact_url`·`_session_id`·`_url_from_*` / `tests/`。

---

## 2. 验收结果

### 2.1 match 段1（候选帧 N 张，零 LLM）✅

```bash
.venv/bin/python scripts/run_step.py match --root data --session s25 --only-styles 42,22,18
```

| 验收项 | 结果 |
|---|---|
| `manual_pending.json` 生成 | ✅ 每组 **6 张**候选帧（`frames` 列表） |
| 帧文件实际落盘 | ✅ `group{18,22,42}_c00..c05.jpg` 共 18 张 |
| `match_result.json` 全 `manual_pending` | ✅ |
| `cover_frame` / `cover_sec` 全 null | ✅ |
| 零 LLM | ✅ `usage_total` 全 0 |

### 2.2 match 段2（`cover_sec` 填回，零 LLM）✅

```bash
--apply-labels '{"42":{"sku":"101-25B31","cover_sec":43.0},"22":"101-25C10","18":{"sku":"101-25C10","cover_sec":17.0}}'
```

| 组 | assignment | cover_frame | cover_sec |
|---|---|---|---|
| 42 | `confirmed` / `101-25B31` | `null` | **43.0** ✅ |
| 22 | `confirmed` / `101-25C10` | `null` | `null` ✅（字符串形态不管封面帧） |
| 18 | `confirmed` / `101-25C10` | `null` | **17.0** ✅ |

- 同款去重仍正确 ✅ `kept=[22, 42]`、`dropped=[18]`
- `labels_source = "interactive"` ✅、零 token ✅

### 2.3 concat 帧率 ✅

| 项 | 值 |
|---|---|
| 源片段（VFR） | **29.59 fps** |
| 源组素材 | **29.09 fps** |
| `concat_videos(reencode=True)` 产物 | **30 fps** ✅ 标准 CFR |

⇒ smartedit 只认标准帧率的假设成立（1.0 成功素材是 30fps）。

### 2.4 cover 四项验收 ✅

| 验收项 | 结果 |
|---|---|
| `resolve_cover_reference("101-25B31")` | ✅ `data/cache/feishu_img/101-25B31.jpg` |
| `resolve_cover_reference("101-25B31", color="black")` | ✅ `.../101-25B31_black.jpg` |
| `resolve_cover_reference("不存在的sku")` | ✅ 返回 `None`（不报错） |
| 黑名单过滤 | ✅ `[四经绞罗, 版型, 省, 女装]` → `[四经绞罗, 版型, 省]`（「省」**没被误杀**） |
| 钩子文案（**真跑 Flash**） | ✅ 见下 |
| `cover_lines` 不再切 description | ✅ `_split_phrases` 已删 |
| `build_cover_prompt` 两行 | ✅ 模板无「第三行（小字）」 |
| 商品图模式含保真清单 | ✅ 含「【参考图 —— 唯一标准】」5 项 + 双向约束 |
| 切片帧模式无保真清单 | ✅ |
| `pick_frame(video, out, cover_sec=25.0)` | ✅ 抽出 25s 帧 |
| `pick_frame(video, out)`（两参皆 None） | ✅ `raise CoverError`（**物理量兜底已退役**） |
| 帧秒越界 | ✅ `raise CoverError` |
| **LLM prompt 里无 sku** | ✅ `COVER_COPY_PROMPT` 不含「sku」/「款号」 |

**钩子文案真跑样本**（同一输入跑 3 次，验证不是「卖点罗列」）：

| # | 主标题 | 副标题 |
|---|---|---|
| 1 | 小衫合身，上身不显臃肿 | 有型不紧绷，活动更自在 |
| 2 | 小衫合身反而更显瘦 | 四经绞罗，贴身有型 |
| 3 | 小衫贴身也显腰线 | 细罗面料，贴身不紧绷 |

其它样本：「香云纱一穿，垂得不像话 / 垂感好，裤型更利落」「手做盘扣到底有多费功夫 / 每颗盘扣都藏着细节」。

⇒ 产出是**钩子**（痛点/结果/反差/疑问），不是「四经绞罗 · 版型」那种卖点罗列 ✅；
字数合规（主 6~12 / 副 ≤10）、无技术术语、无 AI 味。

### 2.5 cover 接线桥 dry-run ✅

```bash
.venv/bin/python scripts/run_cover.py --root data --session 7716544547778398996 \
  --only "7716544547778398996@3721.500" --sku 101-25B31 --color black --dry-run
```

⇒ 参考图走**商品图**路径（`101-25B31_black.jpg`）+ 提示词含保真清单 + 两行钩子文案，**未调开拍、未扣豆**。

---

## 3. ⚠️ 实测发现与风险

### 3.1 钩子偶发「反向表述」

第 1 次跑 group42 时主标题是「**小衫一穿就显胖？**」—— 内容是显瘦，钩子反着说。
同输入连跑 3 次后未复现 ⇒ **偶发**，属 ADR-040「最可能错的地方 #3」（钩子与内容脱节）。
⚠️ **未加自动校验** —— 判断「钩子是否与内容脱节」需要语义理解，不是关键词能判的；
当前靠**人看**（人工标注环节本来就要人看画面）。

### 3.2 `run_cover.py` 的 `dense.json` 依赖已失效（顺手修）

2.0 里 `dense.json` 已被 `backfill_session_segments.py` 明确定义为「不读旧版文件」，
`run_cover.py` 却还在读它 ⇒ 跑起来直接硬失败。**本轮改成读 `copy.json`**（唯一数据源）。

### 3.3 封面颜色仍靠人传

`resolve_cover_reference(sku, color)` 的 `color` 是**显式入参**。
颜色自动获取（从 manual 标注顺带填 / 从图库带出）**留后续**（ADR-040 代价 3）。
⚠️ **选错颜色就错**（ADR-040 最可能错的地方 #1）—— 当前靠 `--color` 显式传。

---

## 4. 落盘契约

### `--apply-labels` 两种值形态

```jsonc
// 形态 A：只给款号
{"42": "101-25B31"}

// 形态 B：款号 + 人工挑定的封面帧秒数
{"42": {"sku": "101-25B31", "cover_sec": 43.0}}
```

键兼容 `"42"` 与 `"group42"`。**款号是禁传字段** —— 只进本地 JSON，不进任何 LLM prompt。

### `match_result.json` 组记录

| 字段 | manual 段1 | manual 段2 | llm 档 |
|---|---|---|---|
| `assignment.status` | `manual_pending` | `confirmed` | `confirmed` / `needs_confirm` / `out_of_library` |
| `cover_frame` | `null` | `null` | **帧号**（LLM 选帧） |
| `cover_sec` | `null` | **秒数**（人挑候选帧反查） | `null` |

---

## 5. 交 04 / 05 的补测清单（不在本轮做）

- `_sample_candidate_frames`：抽 N 张、**等间隔覆盖全片**、不做质量判断；`count<=0` ⇒ 空列表；抽帧失败不抛异常。
- 清单结构：`frames` 是**列表**（不再是单个 `frame`）；**不含款号字段**。
- `parse_labels`：字符串 / 对象两种形态；键兼容 `42`/`"group42"`；非法 JSON / 非对象 / 非字符串 / 对象缺 sku / `cover_sec` 非数字 / 负数 ⇒ 全部 `HardFailure`。
- `_to_manual_record`：`cover_sec` 正确落盘；`cover_frame` 恒 `None`（manual 档）。
- `concat_videos(reencode=True)`：产物 **fps=30.0**；`reencode=False` 分支 `-vf` **不含** `fps=`。
- `resolve_cover_reference`：有图 / 无图 / 带 color 变体 / color 变体不存在时回落主图。
- `generate_cover_copy`：prompt **不含 sku**；JSON 解析失败 ⇒ `CoverError`；`scan_risk` 命中 ⇒ `CoverError`；`**\`\`\`json` 包裹能解析。
- `_filter_blacklist`：**整词匹配**，「省」「显瘦」「垂感」「透气」「手工」**不得**被误杀。
- `build_cover_prompt`：`product_reference=True/False` 两种模式的保真清单有无；模板无「第三行」。
- `pick_frame`：`cover_sec` / `cover_frame` 两条路径；两参皆 None ⇒ `CoverError`；越界 ⇒ `CoverError`。
- 集成（05）：match 段1 → 读清单 → 段2 填 `cover_sec` → cover 侧读 `cover_sec` 抽帧 → 提示词 → 出图全链路。

---

## 6. 遗留问题

1. **llm 档真跑复验仍欠额度** —— 恢复后跑
   `run_step.py match --root data --session s25 --only-styles 42,22,18`（需把 `config.toml` 的 `mode` 临时切回 `"llm"`），
   核对 42→`101-25B31`、22/18→同款 `101-25C10`，且日志无第二次抽帧。
2. **封面真出图未做**（15 豆/次）—— 本轮只验到提示词层。真跑需在 `run_cover.py` 里给 `--sku` / `--color` / `--cover-sec`。
3. **封面颜色自动获取留后续**（ADR-040 代价 3）。
4. ~~**钩子「反向表述」无自动拦截**（§3.1）~~ ✅ **已关闭（用户 12-14 定）**：「上传后我总是要看下的」⇒ 靠人看，不处理。
5. **`match_result.json` 无 `fabric_term` / `color_and_style`** —— 封面 prompt 的「视频内容」段仍要靠入参
   （`run_cover.py` 从 `copy_item` 读，2.0 的 `copy.json` 里没这两个字段 ⇒ 实际会落到「服装 / 细节可见」兜底）。
   ⇒ **封面 prompt 的颜色/款式描述目前是空的**，这是 v1「虚构衣服」的放大因素
   （CHANGELOG 里 02 已记「2.0 产物仍无 fabric_term/color_and_style」）。
   **建议下一轮把 `fabric_term` / `color_and_style` 补进 match 侧的落盘**，让封面侧能读到真实颜色。
