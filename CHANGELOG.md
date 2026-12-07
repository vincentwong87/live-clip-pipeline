# CHANGELOG

> 规则：一天一段，段内只有一级 `-` 条目，**一条一行（≤2 行）**。只写"改了什么"+ 指针。
> 为什么 → ADR；我怎么错了 → `.workbuddy/memory/` 工作日志；待拍板 → `docs/README.md`。
> 单日条目 >8 条 → 合并成功能级描述，不逐文件罗列。

## 2026-12-07

- 文档体系重构：三层目录（standards / research / adr）+ `docs/README.md` 索引；spec 411→295 行、plan 704→301 行、ADR 层 1246→778 行
- ADR 重整：001→STD-001（编号退休）；006 拆为 ADR-006 / ADR-008 / STD-002；007 拆为 ADR-007 / ADR-009；004 调研段→RES-002
- 新增 ADR-007（SKU 匹配改 MiniMax-M4 n×m，实测 4/4，ADR-005 降为兜底）与 ADR-009（帧预筛为必需前置）
- ADR-004 增补大文件下载：分片 + 独立重试，403 时拿新 URL 续旧文件
- spec 目标改「尽量不重复出片」：新增 `min_gap_days` 强提醒判据；账本格式统一 JSONL
- 决策收口：低分混合剪辑不做、Step 1 不装 embedding、上传幂等改「强提醒 + 用户选择」；测试相关三项搁置
- 新增 skill `spec-adr-authoring`：`init_docs.py` 建骨架 / `check_docs.py` 体检

## 2026-12-06

- 立项：Step 1 下载 + 切片 / Step 2 成片 + 待审 + 上传
- 新增 ADR-002 打分闸门、ADR-003 多租户预留、ADR-004 下载路线（12 项手工验证为实施前置）
- 新增 ADR-005 视觉 embedding 选型（12-07 被 ADR-007 取代）、ADR-006 步骤抽象
- 新增 RES-001 视觉 embedding 调研（21 个来源）
- 关闭 T12 / T13：飞书 `照片` 字段均为商品图；裁剪收益有限，降为非阻塞
