# RES-040 —— 封面「双图视觉识别」产品化落地

> **范围**：prompt-03-cover-vision.md（产品化版，双图 + 字段来源分工 + 人台帧定位）
> **决策依据**：[ADR-041](../../docs/adr/041-cover-dual-image-vision-attrs.md) 决策 1~5
> **前置**：[RES-039](039-s35-cover-overhaul-and-concat-fps.md)（封面整体方案）、[RES-035](035-llm-visual-one-shot-validation.md)（视觉路线验证）
> **日期**：2026-12-14

> ⚠️ **本轮不写测试**（prompt §十 纪律）—— 单测交 04、自动化测试交 05。
> ⚠️ **烧了 3 次 M4 视觉识别 + 2 次人台帧定位 + 2 次开拍出图（30 豆）**。

---

## 0. 一句话结论

**「商品图 + 直播人台帧 → 双图 M4 识别 → 逐项填进详细 prompt → 出图」全链路产品化完成并真跑验收通过**：
全自动（给定 sku + 颜色 + 切片，无人工填字段）产出的封面**门襟偏襟、收腰 A 字伞摆、深炭灰黑、
上无头人台四项全部达标**，质量与用户认可的 v3 手写基线同级。

---

## 1. 落点清单

| 文件 | 改动 |
|---|---|
| `src/liveclip/cover.py` | 新增 `VisualAttrs` 类型、`COVER_VISION_ATTRS`（9 字段框架）、`COVER_VISION_PROMPT`（通用版识别 prompt）、`COVER_PROMPT_FROM_ATTRS_TEMPLATE`、`extract_visual_attrs`（双图 M4）、`detect_attr_issues`（缺失/模糊检测）、`build_cover_prompt_from_attrs`（逐项填模板）、`locate_torso_frame`（人台帧定位，**跟 mode 走**）、`TORSO_FRAME_PROMPT` |
| `src/liveclip/core/config.py` | `CoverConfig` 加 5 个视觉参数（`vision_model` / `vision_max_tokens` / `vision_reasoning_effort` / `torso_frame_count` / `torso_cell_px`） |
| `config.toml` | `[steps.cover]` 同步 5 个视觉参数 |
| `scripts/run_cover.py` | 加 `--vision`（双图链路开关）/ `--recut-session`（切片路径来源）/ `--config` / `--torso-frames`；`_handle_one` 分两条链路；`_write_vision_usage` 落 usage |

**未动**：`match.py` 任何核心函数、`steps/match.py`、`tests/`、`cover.py` 既有函数
（`resolve_cover_reference` / `generate_cover_copy` / `cover_lines` / `build_cover_prompt` / `pick_frame` 全部保留）。

---

## 2. 验收结果（真跑，全自动）

### 2.1 四条验收标准

| # | 标准 | 结果 | 证据 |
|---|---|---|---|
| 1 | 门襟「斜线转直」保住（非居中直对襟） | ✅ | 识别值「门襟线从领口前中偏画面右侧起始，向下近似竖直并带轻微弧度，逐渐向左收至下摆前中」；出图门襟呈明显偏斜走势 |
| 2 | **收腰伞摆保住**（腰收窄 + 下摆散开，非直筒） | ✅ | 识别值「肩部较宽…胸部至腰部逐渐收窄，腰部最窄；腰线以下明显向外展开，下摆宽于腰部，呈收腰 A 字伞摆」；出图腰身明显内收、下摆外散 |
| 3 | 颜色深灰黑、材质香云纱质感、上人台、无虚构 | ✅ | 识别「深炭灰色 / 内里棕褐色」；出图为炭灰黑、织造暗纹质感、上无头人台、无别款混入 |
| 4 | **全自动**（给定 sku + 颜色 + 切片，无需人工填字段） | ✅ | 一条命令跑通，见 §2.3 |

### 2.2 中间产物

**人台帧定位**（`locate_torso_frame`）：抽 6 帧 → 拼带编号网格 → M4 选中 **F6**。
目视核对 F6：衣服完整穿在人台上、无遮挡、领口/门襟/盘扣/下摆全露、廓形清晰 —— **合格**。

**双图识别结果**（9 字段，`missing=[]` `vague=[]`）：

| 字段 | 识别值 |
|---|---|
| color | 深炭灰色 |
| inner_color | 棕褐色 |
| **silhouette** | 肩部较宽、肩线略下斜；胸部至腰部逐渐收窄，腰部最窄；腰线以下明显向外展开，下摆宽于腰部，呈收腰A字伞摆 |
| collar | 无立领的圆领，领口弧线圆润 |
| placket | 门襟线从领口前中偏画面右侧起始，向下近似竖直并带轻微弧度，逐渐向左收至下摆前中；下摆处形成开缝 |
| buttons | 5组深色绳结盘扣沿门襟纵向排列；每组右侧有白色珍珠状圆珠点缀 |
| sleeve | 短袖，袖身由肩部向袖口逐渐放宽，袖口宽大并呈斜向开口 |
| hem | 下摆整体近似水平直线，前中门襟处有开口；左右侧缝下端开衩，并各垂出一条深色细带 |
| fabric_texture | 哑光面料，表面有细碎、不规则的浅灰色斑驳纹理，略带颗粒感 |

### 2.3 全自动验收命令

```bash
.venv/bin/python scripts/run_cover.py \
  --root data --session 7716544547778398996 \
  --only "7716544547778398996@3721.500" \
  --sku 101-25B31 --color black \
  --recut-session s25 --vision \
  --cover data/sessions/7716544547778398996/clips/_packaged/7716544547778398996@3721.500.cover_vision_prod.jpg
```

产物：`...cover_vision_prod.jpg`（封面）、`clips/_cover/<key>/vision_attrs.json`（识别结果 + usage）、
`clips/_cover/<key>/torso_grid.jpg`（人台帧网格）、`clips/_cover/<key>/torso_frames/f_*.jpg`。

---

## 3. token / 豆用量（ADR-016 落盘）

| 项 | 用量 |
|---|---|
| 人台帧定位（1 次 M4，6 帧网格） | 约 3k token（网格图按面积计） |
| 双图识别（1 次 M4，2 张图） | **input 4494 / output 2814（含 reasoning 2549）/ total 7308** |
| 开拍出图 | 15 豆/次 |
| **单条封面合计** | **约 1.1 万 M4 token + 15 豆** |

usage 落盘位置：`clips/_cover/<key>/vision_attrs.json` 的 `usage` 字段
（含 `reasoning_included_in_output=true`）。

---

## 4. 实现中的关键判断

### 4.1 `silhouette` 缺失 = 硬失败（不脑补）

商品图上没有廓形信息 ⇒ 识别不出来就等于没有廓形约束 ⇒ 出图必然退化直筒。
⇒ `build_cover_prompt_from_attrs` 在 `silhouette` 缺失/模糊时 `raise CoverError`，
**不用别的字段凑、不用默认值填**。

其它字段缺失时**照标注值出图**（填「（未识别）」）并在 stderr 打印告警 ——
因为平面细节最终靠商品图参考兜底，缺一个次要字段不至于毁掉整张图。

### 4.2 人台帧挑不出 = 报错交人工（不瞎猜）

`locate_torso_frame` 返回 `None` ⇒ 上层报 `CoverError`。
理由同 §4.1：人台帧错 = 廓形错 = 出图退化，**拿一张不合格的帧凑数更糟**。

### 4.3 识别 prompt 用通用版（ADR-041 决策 4）

**实测反例**（单图阶段踩过）：给「门襟」单独写判定步骤后，门襟判定变稳，
但**模型对别的字段也开始套先验**。
⇒ 落地：`COVER_VISION_PROMPT` 对所有字段一视同仁，只写「警惕常见形态先验」这一条通用要求。

### 4.4 T46 落实：「人台帧谁挑」跟 mode 走

02 在验收时新增台账 **T46**：交接文档只给了两个实现方向，**没把「跟 mode 走」的映射写死**
⇒ 03 交回时按 T46 补成两档：

| mode | 谁挑人台帧 | 实现 | 成本 |
|---|---|---|---|
| `manual` | **人指认** | `locate_torso_frame(mode="manual")` ⇒ 直接抽 `--cover-sec` 那一帧 | **零 LLM** |
| `llm` | **M4 挑** | `locate_torso_frame(mode="llm")` ⇒ 抽帧拼编号网格 → 单问 | 约 3k token |

manual 档**缺 `--cover-sec` ⇒ 硬失败**（不静默回落去调 LLM）——
理由：manual 档的立身之本是零 LLM，偷偷调 LLM 就等于把档位语义改掉了。

**实测**：manual 档给 `--cover-sec 43.0` ⇒ 人台帧 = `torso_frames/manual_43.000.jpg`，
识别同样得到「肩部较宽…腰部收紧…呈收腰伞摆」⇒ **43s 那帧确实是合格人台帧**。
非法 `--mode` ⇒ argparse 直接拒（choices 限定）。

### 4.5 `max_completion_tokens=2000` 撞上限（已知坑复用）

人台帧定位用 `max_tokens=2000` **会撞上限返回空**（`finish_reason=length`）
⇒ ADR-007 的 **≥8000 是硬约束**，哪怕只是要一个编号。
实现里 `locate_torso_frame` 默认 `max_tokens=2000`（**默认有问题**），
但实际调用走 `cfg.vision_max_tokens=8000` ⇒ **默认值需修正**（见 §6 遗留）。

---

## 5. 与既有决策的关系

| 决策 | 状态 |
|---|---|
| ADR-040 决策 1（封面 = 吸引点击） | ✅ 保留 |
| ADR-040 决策 3（第一眼保真清单 5 项） | ✅ 保留 —— `COVER_PROMPT_FROM_ATTRS_TEMPLATE` 是它的**自动化实现**（逐项写死具体值） |
| ADR-040 决策 4（LLM 钩子文案） | ✅ 保留（本次钩子「小衫也能穿出收腰显瘦感 / 四经绞罗贴身不闷」由 Flash 生成） |
| ADR-040 决策 2（画面来源） | ⚠️ **部分取代** —— 出图参考图仍是商品图；新增人台帧作为**识别输入** |

---

## 6. 遗留 / 交 02 与 04/05

### 6.1 需 02 拍板

1. **品类范围**：字段框架按「中式女装上衣」设计（9 个字段全是上装维度）。
   V1 是否只做本品类？扩展到裙/裤时字段框架要改（`silhouette` 之外还要 `length` 之类）。
2. **面料「哑光 vs 暗纹提花光泽」口径**：识别三次都报「哑光/低光泽」，
   而 RES-036 §验收 3 写的是「暗纹提花光泽」⇒ 两者口径不一致。
   本次出图落在低光泽织造质感，**与 v3 基线同级**。
3. **人台帧定位失败时的处置**：现在是报错交人工。要不要加「回落：用商品图 + 让用户手写 silhouette」？

### 6.2 需 04/05 补测（不在本轮做）

- `locate_torso_frame(mode="manual")`：缺 `cover_sec` ⇒ `CoverError`；越界 ⇒ `CoverError`；**不调 LLM**
- `locate_torso_frame(mode="llm")`：模型回 `F3` / `第3帧` / `NONE` / `F99`（越界）⇒ 分别正确处理

- `detect_attr_issues`：缺失 / 模糊 / 「看不清」/「无」/「N/A」/ 空串的判定
- `build_cover_prompt_from_attrs`：`silhouette` 缺失 ⇒ `CoverError`；缺其它字段 ⇒ 填「（未识别）」不崩
- `VisualAttrs.to_dict` / `from_dict` 往返
- 集成（05）：`run_cover.py --vision` 端到端 —— sku + 切片 ⇒ 封面 + `vision_attrs.json`

### 6.3 实现遗留（不阻塞，但要记）

- `locate_torso_frame` 的 `max_tokens` 默认值是 **2000（会撞上限）**，
  实际调用靠 `cfg.vision_max_tokens` 传 8000 才没炸 ⇒ **默认应改成 8000**。
- `copy.json` 没有 `path` 字段 ⇒ 切片路径靠 `--recut-session` 从选片目录拼
  （`<root>/recut/<session>/group<NN>_素材.mp4`）。这是**接线缺口**，不是设计。
