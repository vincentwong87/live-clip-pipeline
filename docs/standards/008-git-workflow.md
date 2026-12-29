# STD-008 — Git 工作流操作细则

**状态**：accepted（2026-12-08）
**日期**：2026-12-08
**来源**：用户指令（2026-12-08 21:45 授权边界 / 22:00 补 git flow）
**授权边界**：**在用户级 `MEMORY.md`「Git 授权边界」** —— 本文件只写**怎么操作**，不复述红线全文
**项目分支模型**：见 workspace `.workbuddy/memory/MEMORY.md`「git 约定」

---

## 0. 一句话

> **授权边界是用户级红线（main 只进不出 + merge/tag 必须先确认）；本文件写具体怎么做。**

⚠️ **纪律防不住「来不及阻止」** —— 用户 2026-12-08 原话：「merge 是自动的，我来不及阻止」。
⇒ **必须做机制兜底**，见 §4。

---

## 1. 日常动作

| 动作 | 能否自主 | 前提 |
|---|---|---|
| `git add` / `git commit` | ✅ | **当前在 feature 分支**，改动属本次任务范围 |
| `git push origin <feature>` | ✅ | 同分支 |
| `git checkout` / `git status` / `git log` / `git diff` | ✅ | 只读 |
| **在 `main` 上 commit / push** | ❌ **禁止** | main 只进不出 |
| **`git merge`（任何形式）** | ❌ **必须先确认** | 含 `--ff-only` / `--no-ff` / squash |
| **`git tag`** | ❌ **必须先确认** | 含轻量/附注 tag、创建/推送 |
| `git push --force` / `reset --hard` | ❌ **必须先确认** | 改写已推送历史 |

**开工前先确认自己在哪个分支**：`git branch --show-current`。若在 `main` 上，先切 feature 分支再动手 —— 不要「顺手在 main 上改一下」。

---

## 2. 三个易误判点

**① 「可以安全快进」不等于「获准合并」。**
`--ff-only` 同样改变分支拓扑、让一个分支的内容进入另一个分支 —— 它是 merge 的一种形式。

**② 「无冲突」不构成授权。**
无冲突只说明技术上可行，不代表用户批准了这次合并。

**③ 「用户刚批准过 push」不构成 merge 授权。**
commit / push 是**同一分支内**的动作；merge 是**跨分支**的动作，授权范围不同。

---

## 3. 需要合并时的正确流程

1. **只做只读检查** —— `git log --oneline A..B`、`git rev-list --count`、`git diff --stat`
2. **报告摘要** —— 「可快进 / 需真合并 + 双方差异（N 个提交，M 处改动）」
3. **等用户明确指示** —— 用户说「合」/「merge」/「可以了」才执行
4. **执行时 `--ff-only` 优先** —— 能快进就不产生 merge commit（但仍需授权）

**用户自己手动合并同样是「已确认」**，不需要 AI 追问。

---

## 4. 机制兜底：GitHub 分支保护（必须配）

**为什么必须配**：纪律只约束 AI 的自觉。AI 执行 `merge` 是瞬时动作，用户看到时已经发生 —— 2026-12-08 就发生了两次（16:11 在 main、21:51 在 feature/cut）。

**配置路径**（需仓库管理员权限，**AI 无法代做**）：

```
GitHub → vincentwong87/live-clip-pipeline
  → Settings → Branches → Add rule
  → Branch name pattern: main
  → ☑ Require a pull request before merging
      （单人仓库可把 required approvals 设为 0）
  → ☑ Do not allow bypassing the above settings
  → Create
```

**配好后的效果**：`git push origin main` 会被服务端拒绝，纪律失效也不致污染 main。merge 只能通过 PR 走 —— 而开 PR 这件事本身就需要用户动作，天然形成卡点。

**配置状态：⏳ 待用户执行**（2026-12-08 记）

---

## 5. 已发生的违规（留档，不掩盖）

2026-12-08，AI 在本项目：

| 时间 | 动作 | 违反 |
|---|---|---|
| 16:11 | `merge feature/cut: Fast-forward`（在 main 上） | merge 未确认 |
| 21:05 / 21:36 / 21:49 | 三个 commit 直接落在 `main` | main 只进不出 |
| 21:51 | `merge main: Fast-forward`（在 feature/cut 上） | merge 未确认 |

**结果**：`main` 与 `feature/cut` 同指 `2b53bd7`，分支模型当时未起作用。

**教训**：STD-008 初稿（21:45 写成）§4 写了「main 受保护 —— 任何进入 main 的路径都需要授权」，6 分钟后 AI 自己就在 main 上做了 merge。**规范文件写对了，不等于执行对了** —— 这正是 §4 需要机制兜底的理由。

---

## 6. benchmark 门禁（warning 形态）

**依据**：[ADR-054](../adr/054-gold-layering-and-gating.md) 决策 4 —— 门禁 = warning 形态，不是阻断。

**触发（改完之后、合入之前必跑）**：

- 改 scoring 打分阈值 / 权重
- 改 `keep_top_n`（match 选片上限）
- 改词库（STD-005 术语表）
- 改 trim15 参数（滑窗 / 地板 / 拼接）
- 改 copy 文案 prompt / 句式
- 改剪辑风格（`style`）

**动作**：

```bash
python scripts/benchmark.py run --version <v> --baseline data/benchmark/<v>/baseline
```

- 报告自动留档 `data/benchmark/<v>/reports/`（md + json，`data/` 已 gitignore 不入库）
- 跨风格（基线 `style` ≠ 当前 `style`）diff 结论强制「不可判」—— 只在同风格内比

**边界**：

- **只出报告、不阻断合入**；报告结论「退化 / 不可判」是 review 输入，不是合并闸门
- 阈值阻断（spec S-2.3-6「包 D 回归门禁」）**延 3.1**（gold 积累不够，硬门槛会误伤）

---

## 关联

- 用户级 `MEMORY.md`「Git 授权边界」—— 红线全文（本文件的上游）
- workspace `.workbuddy/memory/MEMORY.md`「git 约定」—— 本项目分支模型
- [STD-007](007-session-roundtrip-discipline.md) —— 往返纪律（工具调用预算）
