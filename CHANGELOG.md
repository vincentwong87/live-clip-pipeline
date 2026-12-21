# CHANGELOG

> 规则：一天一段，只写「改了什么」+ 指针。为什么 → ADR；证据 → RES；待拍板 → `docs/README.md`；过程细节 → `.workbuddy/memory/` 日志。
> 只保留对主线有影响的事项，一条一行。

## 2026-12-21
- **2.1 trim15 dense 地板可配 15→10s + publish 定时取整 ISO 返回（03，prompt-03-dense-floor-publish-round）**：① `trim15concat.py` 删模块常量 `_DENSE_MIN_OUT_SECONDS=15.0`，改读 `cfg.dense_min_out_seconds`；`Trim15ConcatConfig` 新增 `dense_min_out_seconds: float = 10.0`（与 package 兜底 3s 是两层），`config.toml [steps.trim15concat]` 加 `dense_min_out_seconds = 10.0`；跳过文案动态显示 `< 10s`。② `publish.py` 新增模块级 `_round_to_schedule_slot(when)`（分钟向下取整 5 的倍数、秒/微秒归零、保留 tzinfo），`set_schedule` 返回取整后的 ISO（20:03→20:00）而非原始 `when`。验收：重跑 trim15concat（`--style dense`）成功 8（g7/g8/g11/g16/g17/g20/g23/g24），原 2 条。
- **2.1 publish.py 定时发布三处 bug 修复（03，prompt-03-publish-schedule-bugfix）**：① `_pick_listbox_option` 可见性判据从「视口 0..900」改为 option 是否落在所属 **listbox 的 `getBoundingClientRect` 可视矩形**内（不在 ⇒ 改 `listbox.scrollTop` 滚到中部再点，弃用 `scrollIntoView`）；新增 `_listbox_option_probe` / `_scroll_listbox_to`，`box_index` 显式传入（0=小时 1=分钟）。② `set_schedule` 回读 HH:MM 与目标比对（`_schedule_hm`），不一致重滚重点一次、仍不一致抛 `PublishError`（带回读值+目标值）；picker 交互抽 `_pick_schedule_time` / `_schedule_listboxes`。③ 返回值由页面中文回读串改 `when.isoformat(timespec="minutes")`（写账本 `scheduled_at` 用 ISO）。验收：group07 测试输入 `--at 2026-12-21T20:00:00+08:00` → 回读 20:00，账本新记录 `scheduled_at=2026-12-21T20:00+08:00`，停在点发布前 rc=0。
- **2.1 烧帧时长容差 0.01→0.05（03，dense e2e 实测修正，用户授权）**：g08 烧封面帧后产物 31.500s vs 原片 31.486s（+0.014s）被 `upload_prepare` 停线；`burn.py::burn_cover` 默认值/注释早已定 0.05（B-3 实测补 15 帧 +0.019s，0.01 比 30fps 一帧还紧），是 config 漏同步。改 `config.toml [steps.upload].duration_tolerance` 与 `UploadConfig.duration_tolerance` 默认 0.01→0.05（含注释）；重跑 upload_prepare 就绪 1/1（g08，计划 2026-12-21T20:00:00+08:00）。
- **2.1 subcopy basis 按句吸附 + package/cover 条目源解耦 + 卖点词兜底标题（03，prompt-03-subcopy-snap-package-decouple）**：① `copy.py::check_style_copy` 第一道边界从组区间改为**素材句范围**（`material.sentences` 的 min start ~ max end，空句表回落组区间），第二道 `_basis_matches_material` 不动；新增 `fallback_title_from_selling_points` / `fallback_copy_for_group` / `load_trim_report_rows` / `load_fallback_copy_context`（读 `[accounts.<default>].hashtag_base` + `[steps.subcopy].title_max_chars`）。② `run_package._load_items_from_recut` 条目源改为 `trimmed/group<NN>_精剪.mp4`（`copy.json` 降级为标题源，缺失/损坏不硬失败），`start` 取 `group_range[0]`，无文案组预填卖点词兜底标题 + 固定格 hashtags（`description`/`specific_tag` 空）；真任务 dry-run 3 条 = g08/g09/g11。③ `run_cover.main` 遍历主体 = trimmed 精剪成片 ∪ copy.json，copy.json 缺失降级空索引，无文案组走同兜底。单测相关集全绿。

## 2026-12-20
- **2.1 收口三件套：keep_top_n 7→5 + 3 处疑点 + feishu 读 secrets.env + 款号库同步（03，prompt-03-wrapup-keep-topn-secrets-gallery）**：① `keep_top_n` 7→5（用户 12-20 定，config.toml + `MatchConfig` 默认；5 就是上限，不够不是上限的错）；`MatchConfig.top_n` 默认 7→10 对齐 config.toml。② 两处 `_matched_skus` 改用公共 `load_match_result`（根节点非 dict 不再崩），`UploadLedger.from_dict` 根节点非 object 抛 `ValueError`（`_load_recent_published_skus` 降级 `{}`）。③ `feishu.py` 新增 `_load_secrets_file`（读 `~/.workbuddy/secrets.env`，STD-012，纯标准库），`_credentials` / `_resolve_ids` / `download_image` 三处凭证读取 = 环境变量 > secrets.env > 入参/报错，报错文案补 STD-012。④ gallery 真跑（未 source 环境变量）：只读拉取 170 款 / 新下载 0 / 命中缓存 168 / 无主图 2（101-25C27、101-CMC26181，不入索引）；index.json 前后均 168 条、无消失款号，唯 `101-25B31` 升级为双图（+`101-25B31_black.jpg`）。
- **2.1 match 过滤 + keep_top_n + cover `_matched_skus` 单测补齐（04，prompt-04-match-filter-keep-topn-tests）**：新增 `tests/test_match.py`（`_parse_ledger_ts` / `_load_recent_published_skus` 窗口与脏数据边界 / `_filter_recent_published` 仅淘汰 confirmed / `_build_dedup` 组合 + keep_top_n 覆盖 confirmed∪out_of_library + needs_confirm·manual_pending 不进候选）；`tests/test_cover.py` 补 `run_cover._matched_skus`（confirmed / out_of_library→待确认 / manual_pending·needs_confirm 跳过 / dedup dropped 排除 / 缺失损坏→{}）；`test_orchestration` 同步断言 cover 对称放行；新增 `tests/test_dense_anchor.py` 覆盖 `dense_estimated_seconds` 预估边界（子句延伸/同子句并集/停顿拆句求和/组吸附≥50%/无字级时间戳退化/不过 15s 地板）。全量非慢单测 553 passed。发现 3 处实现疑点交 02（见 proposal-match-filter-keep-topn-tests-findings.md）。
- **2.1 keep_top_n 截断纳入库外组 + cover `_matched_skus` 对称放行（03，prompt-03-keep-topn-cover-symmetry）**：修 `_build_dedup` 截断候选集漏掉 `out_of_library` 的 bug（原只用 `_dedup_by_sku` 的 kept ⇒ 库外组绕过 keep_top_n 上限，现候选集 = confirmed 去重保留 ∪ out_of_library，按 final_score 降序截断，超出进 dropped，needs_confirm/manual_pending 不纳入）；`run_cover._matched_skus` 改为与 `run_package` 同口径（confirmed + out_of_library→「待确认」，manual_pending/needs_confirm 跳过；`--vision` 下库外组无商品图仍跳过属预期）。下游零改动。
- **2.1 match 侧「7 天发过款」硬过滤（03，prompt-03-match-recent-publish-filter）**：发布历史新鲜度从 scoring 调权移到 match 硬过滤（用户 2026-12-20 定）。`config.toml` `[steps.match]` `top_n 7→10` + 新增 `recent_publish_days=7` / `keep_top_n=7`（`MatchConfig` 同步两字段）；`match.py` 新增 `_load_recent_published_skus`（读 `upload.json`：SUCCEEDED/SUBMITTED_UNVERIFIED 且 updated_at∈[now-7d,now]，PENDING 且 scheduled_at∈[now,now+7d]，Z→+00:00 / naive→+08:00 / 脏串跳过；V1 不区分 account）、`_filter_recent_published`（只淘汰 confirmed，无确定款号放行）、`_build_dedup`（先剔 7 天发过款 → 同款去重 → kept 按分截 keep_top_n，均并入 `dedup.dropped`，下游零改）；manual 段1 自然空转、段2 与 llm 档接上。scoring 旧调权与下游三处未动。真实账本命中 4 款（101-25B31 / 101-26A35 / 101-25A21 预约 19:30 / 101-ZLC26650 预约 12-22）。
- **2.1 跨次排期避撞（03，prompt-03-cross-run-schedule-collision）**：`run_upload_prepare` 新增 `_occupied_from_ledger`（读账本 `scheduled_at > now` 的记录，naive 按 +08:00、统一换算 `_BUSINESS_TZ`，脏串/空串跳过，不过滤 status）；步骤 3.5 `occupied = --occupied 文件 + 账本未来预约`。dry-run（合成账本 @ 12-21 12:00 已约）：5 条依次 12-20 20:00、**跳过 12-21 12:00** → 12-22 20:00、12-23 12:00…，每天 ≤ max_per_day=1。
- **仓库治理：spike 取证脚本迁 `archive/spikes/` + STD-011 脚本生命周期**：13 个 `spike_*.py` 从 `scripts/` `git mv` 到 `archive/spikes/`（`scripts/` 仅保留 31 个正式 CLI 入口；archive 已被 ruff/mypy/pytest 排除，CI lint 恢复绿）；新增 STD-011（一次性取证脚本不入 `scripts/`、转正须补类型+单测过门禁）；同步 `pyproject.toml` 注释、`plan.md` / `timeline.py` 路径引用；顺带 `ruff format` 修掉 `f770db8` 遗留的 2 处未格式化文件（`dense_anchor.py` / `steps/scoring.py`，纯格式）。
- **2.1 库外组放行出片 + 成片下限 15→3s（03，prompt-03-dense-out-of-library-release）**：`run_package._matched_skus` 放行 `out_of_library`（款号记「待确认」占位，B-5），`manual_pending` 仍跳过；`package.py` 三处 `min_final_duration` 默认 15→3s + `config.toml` `[steps.package].min_final_duration_seconds` 15→3（运行时真源，02 授权同步改）+ `PackageConfig` 默认同步；挑句层 15s 地板不动。dry-run：待处理 2 条（g04 confirmed + g07 待确认）。3 条旧单测按旧默认写的红 → proposal 交 04（03 未碰 tests）。

## 2026-12-19
- **2.1 词库迭代闭环首跑（03，prompt-03-glossary-iterate）**：apply CLI 收词 23 个（asr_mapping 2：中缎→重缎、并裂→冰裂；term 21 个新增+强类分类，其中 15 个按清单正词经 edit --word 落库、6 个词面一致走 confirm）+ reject 其余 97 个 pending；STD-005 +21 行、台账 +141 条；重跑 dense scoring 未命中词 122→103 唯一（128→108 次），「中缎」消失、15 个新词命中、6 个正词（金线提花/泡泡设计/不挑身材/敦煌元素/西域元素/骆驼元素）因原话是变体未命中。取证 `data/spike/dense/glossary-iterate/FINDINGS.md`。
- **2.1 dense 选片打分 A 方案（03，prompt-03-dense-scoring-a-impl）**：抽公共模块 `src/liveclip/dense_anchor.py`（卖点锚定子句纯计算，trim15concat 与 scoring 共用同一套规则）；`scoring` 加 `style` 分支（dense：`duration_fit` 看「dense 精剪预估时长」= 保留子句总时长，分段配置化 `[steps.scoring].dense_duration_*`；original 一字未改）；`scripts/run_step.py` / `scripts/run_batch.py` 的 `--style` 同时透传 scoring。验收：dense Top7 ≥15s 组 1/7→5/7（g04/g09/g08/g26/g07/g03/g31，与 scoring-ab 取证逐组一致），original 输出与改前逐字节一致，g8 复现 19.318s 不变。
- **2.1 dense 风格**：卖点锚定子句精剪 + 硬切快接；挑句加密度过滤与组边界吸附；补齐 <15s 跳过、切段放大修复（03）。
- **2.1 package**：撤销 B-4 多款号 sku 拦截，恢复 1.0 口径（判据证伪，见 plan §6.7）。

## 2026-12-18
- **2.1 包 A 术语闭环 + 统一底座**：资产台账 / 收集 / 候选 / 确认 / 回退落地（03，ADR-046/047/049）。
- **2.1 包 D 账号配置收敛**：账号级配置集中、缺配硬报错（03，ADR-048）。
- **2.1 包 E dense 风格**：卖点气口整段挑句，original/dense 二选一（03，ADR-048）。
- **2.1 缺陷 B-3**：时间轴漂移修复（逐片 offset 映射，03，ADR-050）。

## 2026-12-17
- **2.1 缺陷 B-1/B-2 修复落地**：预筛分辨率硬淘汰 + 成片 <15s 判 dropped（03）。
- **2.0 上线前发布就绪审查通过**（RES-049）；降本诊断落 ADR-045（上下文膨胀是限频主因）。
- **2.0 实战测试暴露缺陷**（分辨率拉伸、成片缩水）记入 2.1 修（01）。
- **v2.0 打 tag 并合入 main**；2.1 在 `release/v2.1` 推进。
- **2.1 需求线（01）**：风格枚举收敛为 original/dense 二选一；spec 细化至 v3.1，包 A 提进 P0；落 `handoff-01-to-02-v21.md`。

## 2026-12-16
- **2.0 范围收敛**：D-3 效果数据闭环、多款合集、跨账号差异化、分析角色移 3.0；D-2 靠 llm 档 match 硬啃 ≤2（ADR-044）。
- **2.0 主链路后半段 = recut 选片线**进编排层；match 默认 llm；品类 LLM 自判 + 套装第 4 档；账本加 `scheduled_at`（ADR-042/044）。
- **文档与测试收尾**：002 spec/plan 与实现对齐；单测补课 + 集成冒烟；门禁纳入根目录文档；新增 RELEASE_NOTES 并重写为三段式。

## 2026-12-15
- **recut 线端到端真跑通过**（llm 档 16 步 1 关口）；修 5 个真跑 bug + 同款去重下游消费（RES-048）。
- **画面描述权威来源**切到 match 的 `video_description`（ADR-043）。
- **发布链路真发跑通**：位置字段、对账回填、recheck 保留 tab、hashtag 失败重试→退化 recheck（ADR-042，RES-042~045）。
- **recut 收尾**：超时拆筐不再淘汰、scoring 正式化、`--max-items`、切组参数收敛。

## 2026-12-14
- **封面整体方案落地**：商品图参考 + 双图视觉识别 + 11 字段框架 + 品类分派（ADR-039/040/041）。
- **款号两模式** manual/llm，manual 改两段式交互标注，默认 manual（ADR-038）。
- **发布自动化落地**（CDP 发布器 + mode recheck/auto）；hashtag 固定 5 格账号级配置（ADR-017/042）。
- 封面帧跟 mode 走，物理量兜底退役；concat 帧率规范化修复。

## 2026-12-13
- **成片形态升级为相邻卖点组**：八维打分排序取代闸门（ADR-036）；N=60 时长闸门 + 句边界吸附外扩上限（ADR-035）。
- **dense 切细到话题单元**；卖点多维化 + Top3 去重（RES-024/025/028）。
- **词库升级全局资产**并合并进 STD-005，阈值首轮校准（ADR-037）。
- 选片拆两步 + 只跑 Top5 文案（RES-034）；词库第 2 轮补词（RES-033）。

## 2026-12-12
- **阶段 2 文字侧端到端真跑闭环**（Flash+low，RES-020/021）；文案粒度改相邻卖点组（gap=50）+ 孤组丢弃（RES-022）。
- **15s 精剪 A/B 完成**（trim15 + concat 原语，RES-023）；封面禁词定案（可讲禁写）。
- **阶段 2 范围收敛**：L2 拆为字幕本地化 / 封面本地生成 / 文案 LLM；续切落地（句边界吸附，RES-016）。

## 2026-12-11
- **阶段 1 闭环**：A-1 本地预筛、A-2 本地 ASR（SenseVoice）+ LLM 理解、A-3 切入点（ADR-026/031/033/034）；续切定案（ADR-035）。
- **阶段 0**：场次隔离目录 + 多场批量错峰 + 重试（ADR-018）；阶段 3 形态侧设计闭环（ADR-028）。

## 2026-12-10
- **v1.0 发布**（tag `v1.0` = `bd2b1d3`）：下载 → 切分 → 预选 → 文案 → 包装成片 → 上传定时发布全链路闭环。
- **002 spec 成型**（精度分两类、查重口径、三跃迁）；仓库转 public 前清账本与取证素材；CI lint 全绿。

## 2026-12-09
- 新建 2.0 spec；001 spec 三处口径修正；本地预筛定为 2.0 功能点。
- 文案生成（2.6）与上传/发布本地工具落地（ADR-014/015/016）；断点下载提前到 1.0 并全通。
- D-2/D-3/D-4 落地：已上传改强提醒、删除回填、审核更正 append。

## 2026-12-08
- 环节 2.5 预选择 + 环节 3 包装落地（ADR-012/013）；款账本跨场按款判重；smartedit 首跑通（8 豆/条）。
- 待审不建目录、质检四段、git flow 等定案；仓库结构清理与路径规范化。

## 2026-12-07
- 环节 2（空档检测切分 + 切片）落地并端到端跑通；横切四件套 + `config.toml` 外置。
- 文档体系重构（standards/research/adr 三层）+ 门禁 + 首次全量自查；领域词汇统一为「款」。

## 2026-12-06
- 立项：Step 1 下载 + 切片，Step 2 成片 + 待审 + 上传；ADR-002~006 / RES-001 定稿。
