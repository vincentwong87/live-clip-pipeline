# ADR-065：出片剪辑载体配置化（clip_backend）

**状态**：proposed
**日期**：2026-12-30

## 背景

ADR-064 定了「出片包装暂不整体切换本地」，并把「本地开拍 Mac 端」留作 BGM 音量控制的候选，
卡在 T-064-1（草稿文件格式验证）。进一步取证发现：开拍本地 MCP（`@actionstudio/kaipai-mcp`）
要求桌面版 **1.2.20+**，当前机器是 **1.2.10**，连接器无法启用——**本地验证被版本阻塞**，
只能等官方全量发布。用户定：先把「剪辑载体」做成配置项（现状 cli、未来 local），不阻塞主线。

## 决策

### 1. 剪辑载体收敛为一个配置项 `clip_backend`

`config.toml` 的 `[steps.package]` 段加 `clip_backend`，枚举两个值：

- `cli`（默认，现状）—— `kaipai smartedit` 云剪辑，行为**完全不变**。
- `local`（未来值）—— 开拍本地 MCP 剪辑，**当前未实现**。

### 2. 当前只实现 cli；配置 local 时显式报错，不静默 fallback

`package_clip` 入口读 `clip_backend`：`cli` 走现有路径；`local`（或任何未识别值）**显式报错**
「本地剪辑载体尚未实现」，绝不静默回退到 cli——回退会掩盖「配置了 local 却仍在烧豆」的事实。

### 3. 不做完整 backend 抽象层

local 载体的接口契约（MCP 工具 / 参数 / 导出豆耗）**尚未探明**（卡版本），现在抽 backend
接口层是「提前抽象」——抽出来的接口大概率对不上真实 MCP。本轮只做「声明式配置项 + 未实现
报错」，未来 local 契约验证后，再在报错处接上实现，`clip_backend` 字段本身不变。

## 理由

- **版本阻塞是硬事实**：1.2.10 < 1.2.20，MCP 连不上，本地验证无法推进，配置项是当前能做的
  「表达意图 + 留挂点」的最轻形式。
- **「声明式占位」≠「提前抽象」**：只加一个枚举字段 + 一个报错分支，不引入 backend 接口 / 多态，
  零行为变化（cli 分支 = 现有逻辑），未来切换成本低。
- **不静默 fallback 是安全红线**：若配置了 local 却静默回退 cli，会出现「以为在本地剪辑省豆、
  实际仍在烧豆」的隐蔽错误，与「不静默丢」纪律同源。

## 后果

- **正**：剪辑载体从「硬编码」变成「配置声明」，未来切本地不改调用代码；意图显式化。
- **负 / 风险**：config 多一个字段；`local` 值当前纯占位（配了就报错），可能给人「已支持」的
  错觉——用报错文案明确「尚未实现」来对冲。

## 关联

- ADR-064（云 vs 本地取舍；T-064-1 草稿格式验证被版本阻塞暂停）。
- ADR-012（开拍默认编辑路线）。
- 代码：`package.py`（`package_clip` / `smartedit_args`）、`core/config.py`（`PackageConfig`）、
  `scripts/run_package.py`（`load_step_config("package", PackageConfig)`）。
- prompts/prompt-03-30-kaipai-mcp-validation.md（本地 MCP 验证，等版本解锁后执行）。
