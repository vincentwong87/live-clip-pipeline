# 资产盘点清单（Assets Inventory）

> **S-5 验收物**。现存写死在代码/单文件里的规则与词表，逐项标明四档归属。
> **长期维护**：每新增一个写死的规则/词表，就在下表加一行。
> 四档定义与判据见 [ADR-049](adr/049-asset-inventory-and-tiering.md)；迭代机制见 [ADR-046](adr/046-asset-ledger-audit-trail.md)（台账）+ [ADR-047](adr/047-candidate-confirm-interaction.md)（apply CLI）。

| # | 资产 | 现状落点 | asset_type | 档位 | 依据 |
|---|---|---|---|---|---|
| 1 | 术语词库（面料/工艺/花型/版型等正词） | STD-005 | term | 自动迭代 | spec §4.1 人确认后生效 |
| 2 | 卖点分类（8 强子类 + 弱 + 载体） | STD-005「卖点分类」列 | selling_class | 自动迭代 | 与 term 同机制，依据要求更高 |
| 3 | ASR 错词映射 | 2.0 未落地，包 A 新建 | asr_mapping | 自动迭代 | spec §4.1 错写→正词 |
| 4 | 禁词 | STD-005 | term | 自动迭代 | 同 term |
| 5 | 换款词 | STD-005 | term | 自动迭代 | 同 term |
| 6 | 品类/属性框架（套装 4 档 11 字段） | cover.py 常量 | category_field | 仅收集 | spec §4.2 系统不自行改框架 |
| 7 | 封面钩子句式 | cover.py hook prompt | expression | 自动迭代 | spec §4.3 人确认后沉淀 |
| 8 | 标题句式 | copy/subcopy prompt | expression | 自动迭代 | spec §4.3 |
| 9 | 开场/悬空词表（address_words + hanging_openers/weak_openers/exceptions） | entrypoint（config.toml） | expression | 自动迭代 | 系统能发现新悬空词并提候选 |
| 10 | 排序权重（scoring 8 维 + preselect 5 维） | config.toml | — | 保持人工 | 调权依赖效果对照（spec §4.3 Out） |
| 11 | 放行条件（gate pass/forbid verdict） | config.toml | — | 保持人工 | 放行条件定义权在人（红线 5） |
| 12 | 账号配置（hashtag_base/location/排期） | config.toml → `[accounts.<name>]`（ADR-048） | — | 保持人工 | 换账号改配置，非迭代资产 |

## 待实现时再定细节（不阻塞）

- #7/#8（钩子/标题句式）2.0 散在 prompt 里，包 C 要先「资产化」（抽成可查看可改的清单）才能迭代。
- #9 开场/悬空词表现在是 config.toml 数组，迭代闭环改这些数组需经 apply（改 config 值 = 改本体）。
