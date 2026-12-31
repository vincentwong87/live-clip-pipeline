# ADR-066：剪辑模式区分（clip_mode: template | llm）

**状态**：proposed
**日期**：2026-12-31

## 背景

ADR-065 把「剪辑载体」收敛为 `clip_backend`（`cli` / `local`），回答的是**「在哪剪」**——
云 CLI 还是本地开拍 Mac 端。但同一载体下，**「怎么剪」**还有一层独立语义没有显式化：

- **模板一键**（template）：剪辑决策由模板/服务端内置规则做，人/LLM 不逐项控制。
  快、零决策成本，但不可控、随机套模板。
- **LLM 生成配置**（llm）：LLM 以剪辑师视角，基于上游现成数据生成一套精细剪辑配置，
  逐项控制切点/字幕/音量/封面。慢、决策成本高，但可控、上限可不断打开。

059 能力地图已实证「精细剪辑 > 模板一键」在**能力层面**成立（模板做不到的毫秒级切分、
字幕批量订正、BGM 音量、真实帧封面，本地 MCP 全能做到）。用户定：剪辑这件事在语义上
明确区分「模板一键」与「LLM 生成配置」两种模式，作为顶层开关固化下来。

## 决策

### 1. 新增配置项 `clip_mode`，枚举两个值

`config.toml` 的 `[steps.package]` 段加 `clip_mode`：

- `template`（默认，现状）—— 模板一键出片。载体 `cli` 下 = `smartedit` 一键；
  载体 `local` 下 = `draft_one_click_pack` 一键。剪辑决策不在我方。
- `llm` —— LLM 生成精细剪辑配置出片。LLM 基于上游现成数据（asr 转写 / analyze 卖点 /
  copy 文案 / cover 帧 / glossary 术语表）产出结构化 `clip_config`（切点、字幕订正词、
  BGM/原声音量、真实帧封面 + 文案层、可选变速/贴纸/特效），逐项落到载体出片。

### 2. `clip_mode` 与 `clip_backend` 正交，形成 2×2 组合矩阵

| `clip_mode` \ `clip_backend` | `cli` | `local` |
|---|---|---|
| `template` | ✅ 现状（`smartedit` 一键，零改动） | 🟡 `draft_one_click_pack` 一键（豆耗待验证） |
| `llm` | ❌ 显式报错（CLI 无精细剪辑入参，承载不了 LLM 配置） | ✅ 未来主攻（MCP 精细配置出片） |

「载体」（在哪剪、烧不烧豆、是否本地）与「模式」（怎么剪、模板 vs AI 配置）是两个独立轴，
焊死在一个字段里会丢失灵活性（未来 `cli` 若开放精细参数、或 `local` 也要一键模板，都无法表达）。

### 3. `template` 现状零改动；`llm` 未实现时显式报错

与 ADR-065 决策 2 同纪律：`template` 分支 = 现有逻辑，行为完全不变；`llm`（或任何未识别值）
**显式报错**「LLM 精细剪辑尚未实现」，绝不静默回退到 `template`——回退会掩盖「配置了 llm 却
仍在模板一键」的事实。

## 理由

- **「载体」与「模式」是正交决策**：`clip_backend` 已回答「在哪剪」，`clip_mode` 回答
  「怎么剪」，两者各管各的，互不污染。
- **`template` / `llm` 对齐用户心智**：模板一键（快、不可控）vs LLM 生成配置（慢、可控、
  上限高），这一区分是后续所有剪辑选型的顶层分叉。
- **`llm` 是数据闭环的挂点**：`llm` 模式强制产出结构化 `clip_config`——每个决策（切点、
  字幕替换词、BGM 音量、封面帧、封面文案）= 一个可调参数。完播率低 → 改开头节奏参数；
  2s 跳失高 → 改封面/切点参数。数据反馈能精确映射到「改哪个参数」，而非拍脑袋。`template`
  没有这个能力（决策在黑盒里）。

## 后果

- **正**：剪辑从「载体」单轴扩展为「载体 × 模式」双轴，意图显式化；`llm` 模式为数据闭环
  提供结构化挂点；未来 `local` 实现后，`template`/`llm` 共享同一套 MCP 工具集，仅配置来源
  不同（模板内置 vs LLM 生成），切模式不改调用链。
- **负 / 风险**：config 多一个字段；`cli × llm` 是死格（当前报错），`local × template` 待
  验证（pack 豆耗未验）；`clip_backend` 与 `clip_mode` 两个字段名接近，需在 config 注释里
  明确互指以免混淆。

## 关联

- ADR-065（`clip_backend` 载体配置化，本 ADR 在其上加正交的 `clip_mode` 轴）。
- ADR-064（云 vs 本地取舍，`cli` 无精细剪辑入参的实证来源）。
- 059 能力地图（「精细 > 模板」能力层面的证据）。
- prompts/prompt-03-31-kaipai-local-vs-template-ab.md（A/B 实验，本 ADR 先固化模式语义，
  实验作为 `llm` 模式可行性的首条样本）。
- 代码：`package.py`（`package_clip` / `smartedit_args`）、`core/config.py`（`PackageConfig`）。
