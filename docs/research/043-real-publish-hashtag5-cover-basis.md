# RES-043 · 真发验证（固定 5 格 hashtag + 封面 basis 端到端，group10 → 101-25C23）

> **一句话**：hashtag 固定 5 格 + 封面钩子走 basis 的**端到端真发验证跑通**（recheck 停在点发布前，
> mention=5 / AI 生成的内容=开 / 披露作品内容=关），但**中途撞上 MiniMax Token Plan 额度用尽**，
> 两处 LLM 环节（match llm 档、封面钩子生成）由**对话层顶替**产出 —— 代码路径不变，额度恢复后可直接重跑。

**上游**：prompt-03-real-publish.md（02 交 03 的真发验证任务）｜**前置**：RES-041（封面字段框架）、RES-042（发布自动化）

---

## §1 任务与实际执行序列

| 步 | 动作 | 结果 |
|---|---|---|
| ① | 重跑 cover | ✅ 产出 `7716544547778398996@1157.700.cover.jpg`（文字零错字、裙子保真） |
| ② | 重跑 package（dry-run → `--submit`） | ✅ 成片 52.08s；meta 验收点全中 |
| ③ | publish recheck（不给 `--schedule`） | ✅ 停在点发布前，回显 4 项全对 |

**选中的组 = group10**（`data/recut/s25/scoring/quality_score.json`：final_score 80.48 / ✅自动放行 /
1 unit / 素材 56.2s）—— 选它的理由：**unit_count = 1** ⇒ 款号归属无歧义（group14 是 2 unit =
马面裙 + 鱼尾裙两款，款号无法唯一归属）。

---

## §2 ⚠️ 环境阻塞：MiniMax Token Plan 额度用尽（429）

`~/.workbuddy/models.json` 里两个模型**同一时刻**报错：

```
HTTP 429 {"type":"error","error":{"type":"rate_limit_error",
"message":"已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。(2056)"}}
```

- **Flash（`MiniMax-M3.1-Flash`）与 M4（`MiniMax-M4`）都 429** ⇒ 不是单模型配额问题，是**账户级 Token Plan 上限**。
- 影响两处 LLM 环节：① `match` **llm 档**（款号识别）② `cover.py` **钩子文案生成**（`[steps.cover].model = Flash`）。
- **不影响**：开拍链路（`kaipai smartedit` / `kaipai chat` —— 另一套服务，按豆计费）、
  publish 链路（纯 CDP，不调 LLM）、match **manual 档**（零 LLM）。

**降级路径（对话层顶替，脚本代码路径不变）**：

| 环节 | 正常路径 | 本次降级 | 恢复额度后的重跑 |
|---|---|---|---|
| 款号 | match llm 档（M4 视觉） | **对话层看图判定** → match manual 档 `--apply-labels` 落盘 | `run_step.py match --only-styles 10`（llm 档） |
| 钩子文案 | `cover_lines()` → Flash | **对话层按同一 prompt 口径产出** → 新增 `--cover-lines "主\|副"` 注入 | `run_cover.py`（不给 `--cover-lines`） |
| 视觉属性 | `extract_visual_attrs()` → M4 | **对话层看图产出** → 新增 `--vision-attrs <json>` 注入 | `run_cover.py --vision`（不给 `--vision-attrs`） |

⚠️ **注入入口只做搬运 + 原有硬判照常走**（`scan_risk` 合规复查、`fields_for_category` 品类分派、
`detect_attr_issues` 缺字段检测、`silhouette` 缺失硬失败）—— 降级**没有绕过任何既有判据**。

---

## §3 款号回绑：group10 → `101-25C23`（零 LLM，manual 档）

**对话层视觉判定**（候选图库 168 款 / 11 页拼图 + 直播帧逐项比对）：

| 证据 | 商品图 `101-25C23.jpg` | 直播帧 `group10_素材.mp4` |
|---|---|---|
| 底色 | 黑色（近墨蓝调） | 黑色 ✅ |
| 纹样 | 中下部银色**贝壳仙鹤**贴花 | 银色仙鹤 ✅ |
| 下摆 | **蓝白海浪**提花（宋锦） | 蓝色海浪 ✅ |
| 版型 | 高腰 A 字 + 细密竖褶 | 高腰 A 字 + 褶裥 ✅ |

⇒ 款号 = **`101-25C23`**（图库编号 FC）。**落盘**：

```
match/match_result.json → group10 {status: confirmed, sku: 101-25C23, cover_sec: 8.0}
dedup: kept=[10, 22, 42]  dropped=[18（同款 101-25C10，由 group22 保留）]
```

⚠️ **既有数据未丢** —— 18/22/42 的历史标注**一次性带进同一次 `--apply-labels`**（不靠事后改文件），
dedup 结果与原文件逐项一致。**封面帧 `cover_sec = 8.0`**（人台全身帧：裙身完整、廓形清楚）。

---

## §4 2.0 组级 package 入口（此前不存在）

**发现**：2.0 场次**没有** `preselect.json` / `dense.json` ⇒ `run_package.py`（唯一打包入口，1.0 口径）
**跑不了 2.0**。新增 `--recut-session s25`：

| 字段 | 来源 |
|---|---|
| `clip` | `<root>/recut/s25/group<NN>_素材.mp4` |
| `ledger_key` | `<session>@<start:.3f>` —— **与 `run_cover.py` 的 key 口径一致**（两边同源 `copy.json` 的 `start`） |
| `style_index` | 组号（= `quality_score.json` 的 `group_id`） |
| `style_code` | `match/match_result.json` 里 **confirmed** 的款号 —— **这就是「package 环节回绑」** |

**条目范围 = `copy.json` 的每条文案**（有文案才有平台标题；没文案的组打出来在环节 5 必然停线）。
另加**区间口径自检**：`copy.json` 的 `start` 必须等于打分产物的 `group_range[0]`（差 >0.5s ⇒ 跳过并告警）。

**`specific_tag` 落盘链路**（prompt 验收点）：`copy.load_copy_index` 读 `specific_tag` →
`package.load_copy_for_style` 返回 4 元组 → `package_clip(specific_tag=)` → `write_meta_sidecar` →
`MediaMeta.specific_tag`（新增字段，`to_dict`/`from_dict` 同步）。

**顺带修**：`meta.replay_id` 之前写死「8 位数字才算场次 ID」⇒ 2.0 的 19 位回放 ID（`7716544547778398996`）
整个丢失（`replay_id` 空 ⇒ 环节 4 记硬失败）。改为**前缀全数字即认**。

**成片 meta 实测**（验收点全中）：

```json
{ "style_code": "101-25C23", "replay_id": "7716544547778398996",
  "title": "宋锦织造，叠加螺钿工艺",
  "hashtags": ["香云纱","丝绸","新加坡","马来西亚","宋锦织造"],
  "specific_tag": "宋锦织造", "duration_seconds": 52.082 }
```

---

## §5 ⚠️ 既有 bug：`download_artifact` 取错原片（本次踩到）

**现象**：本次 `--submit` 打包**明明提交成功**（8 豆已扣），但成片内容是 **group42 的旧片**。

**根因**：`download_artifact()` 下载到 `_raw/` 后**按文件名排序取第一个 mp4**；而 `_raw/` 是**累积目录**
（本次已躺着 2 个历史原片 + 本次新下载的 1 个）⇒ 排序第一个 = **别人的旧原片** ⇒
① 成片内容错、② 台账 `raw_clip_path` 指错、③ **幂等身份算错**。

**修法**：下载到**临时子目录** → 取唯一产物 → 移进 `_raw/`（同名不覆盖，加短后缀）→ **返回刚下载的那个**。

**连带修**：台账 `raw_clip_path` 已写错（指到旧原片）。因 smartedit 的成片已经生成且完好，
新增 **`--reuse-raw <path>`** 入口（**零豆**：不提交 smartedit、直接拿本地原片当成片源补齐成片/meta/台账）
—— 这正是 package.py 早就写着却**没有入口**的「已提交但没拿到成片 ⇒ 不要重发」补救路径。

⇒ 本次实际花费：**8 豆**（一次，未重复扣）；重打包用 `--reuse-raw` **零豆**。

---

## §6 封面（降级路径出图）

- **参考图** = 商品图 `101-25C23.jpg`（sku 有图 ⇒ 走商品图优先，ADR-040 决策 2 ✅）。
- **钩子**（对话层产出，口径与 `COVER_COPY_PROMPT` 一致）：主标题「不是印的，是织出来的」/ 副标题「贝壳磨成粉贴上去」
  —— 取自 basis 原话（「花型不是印出来的，而是织出来的」/「将粉料处理后附着在面料上」），
  **不是 hashtags**（hashtags 已是账号级固定格）✅。
- **视觉属性**（对话层产出，下装 7 字段零缺失零模糊）：color / silhouette / fabric_texture / hem / length / waist / leg。
- **出图验收**（15 豆）：两行文字**逐字正确零错字**、黑裙 + 银色仙鹤 + 蓝白海浪下摆 + A 字褶裥**保真**、
  无多余领口/袖口/扣件、顶部留出文字区 ✅。

⚠️ **模板层遗留（交 02）**：封面模板「呈现要求」写死「**袖子**自然下垂、完整展示上身效果」——
对**下装**不适用（本次出图侥幸没画出袖子，但要求本身与品类冲突）。

---

## §7 publish recheck 回显（停在点发布前，**未点发布**）

```
款号：101-25C23
视频：…/_packaged/7716544547778398996@1157.700.published.mp4
正文（83 字）：
  宋锦织造，叠加螺钿工艺
  底部采用宋锦，花型由织造形成，不是印花；再以非遗螺钿工艺附着花形，形成明暗变化的纹样。
  #香云纱 #丝绸 #新加坡 #马来西亚 #宋锦织造
话题：5 个 mention（_mention_count() 回读，非截图颜色）
开关：AI 生成的内容 = 开 ｜ 披露作品内容 = 关 ｜（其余 5 个未误动）
status = pending（停在点发布前）｜ 截图：clips/_publish/<key>/before_publish.png
```

- 封面帧已烧进 `.published.mp4`（`run_upload_prepare.py --only <key>`，0.5s 卡）。
- 上传账本新增 `pending` 记录（recheck 停在点发布前的正常状态）。
- **旧成片 `7716544547778398996@3721.500`（含 `.published.mp4`）全程未被触碰** —— 两条都带 `--only` 精确到 key。

---

## §8 ⚠️ recheck 后 tab 被自动关掉（用户实测纠正）—— 已修

**现象**：用户反馈「mode=recheck，但浏览器里没有对应的 tab」。

**根因（不是异常捕捉）**：`scripts/run_publish.py` 的 recheck 成功分支**无条件调 `close_tab()`**
（commit `a09a238` 引入，动机见 RES-042 §5「调试时反复跑会堆到 10 个 tab」）。
⇒ **设计本身与 recheck 的语义矛盾**：recheck 存在的意义就是「表单填好、停在点发布前、
**等人点发布**」⇒ tab 关了人根本点不了。
⚠️ **连带发现**：AI 在上一轮总结里写「浏览器里那条上传页还停在点发布前，等你点」——
**这句是错的**（tab 早已被脚本关掉）。⇒ 「话术与实际状态不符」本身是缺陷，
已按 STD-009 的「回读为准」原则修正。

**修法**：

| 分支 | 改前 | 改后 |
|---|---|---|
| recheck 成功 | 无条件 `close_tab()` | **默认只断 WS**（`publisher.close()`），**tab 保留**；要关得显式 `--close-tab` |
| auto 成功 | 不关 | **关**（点发布 + 读 `video_id` 都在同一 tab，读完无意义） |
| auto 已点但读不到 ID | 不关 | **关** |
| recheck 失败 | 无脑 `close_tab()` | **人工兜底，脚本零动作**：不关 tab（那个 tab 正是人要接手/补完的）、不重试、不清场 |
| auto 失败 | 无脑 `close_tab()` | 只关「**本条自己新开的那个**」（tab id 变化判定）—— 避免误关上一条保留的、正要被人点的 tab |

新增 CLI：`--close-tab`（本条跑完就关）、`--close-old-tabs`（**开新 tab 前**清所有遗留上传页 tab，
⚠️ 会连人正在编辑的一起关；**dry-run 下不执行** —— dry-run 必须零副作用）。
新增 publisher API：`tab_id` 属性、`close_tab_by_id()`、`list_upload_tabs()`。

**实测**：改后跑 recheck → 提示「tab 已保留，可直接在浏览器点发布」→ `list_upload_tabs()` 返回
**1 个** upload tab，页面停在点发布前 ✅。连跑两轮撞上 T50（hashtag「马来西亚」联想不触发）
与「等表单出现超时 180s」—— **两次失败后 tab 均按新口径保留**，人工可直接在页面上接手。

---

## §9 遗留 / 交 02

| # | 事项 | 性质 |
|---|---|---|
| 1 | **MiniMax Token Plan 额度用尽**（Flash + M4 同 429）—— 恢复后：`match --only-styles 10`（llm 档复验）+ `run_cover.py`（不带 `--cover-lines`/`--vision-attrs`）各跑一次即可 | 外部依赖 |
| 2 | 封面模板「袖子/上身效果」表述**与下装品类冲突** ⇒ 品类分派只改了保真清单，**呈现要求段没分派** | 模板层（02） |
| 3 | **2.0 组级出片未做 Top3×15s 精剪**（RES-023 §3 A/B 已定「本地精剪」，但未接进组级打包）—— 本次成片 = 组素材整段直切（52.08s） | 02 待决（RES-023 四问仍未拍板） |
| 4 | 本次 8 豆只花一次；`--reuse-raw` 入口已就位 | — |
| 5 | **未写测试**（03 不碰测试）—— 补测清单交 04/05：① `load_copy_for_style` 4 元组 ② `MediaMeta.specific_tag` 往返 ③ `--recut-session` items 构造（含区间口径自检）④ `--reuse-raw` 零豆路径 ⑤ `download_artifact` 多文件目录返回新文件 ⑥ `run_upload_prepare --only` 过滤 ⑦ `run_publish._hash_of` 台账优先 | — |
