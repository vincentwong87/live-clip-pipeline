# CHANGELOG

> 规则：一天一段，段内只有一级 `-` 条目，**一条一行（≤2 行）**。只写"改了什么"+ 指针。
> 为什么 → ADR；我怎么错了 → `.workbuddy/memory/` 工作日志；待拍板 → `docs/README.md`。
> 单日条目 >8 条 → 合并成功能级描述，不逐文件罗列。

## 2026-12-08

- 仓库结构清理：删 `live-clip-pipeline/`（零 commit 的死平行仓库，140MB）、合并重复的 `raw/` 到 `data/raw/`（812MB）、`poc/` → `archive/poc/` 并删可再生大件（459MB → 644K）
- `tests_draft/` 的 3 个测试归位 `tests/`（68 → 105 项全过）；解除对应 gitignore
- 路径规范化：所有 CLI `--root` 默认 `data`，`raw/` 相关 docstring / 注释 / ADR 引用统一为 `data/raw/` 与 `archive/poc/`
- README 目录结构重写：区分「代码与文档（入 git）」与「数据（不入 git）」，列出 `data/` 子目录的产生者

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
