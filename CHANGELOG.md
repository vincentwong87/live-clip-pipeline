# CHANGELOG

> 规则：一天一段，段内只有一级 `-` 条目，**一条一行（≤2 行）**。只写"改了什么"+ 指针。
> 为什么 → ADR；我怎么错了 → `.workbuddy/memory/` 工作日志；待拍板 → `docs/README.md`。
> 单日条目 >8 条 → 合并成功能级描述，不逐文件罗列。

## 2026-12-10

- **v1.0 已发布**（tag `v1.0` → `bd2b1d3`，= origin/main HEAD）：1.0 全链路闭环 —— 下载 → 切分 → 预选 → 文案 → 包装成片 → 上传定时发布，序 0–7 全部实现并端到端走通（宋锦一条，2026-12-10 预约发布 18:00）。tag 为 annotated，含本版本的 public 前收尾清单（账本与取证素材不入库 / 飞书 Base·表 ID 改环境变量 / 真实 ID 与绝对路径脱敏 / Dependabot 配置修正）。plan.md 状态同步为「已发布」

- **public 前清理第 2 轮：飞书 Base/表 ID 与真实 ID 全部脱敏**：`config.toml [steps.gallery]` + `core/config.py GalleryConfig` + `feishu.py DEFAULT_*` 三处硬编码真值改为**环境变量 `FEISHU_BASE_ID` / `FEISHU_TABLE_ID`**（优先级：环境变量 > 配置文件 > 报错，未配置时明确报错而非静默用空值）；CHANGELOG / ADR-019 / RES-007 / RES-009 / archive_session.py 的真实 `video_id` 与场次 ID 换成占位符；`standards/007` 模板的本机绝对路径改为 `<本仓库根目录>`；spec §2.3 同步。**结果：全库 `git grep` 已无真实 video_id / 场次 ID / Base·表 ID / 本机绝对路径**
- **修 Dependabot 配置报错**（GitHub 报「Invalid workflow file: .github/workflows/dependabot.yml」）：**根因是文件放错位置** —— `dependabot.yml` 必须在 `.github/` 根目录，放在 `.github/workflows/` 下会被当 workflow 解析（于是报「缺 jobs 属性」这类看不懂的错）；已 `git mv` 到 `.github/dependabot.yml`。**第二个问题**：顶层 `name: Dependabot` 不被 Dependabot schema 允许（顶层只允许 `version`/`updates`/`registries`/`enable-beta-ecosystems`/`multi-ecosystem-groups`，`additionalProperties: false`）→ 已删。已用官方 JSON Schema（schemastore `dependabot-2.0.json`）离线校验通过。⚠️ **Dependabot 只读默认分支**（本仓库 = `main`），配置需经合并进 `main` 后才生效

- **public 前清理：账本与取证素材不再入库**（用户 2026-12-10 定「仓库要 public」）：`.gitignore` 删掉 `!data/ledger/` 例外 + 新增 `docs/research/evidence/`；`git rm --cached` 移除 2 个账本 JSON + 19 个证据文件（**本地文件全部保留**）。⚠️ **ADR-020 决策 3 口径反转** —— 「ledger 入库是数据不备份红线的唯一例外」改为「`data/` 整体不入库」：**理由是账本含真实 TikTok `platform_video_id` / 款号 / 发布记录**，public 后会公开，**幂等与隐私的取舍上用户选隐私**；代价（换机幂等闸门丢失）已写进 ADR 代价表
- **取证证据图改为「本地可见、仓库不公开」**：`006-v3-prompt.txt`（1601 字节封面提示词模板，有复用价值）**内联进 006.md 正文**保留，其余证据图在文档里改为文字说明（结论全保留，只是不再指向不存在的文件）

- **CI lint 三步全绿（mypy 37 错归零）**：05 统一 `ruff format` 全仓库（37 文件历史遗留格式，`ade1f6b`）+ 03 修 `scripts/` 24 个 mypy 错 + 04 清 `tests/test_package.py` 13 个。scripts 修复为**纯类型修正、零运行时行为变更** —— 裸 `dict` 补 `dict[str, Any]`、`json.loads` 加 `cast`、`# type: ignore` 失效注释删除、`run_preselect` 的 `_load_motion` 收窄为 `MotionSamples`；**两处非类型问题**：`run_chat_analysis` 用 `seen.add()` 返回值做去重判据（`func-returns-value`，语义侥幸正确但写法不成立）改为显式 `if t not in seen`、`run_package` 重复的 `if items is None` 死代码（`unreachable`，2026-12-08 引入）删除 —— **两处均非真 bug，行为不变**

- **2.0 spec 重心调整为「本地能力层」**（[specs/002-live-clip-pipeline-v2/spec.md](specs/002-live-clip-pipeline-v2/spec.md)）：§1 写明**技术形态 = 工程化 + LLM 是必然选择**（喂模型前必须先做工程预处理，先做简单打分），三层顺序定为 **L1 本地理解 → L2 本地生成 → L3 效果闭环**（L3 依赖 L1/L2 的可控可复现，否则效果数据归因不了）；新增 §9「本地能力层」四项能力（A-1 本地预筛前置 / A-2 LLM 直吃视频做理解 / A-3 切入点选择 / A-4 本地生成层）；§3.1 In 表加**层标记**并重排；§9.5 记 M4 公开规格（1M 上下文、原生视频输入、国内 ¥5/M 输入）与**视频输入 token 口径待实测**
- **⚠️ 精度要求整体下调**（用户 2026-12-10 定「不用追求特别好的精度，减少成本」）：002 spec §9.2 —— **款边界从"必须精确"降为"70-80% 可接受"**（依据用户「切片本来就是一种剧透，讲一半、意犹未尽是效果不是缺陷」）；**精度压力从"款边界精确"转移到"切入点选得好"** ⇒ A-3（切入点选择）成为本地能力第一优先项；⚠️ **开拍仍是默认剪辑路径**，本地能力是补齐与替代不是取代，**包装（视觉模板）保留开拍默认**
- **素材可上云确认**（用户 2026-12-10「这是素材，不是数据，可以上云」）→ 002 spec §9.4：与 001 §4.1 一致，**2.0 不新增外传面**，只把上云对象从开拍扩展到 LLM 供应商；⚠️ **边界不变**：LLM 只能看到画面与音频，**款号归属仍靠飞书图库匹配**（ADR-007），**不得把款号塞进上下文**
- **红线表述修正**：002 spec §3.2.1 补「为什么『不失真』不构成豁免」三点澄清 —— ① 官方条款禁的是**动作**（用 AI 把静态图动起来）不是结果；② **判定权不在我们手里**（生成视频携带 Content Credentials 类元数据，平台可自动识别，举证方向是反的）；③ 后果量级不对等（货不对板 vs 省 15 豆）
- **多账号分发约束入 spec**（002 §6.4 + 新增 **N-7**）：TikTok For You 资格「reused material without anything new」+「不推荐 duplicated content」⇒ **同一视频原样发到第二号不进推荐池** ⇒ **多账号必须产出差异化版本**，本地化适配不是可选项而是拿流量的前提；新增 **Q39**（跨账号是否也判重，官方未说明）
- **session 身份显式传递定案**（[ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 9，用户 2026-12-10 拍板）：`run_step.py` 无 `--session`、segment/cut 靠「目录唯一候选」推断 replay_id，两场共存即硬失败。1.0 用**方案 A（显式传参）+ C（归档纪律）**；**方案 B（每场独立 root）留 2.0**（README P-18）—— B 收益在单场串行下用不上 + 改动量 20 文件 28 处路径
- **chat_analysis 通道与失败语义定案**（[ADR-019](docs/adr/019-chat-analysis-channel-and-failure-semantics.md)，2026-12-10）：① 单段失败语义**分层**——技术验证（1.0，粗切段全量）失败「丢弃继续」，真实运行（2.0，预筛后款级片段）失败「重试」（README P-20）；1.0 立即修现状 bug（超时未捕获崩整批、退出码非 0 中断整批）；② 内容理解 2.0 演进到**本地 ASR + 本地 LLM**（口播为主、视觉卖点按需保留开拍）。实测耗时与时长弱相关（seg03 179s→638s）否定「续切省时间」，续切价值 = 配合预筛（P-17 已扩）
- **技术验证收尾 + 并发待验证**（2026-12-10 用户拍板）：chat_analysis 技术验证暴露问题已够多，剩余 7 段**不跑**直接 `--resume-from merge` 进 preselect（merge 容忍缺段）；后续**尝试 2-3 并发**加速（README T28，待验证开拍并发是真并行还是排队）；P-17 修正「并发 vs 预筛」从二选一改为「分属不同阶段」
- **目录重构 + data 生命周期定案**（[ADR-020](docs/adr/020-directory-structure-and-data-lifecycle.md)，2026-12-10）：9 个纯工具模块移入 `src/liveclip/core/`（业务层拍平、steps/ 编排层三层分工）；data 四类生命周期（ledger **入库**为红线例外 / 交付保留 / 中间默认归档可 `--purge` / 缓存可删）；新增 `scripts/archive_session.py`；`run_step.py` **保留**为 download/segment/cut 简单步骤薄壳；`archive/poc/`（37 文件）整体删；`scripts/probe_replay_url.py` 移入 `archive/`
- **T28 关闭：开拍并发可用但未限流**（2026-12-10）：3 路并发补跑 seg05-11 实测——串行总 wall 2981s(49.7min) 实际 21min 完成 ⇒ **~2.4x 加速**（理想 3x=16.6min）；无段失败/拒绝 ⇒ **开拍未限流**；倍率方差 0.21x~3.5x ⇒ 后端有**排队**、长尾段（seg06/seg07 各 ~14min）拖慢。结论：并发是单场加速手段，真实运行提效主力仍是 P-17 减调用量
- **发布闭环走通**（宋锦马面裙 `101-25C23` 预约发布 12-10 18:00 成功）：回读作品列表拿 video_id（真实值不入库），标题+5 话题一致。三个已固化坑回填 `prompt-03-publish-clip.md`——选文件 CDP `DOM.setFileInputFiles` 注入绕 user activation（[RES-009](docs/research/009-file-input-cdp-injection.md)）、hashtag 必须真实鼠标点候选（`.click()`/Enter 无效）、Draft.js 描述框反复操作后刷新恢复
- **定时发布回读语义定案**（[ADR-015](docs/adr/015-uploader-semi-auto.md) 决策 8）：预约提交后视频**立即进作品列表**、可拿 video_id；回读「找到+一致」→ `SUCCEEDED` + video_id + message 注「预约发布 <时间>」，**不新增状态**（幂等目的预约提交时已达成）
- **账本更正 + 归档**：宋锦款号实为 `101-25C23`（ADR-007 帧匹配确认，非 `101-ZLC26523`）；`101-ZLC26523`=重缎旗袍（补 video_id，真实值不入库）；归档本场（场次 ID 真实值不入库，4.9G）
- **发布操作手册化 + README 补外部依赖**（2026-12-10）：新建 [STD-009](docs/standards/009-tiktok-publish-sop.md)（选文件注入 / Draft.js 填值 / hashtag 点选 / 定时 / HITL 点发布的权威机制，从 `prompt-03-publish-clip.md` 提炼固化）；README 补「外部依赖」清单（MiniMax `~/.workbuddy/models.json`、飞书 `FEISHU_APP_ID/SECRET`、开拍、TikTok/Chrome 9222、回放直链）+「快速上手」完整链路 + 「实现状态」表（替代过时的「尚未实现」）
- **001 spec 状态标记追平 + 压缩**（2026-12-10）：§2.2/§2.3 环节 2.6 文案 / 3 包装 / 4 待审 / 5 上传状态从「待实现」追平为「✅ 已实现」（全链路已闭环，宋锦端到端走通）；§2.7.1 D-2 追平（`upload.py` 已改强提醒+用户选择）；§2.3.1（预选择配额）与 §2.5（灰区）压缩为留结论版——删历史沿革表与实测细节，灰区标注「多账号」「AI 质检 role」已升格 2.0

## 2026-12-09

- **本地预筛淘汰定为 2.0 功能点**（README P-17，用户 2026-12-09 定）：0 豆 chat 全量逐段调用（11 段×67min）是「薅羊毛」，有被开拍风控/封口子的风险。方案 = 把 preselect 的本地信号（运动量/空镜/时长）前置到 chat_analysis 之前先淘汰一批；与「并发」二选一时选预筛（并发只摊薄时间、不减少调用量，多路调用反而加剧风控）
- **新建 2.0 需求 spec**（[specs/002-live-clip-pipeline-v2/spec.md](specs/002-live-clip-pipeline-v2/spec.md)）：主线 = **效果数据回流 → 分析角色 → 表达层模板化 → 预选择自动排序**；新增「人工介入率下降」业务成功线（**先定分母口径，暂不定死目标值**）；**形态策略（讲解/图文/混合）明确划入 3.0**（§8 预告）—— 需 2.0 积累效果数据才有判据
- **新建 RES-008 TikTok AI 内容政策取证**（[docs/research/008-tiktok-ai-content-policy.md](docs/research/008-tiktok-ai-content-policy.md)）：官方一手。🔴 **禁止项**：改变商品尺寸颜色材质形状 / **静态商品动态化** / 场景夸大 ⇒ **「商品图 → AI 生成视频」= 货不对板**，2.0 明确不做（合规红线，非取舍项）。⚠️ **口径纠正：开启「AI 生成内容」标签不会限流、不影响分发**；未披露才有删除/账号限制风险
- **001 spec 三处过期口径修正**：§2.1 交付定义 N 悬空 → **每场 3–5 条**（用户定「超过 5 条意义不大，高质量讲解 5 条就差不多」）+ 指出它是**质量杠杆**（从 10+ 款里挑比从 2 条里挑宽松得多）；§2.3.1 配额**性质从「预算硬约束」改为「供给上限」**（产能不再是约束，套餐/加购可解）+ 月需求 120 → **36–60 条** + 三次口径演变表；§2.3.1 人工介入口径补「**价值判断已上移到选品**」（用户：「筛选的款都是好卖的，这个是我的选品产出」）⇒ 人工只判内容质量
- **README 台账**：新增 Q35（款号能否进平台可见文案 —— 阻塞归因自动化）/ Q36（人工介入率分母）/ Q37（封面最终路线）/ Q38（多账号本地化层级）；Q30 与 ADR-013 索引行的配额口径同步为现行值（**标注 ADR-013 正文待 02 同步**）
- **spec 纳入文案环节 2.6 + 配额重算 + 三处口径清理**（[ADR-016](docs/adr/016-copy-generation.md) / Q30 / [ADR-015](docs/adr/015-uploader-semi-auto.md)）：§2.1 交付定义加「每条成片带可用文案」；§2.2 加环节 2.6、§2.3 加 V1a-3、§3.3 加环节 2.6 判据（依据落在该款区间 + 语言跟口播）+ 环节 4/5 文案拦截；§3.1 补「机械项 ≠ 质量」；§4.1 补「每条主张须有依据」与「合规只标注不静默改写、纹样寓意不算违规」；**配额按 23 豆/条重算**（8+15）⇒ 月度 82→**28 条**、每场 5→**2 条**、缺口 46%→**77%**；§3.2 补上传环节「警告 + 停剩余」特例；§3.9 删已证伪的「开拍封面/标题直接可用」改判为独立付费环节（15 豆/条）
- **RES-006 封面路线定案**：开拍出图 + 本地写文案（v3 已选用，用户「能过及格线」）；**提示词精细度是决定性变量**（模糊提示词完全不出文字）；⚠️ 实测 **15 豆/次**，非 CLI 报的 8（余额 1156→1063）
- 🔴 **口径纠正**：**宋锦马面裙**（非香云纱半身裙）；花型**织造，非印染非刺绣**（写「刺绣」= 工艺虚标）；文案红线 = **寓意可写**（须引主播原话、不得变功效承诺）+ 宗教王室词与功效词仍禁（`cooling`/`quick-dry`/`antibacterial`/`UV`）
- **封面接入 = 烧首帧**（用户拍板）：ffmpeg **替换**前 0.5s、保持 HEVC、时长音频不变；新增 [ADR-014](docs/adr/014-cover-burn-first-frame.md)，ADR-012 决策 4 加射程边界
- **上传器 = 半自动 + 不写浏览器代码**：本地工具 + AI 会话两层、五个人机交接点、**发布按钮由人点**（V1 人机混合，迭代再减人工）；**幂等身份取开拍原片 hash**、新增 `SUBMITTED_UNVERIFIED` 参与拦截 —— [ADR-015](docs/adr/015-uploader-semi-auto.md)，plan §3.3/§5.2/§6.7 同步
- **文案生成新增为环节 2.6**（预选择后、包装前）：LLM + 营销写手人设出 title/description/hashtags，**每条主张须带 basis（segment 起止秒）**、送 LLM 不含款号；**纹样寓意松绑**（须引原话）、**语言跟随口播 VO** —— [ADR-016](docs/adr/016-copy-generation.md)
- **台标「我的城市我的家」不处理**（用户「模板的问题，先放过」）—— 烧首帧已让封面干净，根因在环节 3 选模板
- **环节 4 落地**：`_packaged/` 写同名 `.json`（`MediaMeta` 迁至 `meta.py`），款号取台账 sku、时长实测成片、**文案留空**（无来源）；新增 `evidence/006/`（12 图 + 提示词）
- `package.py` 三处「开拍 AI 封面直接可用」错误注释已改为实测结论；**`spec.md` §3.3/§3.9 同一错误已于本日一并修正**（封面 = 独立付费环节 15 豆/条）
- **环节 4 判据降级**：「款号为空」从**硬失败**改为**警告**（「匹配未落地，审核时需人工补」）—— 与 §3.3 环节 2「匹配关闭时款号为空不算失败」/ ADR-007 一致；**来源回放 ID 仍硬失败**。⚠️ **spec §3.3 环节 4 表格 + §2.2 环节 4 表述两处待 01 同步**
- **D-4 修复**：审核结论同键**不再拒绝写入** —— 改为追加一条带 `corrects`（时间戳+hash+内容指纹）指向旧记录的**更正记录**，旧记录逐字节未改写；`get()` 返回**最新一条**；`save()` 只追加新记录不重写旧记录（spec §3.5）；`record_review.py` 退出码 0 = 追加更正成功
- **D-3 落地**：新增 `ledger/deleted.jsonl`（append-only JSONL）+ `scripts/record_deletion.py`（只追加不校验幂等，同条可删多次）；**「发过但已删」≠「发过」** —— R5 与 `already_uploaded()` 均已联动读取删除账
- **D-2 改造**：已上传过从**硬拒绝**（抛 `UploadBlocked`）改为**可判定结果 + 强提醒**（`upload_warning()`）；`plan_upload_batch` 拆出 `warned` 列表（不混入 `blocked`），保留 `allow_reupload` 显式开关 —— **默认行为仍是不上传**（spec §3.5，P-7）
- 新增 `scripts/write_meta.py`（给上轮已落盘成片补写元数据）+ `src/liveclip/meta.py` / `hashing.py`（消除重复实现）
- 测试 180 → **203**（+23）；ruff + mypy(30) + 文档门禁全绿；**全程 0 豆**（余额 1156 未变）
- **环节 2.6 文案生成落地**（[ADR-016](docs/adr/016-copy-generation.md)）：新增 `src/liveclip/copy.py` + `scripts/run_copy.py`，产出 `segments/<id>/copy.json`（title/description/hashtags + basis + risk_flags）；**送 LLM 的 payload 不含款号**，含价格/成本/供应商的**素材整段剔除**（spec §4.1 拦截点在代码里）；**合规命中只标注不改写**；实测 20261207 5 款全部中文文案（title/description/hashtags），basis 与 segment.summary 逐条对得上
- **文案语言判定链四级**（ADR-016 决策 3b）：`smartedit lang` → `analysis._source` → **转写文本本身**（`summary` 含中文 ⇒ zh，否则 en）→ config 显式值；**四级全落空即停该款报「VO 语言无法确定」，不猜**（无兜底语言）
- **环节 5 本地工具落地**（[ADR-014](docs/adr/014-cover-burn-first-frame.md) / [ADR-015](docs/adr/015-uploader-semi-auto.md)）：新增 `src/liveclip/burn.py`（封面烧首帧，替换前 0.5s、保持 HEVC、时长不变）+ `scripts/run_upload_prepare.py`（步骤 1–3 纯本地）；实测烧帧 36.223s → 36.223s、HEVC + aac 未重编码、0s 是封面卡 / 0.6s 已切回原片
- **`upload.py` 幂等改造**（ADR-015 决策 5/6）：`clip_sha256` → **`source_sha256`**（开拍原片 hash，款号降为普通字段）、键改 `(source_sha256, account)`、新增 `SUBMITTED_UNVERIFIED` **参与重复拦截**（文案「可能已发布，先去后台确认，不要直接重发」）；`DeletionRecord` 补 `source_sha256` + 删除账读取**两个 hash 都收**（烧帧后成片 hash ≠ 原片 hash，只认一个会让删除回填解除不了拦截）
- **台账补记 `raw_clip_path`**（包装时记下开拍原片路径）—— `_raw/` 文件名与台账 key 无关，原片 ↔ key 的映射必须落盘，否则幂等身份算错（重复发布不可逆）
- ⚠️ **`tests/test_upload.py` 13 条断言待授权修改**（字段改名 + 键语义 + 批次内查重判据）—— 建议见 `.workbuddy/memory/proposal-upload-test-assertions.md`，**未获授权前一行未动**；其余 190 条测试全绿
- **断点下载提前到 1.0**（用户 2026-12-09 20:04 拍板，原 P-16 从 V2 上移）：ffmpeg 一把梭实测中断作废 1.24GB，证伪「本地能扛」；定案「解析 m3u8 逐片下 ts + 断点续传 + 并发」—— [ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 2；**T26 关闭**（主清单 `l=` 76 分钟仍 200，非短期有效）
- **下载链路全通 + 入口三缺口落地**（commit 232fd93）：`fetch_hls` 逐片断点续传实测通过（986 片 → 1.74GB / 67.3min / 960x1920，SIGINT 重跑跳过已下片）；补 `--date` 单选 + `ingest_local.py` 软链入口 + `_save_parts_meta` 原子写 —— [ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 7
- **下载入口双形态**（[ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 7）：本地文件 `ingest_local.py`（显式路径+文件名+session，软链登记跳过下载）/ 直播回放 `list_replays.py --date` 按日期单选（多场列编号交用户选）
- **串流程链路补全三个分析环节**（[ADR-018](docs/adr/018-pipeline-orchestration.md) 决策 8）：`run_batch.py` 首版漏了 `chat_analysis → merge → resegment`，preselect 撞「缺 dense.json」；定案补全 + session key 语义统一（session = raw 文件名 stem，下载路线 = 19 位 room_id）
- **回读选择器探明 + T22 关闭**（[RES-005](docs/research/005-tiktok-upload-probe.md) §4.7）：`/tiktokstudio/content` 实测——每条作品 `<a href="/@<账号>/video/<19位ID>">`、链接文本 = 标题+描述+hashtags 拼接、搜索框 `input[placeholder="搜索作品描述"]` 可辅助定位；**新发现账号已手动发布 7 条视频、`upload.json` 仍空**（D-3 镜像缺口，首发前须人工核对不重复）

## 2026-12-08（晚）

- **spec 对齐实现现状**：§2.2 环节表改为七环节（含 2.2 内容分析 / 2.3 dense 重切）+ 三套切片粒度表；§2.3 分段交付改为真实进度；§2.3.1 补 R6 与 `dur_penalty` 失效；§3.3 判据表按 2.2 / 2.3 / 3 重写，删已废的「标题覆盖矩形」判据
- **§2.7 定案（用户 2026-12-08）**：待审**不建目录**（成片留 `_packaged/`，账本标记）—— 审核结论由 **AI 录入 + 回显确认**，记错走 append 更正；质检三段演进（全检 → 抽检 → 免检），**升级条件不定死**；**V1 只跑大账号**，账本 `account` 字段预留；两处实现偏差 D-1 / D-2 移入 §2.7.1（归 03/04）
- **§2.5 灰区新增 AI 质检 role**（用户提出）—— 不进 V1 的三条理由：无基线 / 同源偏差无法自检 / 抽检数据是校准前提；§2.6 与 §3.6 补「介入变少不等于红线松动」
- **上传可逆 → 质检演进从三段改四段**（用户 2026-12-08 定：「上传也可逆……不合格我会删除的」）：新增**远期「AI 质检通过即自动放行」**，人退到「定义放行条件 + 后台事后删除」。§1 / §2.6 / §3.4 / §3.5 / §3.6 / §3.9 / §4.1 同步；**新增 D-3「平台侧删除必须回填账本」**（自动放行的前置条件，不回填则查重失效 + AI 质检失去校准数据）；§4.1 明确「可逆只覆盖视频本身，不覆盖限流/封号」
- **ADR-012 决策 4 修订：画面后处理从「链路必经」降级为「例外工具」**（用户定：「剪辑交给开拍，万不得已才后处理」）—— 根因是 02 把条件动作写成默认动作，03 照做导致画蛇添足。STD-006 §2.1 同步降级；STD-007 派任务模板新增「画面后处理禁令」（约束入口在派活方）
- **T19 关闭**：`chat` 逐段分析 9 段共 16 分钟 / 0 豆，单次 1.5–2.3 min ⇒ 一场约 18 分钟
- **环节 3 试水：提交 1 条 smartedit（款07 宋锦 50s）—— 扣 8 豆**（余额 1164 → 1156）
- 成片 1080×1920 / 36.2s / quick-cut 精简 28% / 中英字幕正常；**开拍原片直接可用**
- **⚠️ 改为默认不对画面做任何处理**（用户 2026-12-08 定：「不要对画面处理」）：
  `package_clip` 新增 `apply_overlay` 开关，默认 False —— 开拍的 AI 封面与 ASR 标题本就挺好，
  本地 drawtext 覆盖反而会压住模板装饰。新增 `--apply-overlay` 显式开关（默认关）
- `TitleOverlay.draw_box` 默认 False（无黑底条）；保留能力，需要时显式开
- 台账写入含 `sku`（101-25C23）⇒ R5 跨场去重可用；记账时机 = 成功后（失败不记账）
- 新增 `extract_frames()` + `--frames` —— 抽帧**只用于核对覆盖矩形**，不替用户决策
- `run_package.py` 新增 `--items` / `--style-index` / `--sku` —— 逐条试跑用（防并发/防多提交）
- 测试 178 → 180；ruff + mypy(28) + 文档门禁全绿
- **git flow 定案（用户 2026-12-08 22:00）**：main 只进不出（禁直接 commit/push），单人使用也守；细则落 `docs/standards/008-git-workflow.md`，授权边界上提用户级 MEMORY.md
- **STD-008 重写**：初稿（21:45，`008-git-merge-authorization.md`）把项目分支名混进通用规范且未入库 → 改为 `008-git-workflow.md`，只写操作细则，项目分支模型挪 workspace MEMORY.md；新增 §4 GitHub 分支保护配置路径（**待用户执行**）
- **CHANGELOG 去重**：本文件曾整份内容重复入库（`str.replace` 执行两次，同 config.toml 重复键的第三个同型 bug）

## 2026-12-08（下午）

- 环节 2.5 预选择落地（ADR-013 决策 6 六步算法）：`preselect.py` 纯本地零外部调用，R1–R5 每条剔除带原因编号
- 环节 3 包装落地（ADR-012）：`package.py` smartedit→下载→标题覆盖→**成功后**才记账；矩形可配置、模板随机、dry-run 默认不扣费
- 新增 `scripts/run_preselect.py` / `scripts/run_package.py` 两个 CLI 薄壳；`config.toml` 增 `[steps.preselect]` / `[steps.package]`
- **spec / plan / ADR 三处同步**：spec 增 §2.3.1（环节 2.5 预选择）+ §3.3 判据表加 2.5/3.5 两行；
  plan 增 §6.3.5 / §6.3.6、目录结构、§5.2 台账表、§2 数据流图补付费路径；
  ADR-013 增决策 2.5（补款号）与 2.6（降权）
- **spec / plan / ADR 三处同步**：spec 增 §2.3.1（环节 2.5 预选择）+ §3.3 判据表加 2.5/3.5 两行；
  plan 增 §6.3.5 / §6.3.6、目录结构、§5.2 台账表、§2 数据流图补付费路径；
  ADR-013 增决策 2.5（补款号）与 2.6（降权）
- 修掉两处真 bug：R2 连续静止按**墙钟**算（原实现收下 `min_run_seconds` 却没用，3s 静止会误判空镜）；`plan.json` 不带 `clip_path` 导致 CLI 找不到切片（改为按落盘约定反推并以磁盘存在为准）
- 测试 105 → 173；ruff + mypy(28) + 文档门禁全绿
- **按用户 2026-12-08 新决策落地两项**：① 匹配失败的入选段交互补款号（`--fill-sku`）；② 「上次选中的款」下次降权（台账记 `selected_count`，打分减 `weight_repeat × 系数`）
- **校准 R5 判据**：原实现按台账 key（时间戳）判，只能防「同一段重跑」，跨场同款一个都拦不住。按 ADR-013 决策 6 Step 2 原文改为**按 SKU 判**（同 SKU 跨场记录累加）—— 这也让人工补款号真正变得有用
- **按 ADR-013 校准两处实现**：「款在镜头时长」改为**款边界跨度**（ADR 决策 3 信号表原文）；台账 key 改为**一律**用「场次ID+款起始时间戳」（原实现款号已知时会改用款号，跨场去重会失效）
- 台账条目补 ``sku`` 空位 + 新增 ``--set-sku`` / ``--list-ledger``：ADR-013 说「SKU 由人工补」，但没给落点，等于没法补

## 2026-12-08

- 仓库结构清理：删 `live-clip-pipeline/`（零 commit 的死平行仓库，140MB）、合并重复的 `raw/` 到 `data/raw/`（812MB）、`poc/` → `archive/poc/` 并删可再生大件（459MB → 644K）
- `tests_draft/` 的 3 个测试归位 `tests/`（68 → 105 项全过）；解除对应 gitignore
- 路径规范化：所有 CLI `--root` 默认 `data`，`raw/` 相关 docstring / 注释 / ADR 引用统一为 `data/raw/` 与 `archive/poc/`
- README 目录结构重写：区分「代码与文档（入 git）」与「数据（不入 git）」，列出 `data/` 子目录的产生者
- 切片质量抽检：边界全对（9 个缺口无错位），但**段内含多款** —— 空档检测切不出「主播不离开、连续换衣」的边界，登记 **P-11**
- 查清「款号已确认但切片仍在 `_pending/`」：plan 附录B（匹配在切片后）与 §6.3（已确认款进 `<sku>/`）内部冲突，登记 **P-10** 待拍板
- 提交 `35e03ed`：环节 2 全量落地（95 文件 / +7417 行），ruff + mypy(47) + 105 测试 + 文档门禁全绿

## 2026-12-07

- 环节 2 落地：新增 `gap.py`（信号→组合→切分三层）+ `cut.py`（精确切片）+ `steps/` 注册表与 `segment`/`cut`/`download` 三步
- 新增横切四件 `config.py`/`workspace.py`/`errors.py`/`outcome.py`（STD-002 / STD-004）+ `config.toml`（阈值全外置）
- ADR-011 决策 2 假设已实测验证（T19）：`raw/20261207.mp4` 1fps 全场扫描 + 58 帧目视标注，**段层面零漏检**；阈值 2.0 实测依据写入 `config.toml` 注释
- `segment.py` 改向：款边界改由空档检测得出（ADR-011 决策 1），款号字段允许为空；人工款清单录入入口降为兼容层保留（既有测试断言依赖）
- 真实回放端到端跑通：切出 10 段 + 9 段缺口，款覆盖 97.1%，各段时长与计划误差 ≤0.1s
- 文档体系重构：三层目录（standards / research / adr）+ `docs/README.md` 索引；spec 411→257 行、plan 704→309 行、ADR 层 1246→778 行
- ADR 层重整：001→STD-001 退休；006→ADR-006/008+STD-002；007→ADR-007/009；004 调研段→RES-002；ADR-005 降为兜底
- 新增 ADR-007（LLM n×m 匹配，实测 4/4）与 ADR-009（帧预筛为必需前置）
- ADR-004 增补大文件下载：分片 + 独立重试，403 时拿新 URL 续旧文件
- 新增 ADR-011：款边界识别走可配置空档检测（场景检测实测失效）；plan §6.2 与 spec §3.3 判据同步
- spec 层决策：目标改「尽量不重复出片」+ `min_gap_days` 强提醒；账本统一 JSONL；低分混合剪辑不做、Step 1 不装 embedding、上传幂等改「强提醒 + 用户选择」；测试三项搁置
- 新增 STD-003 领域概念定义（款=款式编号 / 色 / 码 / SKU=商品编码 / 账本 / 待审）；关闭 G-1 / G-2；据此把 spec / plan / ADR 共 98 处 "SKU" 正名为"款"，保留字段字面与文件名
- 新增 skill `spec-adr-authoring`：门禁砍到 4 项客观检查（断链 / 空文件 / 孤儿 / ADR 状态）+ SKILL §9 十项 review checklist；**ADR 粒度规则由「超过 3 条就拆」改为决策族判据**（数子节是代理指标，实测 9 份里 7 份超规）
- 首次全量自查（10 项）并修复：判据冲突（plan 验收第 4 条 vs `match.mode=off`）、未决项三套编号统一到 README 台账、RES-001 压缩 495→166、spec 迁出 60 行 how（→RES-003 / STD-001 / plan §5.2）、ADR-010→STD-004 闭合补丁链

## 2026-12-06

- 立项：Step 1 下载 + 切片 / Step 2 成片 + 待审 + 上传
- 新增 ADR-002 打分闸门、ADR-003 多租户预留、ADR-004 下载路线（12 项手工验证为实施前置）
- 新增 ADR-005 视觉 embedding 选型（12-07 被 ADR-007 取代）、ADR-006 步骤抽象
- 新增 RES-001 视觉 embedding 调研（21 个来源）
- 关闭 T12 / T13：飞书 `照片` 字段均为商品图；裁剪收益有限，降为非阻塞
