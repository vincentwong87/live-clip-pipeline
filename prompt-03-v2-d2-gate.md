# Prompt：2.0 D-2 落地 —— AI 质检自动放行 + match 默认档 llm + cover_sec 时间轴修复（交 03，执行类，用 Flash 模型）

## 背景（已定案，无需重查）

2.0 主链路（任务一~八）已全部闭环并 commit（`b4e6c9a` / `d1ed467` / `8ff2787` / `9868a98`），**勿重做**。本轮做 D-2「人工关口 ≤2」的落地 + 任务八真跑暴露的 1 个遗留修复。02 已完成 review 并拍板（详见 `docs/research/048-recut-line-orchestration.md` §8.8 遗留 + 本 prompt），**本 prompt 是施工图，你按图执行，不重新决策**。

已拍板结论（不要再来问为什么）：
- **match 生产默认档 = llm**（用户 2026-12-16 定「2.0 就是引入 LLM 充分利用其能力」，D-2 硬啃 ≤2 靠 llm 档 match 自动匹配款号削「匹配失败补款号」关）。manual 档降为「匹配失败/需人复核时的兜底」。
- **AI 质检自动放行判据 = 机械全过 + verdict=放行**（用户 2026-12-16 定，方案 1）：
  - 机械层：无故障（`verdict≠❌故障`）、无孤组（`verdict≠❌孤组`）、款号非空（match 匹配成功）、封面/字幕生成成功（术语 100% 已由 A-4 文字校验「错即拦」前置保证）；
  - 主观层：质检清单 `verdict = ✅自动放行`；
  - 全过 → **自动放行**（跳过「上传点发布」关口人工确认）；否则停在关口交人。
- **`cover_sec` 时间轴基准 = 精剪成片**（cover 抽帧对象就是成片，唯一自洽）。match 阶段（trim15 前）算的 `cover_frame` 是「粗剪素材」时间轴上的死字段 → 退役。

## 文件范围（白名单：只碰这些，清单外别找；按任务精准读，不全读）

> **这个清单是「边界」，不是「读书单」**：① **清单外一律不碰**——别漫无目的翻代码库/文档目录，任务就圈定在这几个文件里；② **清单内也不是全读**——做哪个任务，就只 grep 定位那个任务对应文件的那几行，`Read` 带 `offset/limit` 只读关键段，读完一个任务再进下一个；③ **别一次打开所有文件**。表里「定位」列就是锚点。

| 任务 | 文件 | 定位（grep 关键词 / 行号） | 读它干嘛 |
|---|---|---|---|
| A match 默认档 | `config.toml` | `[steps.match]` / `mode` | 默认值 `manual`→`llm` |
| A | `scripts/run_batch.py` | `GATE_MATCH_LABEL` / `_build_steps` | llm 档 match 编排（无款号标注关口） |
| A | `docs/adr/044-*.md` | `决策 3` / `supersede` | 决策 3 已 supersede（默认 llm，权威口径） |
| B AI 质检 | `scripts/run_batch.py` | `GATE_PUBLISH` / `_stop_at_gate`（L904）/ `_build_steps` | 「上传点发布」关口改条件关口 |
| B | `scripts/run_upload_prepare.py` | `待发布` / `清单` / `report` | 待发布清单落点，加放行标记 |
| B | `scripts/run_recut_candidates.py` | `verdict` / `✅ 自动放行` / `⚠️ 需人看` | 质检清单 verdict 语义（只读，不改） |
| B | `src/liveclip/steps/scoring.py` | `verdict` / `entry.get` | verdict 透传逻辑（只读） |
| B | `src/liveclip/steps/match.py` | `assignment` / `sku` / `no_match` | 款号非空判据来源 |
| B | `docs/standards/007-*.md` / `docs/adr/015-*.md` | `放行权在人` / `放行` | 放行条件定义权在人（红线） |
| D cover_sec | `src/liveclip/steps/match.py` | `cover_sec` / `cover_frame`（L74/L492 附近） | cover_frame 死字段退役 |
| D | `src/liveclip/cover.py` | `locate_torso_frame`（L1100）/ `pick_frame`（L1374） | cover 抽帧时间轴 = 成片 |
| D | `scripts/run_batch.py` | `resume-from` / `match.mode` | resume 校验 mode 一致 |
| D | `docs/adr/044-*.md` | `决策 4` / `cover` | 关口设计 + cover 定位口径 |
| 端到端验证 | `docs/research/048-*.md` | §8.8 / §8.9 | 验收口径 + 上轮踩坑细节 |

---

## 任务九A：match 生产默认档 manual → llm

**改法**：
1. `config.toml` `[steps.match].mode` 默认值 `"manual"` → `"llm"`。
2. 确认 llm 档编排行为（ADR-044 决策 4）：match 一次跑完（M4 自动判款号 + 出 `video_description` + `cover_frame`），**无「款号标注」关口**（`GATE_MATCH_LABEL` 只在 manual 档触发）。若发现 llm 档仍误触发款号标注关口，一并修掉。
3. manual 档代码保留不动（兜底路径），只是不再是默认值。

## 任务九B：AI 质检 role —— 「上传点发布」关口改条件关口

**现状**：质检清单 verdict 已是四档（`❌故障` / `❌孤组` / `⚠️需人看` / `✅自动放行`），但「只分档、不自动放行」；编排层 `GATE_PUBLISH`（上传点发布）对**所有成片**都停下等人工确认。

**目标**：把 `GATE_PUBLISH` 从「无条件停」改成「条件关口」——**只有 `⚠️需人看`（或机械层不过）的成片才停**，`✅自动放行` 且机械全过的直接过。

**放行判据**（默认值，**必须配置化到 config.toml，不硬编码**，方便用户后续改放行条件）：
- 机械层（全过）：
  1. `verdict ∉ {❌故障, ❌孤组}`（质检清单）；
  2. 款号非空（match `assignment` 有 `sku` 且非 `no_match`）；
  3. 封面/字幕生成成功（cover 产物存在、无 `CoverError`；术语 100% 已由 A-4「错即拦」前置保证，无需重复判）。
- 主观层：`verdict = ✅自动放行`。
- 全过 → 自动放行；任一不过 → 停 `GATE_PUBLISH` 交人。

**落地建议**（实现细节你定，但语义对齐）：
1. 放行判定放在 `upload_prepare`（cover 之后），此时款号/封面/字幕都就绪；输入 = 质检清单 verdict + match_result + cover 产物。
2. 待发布清单每条成片带 `release` 标记（`auto` / `manual`），落盘供人核对。
3. `_stop_at_gate(GATE_PUBLISH)` 改为：清单里**有 `manual` 条目 → 停**（列出需人看的，自动放行的标「已自动放行」）；**全 `auto` → 不停**（打印「全部自动放行」继续）。
4. 放行判据读 config（新增 `[steps.gate]` 或等价段），默认值 = 上面那套，用户可改。

## 任务九C：cover_sec 时间轴基准修复 + resume mode 校验

**根因**（任务八 §8.8 踩坑）：match（llm 档）在 trim15 **之前**算的 `cover_frame` 基于「粗剪素材」时间轴，而 cover 在 trim15 **之后**抽帧对象是「精剪成片」，两者时长不同（素材 57.98s vs 成片 44.33s）。resume 时 `match_result.mode` 与 cover `--mode` 不一致，导致 cover 用「素材帧号换算的秒数」在「成片」上抽帧 → 抽到另一件衣服（张冠李戴）。

**改法（三条对齐）**：
1. **定位信息统一定义在「精剪成片」时间轴**：manual 档 `cover_sec` = 人在成片上挑的秒数（本就是 manual 档契约，段 2 填回）；llm 档 cover 已在成片上重新抽帧网格让 M4 挑（`locate_torso_frame` llm 档本就忽略 `cover_sec`），天然正确。
2. **match 的 `cover_frame` 字段退役**（llm 档 cover 不用它、manual 档用人的 `cover_sec` 不用它）：要么不再写入，要么保留但明确标注「仅记录、不参与 cover 抽帧」。选哪个你定，但**不能让任何路径把它换算成秒数去 cover 抽帧**。
3. **resume 校验 mode 一致**：`run_batch` 带 `--resume-from cover`（或 match）续跑时，校验 `match_result.json` 的 mode 与当前 `config.toml` 的 match.mode / cover `--mode` 一致；不一致 → **报错交人**（不静默用错时间轴的数据）。

## 任务九D：端到端 llm 档验证 + 自动匹配率实测（硬交付，不可省）

任务九A/B/C 全部完成后，`match.mode = llm` 端到端真跑一轮，验收：

1. 🔑 **llm 档 match 自动匹配率**：本场候选组里，M4 自动匹配款号成功几组、失败几组（这是 D-2「能削掉补款关」假设的**第一验证点**，之前从未实测）；
2. 🔑 **GATE_PUBLISH 条件关口生效**：`✅自动放行` + 机械全过的成片不停（打印自动放行）、`⚠️需人看` 的停；对照质检清单 verdict 数清点；
3. **cover_sec 修复后抽帧正确**：不再出现「抽到另一件衣服」的张冠李戴（对照 §8.8 踩坑那组）；
4. 关口 2（`upload_prepare`）到达、退出码 0。

命令（resume 点你权衡，建议从 match 起跑省额度）：
`uv run python scripts/run_batch.py --root data --session 7716544547778398996 --account local-test --submit --max-items 5 --resume-from match`

## 红线

1. **不绕过编排层**；报错查根因，不重跑糊弄。
2. **放行条件定义权在人（红线 5）**：放行判据用本 prompt 已定的默认值，但**必须配置化**（config 读、不硬编码），用户后续可改。**不得擅自改放行判据本身**。
3. **不碰测试**（单测交 04）。
4. **不自己改 ADR 文档** —— 需要改 ADR 口径时回报 02。
5. **账本不删不改**（`data/ledger/` 是已发事实账）。

## 单测方向（交 04，你只实现不写测试）

- match 默认档 llm：llm 档不触发「款号标注」关口、一次跑完。
- AI 质检 role：放行判据各分支（机械层 4 项 × 主观层，全过→auto / 任一不过→manual）；`GATE_PUBLISH` 条件关口（全 auto 不停 / 有 manual 停）。
- cover_sec：`cover_frame` 退役后无路径把它换算成秒数去 cover 抽帧；resume mode 不一致 → 报错交人。

## 交付清单（回报 02 时逐项打勾）

- [ ] 任务九A：`config.toml` match.mode 默认 `llm`，llm 档无款号标注关口
- [ ] 任务九B：放行判据配置化 + `GATE_PUBLISH` 条件关口（auto 不停 / manual 停）
- [ ] 任务九C：cover_frame 退役 + resume mode 校验（不一致报错）
- [ ] 任务九D：端到端 llm 档验证结果（匹配率 X/Y / 条件关口生效 / 抽帧正确 / 关口2 到达）
- [ ] 遗留问题（若有）
