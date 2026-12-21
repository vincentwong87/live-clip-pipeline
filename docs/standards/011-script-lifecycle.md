# STD-011 — 脚本生命周期（`scripts/` 只放正式 CLI，一次性取证脚本落 `archive/spikes/`）

**状态**：accepted（2026-12-20）
**日期**：2026-12-20
**用途**：给所有设计/实现/取证任务的目录落点规则 —— 一个 `.py` 该放哪、受不受门禁约束、怎么转正。
**依据**：用户 2026-12-20 定。起因：12 个 `spike_*.py` 以「可复现留档」入库 `scripts/`（commit `e556ba4`），导致 CI lint 被一次性脚本打红（77 mypy + 54 ruff + 13 format）；用户指出「`scripts/` 语义 = 正式 CLI 产物，一次性脚本不该放那里」。
**关联**：[STD-010](010-carrier-independence.md)（CLI 是能力载体 —— 本文件定义哪些 CLI 算正式产物）｜[STD-002](cross-cutting-and-testing.md)（测试分层与门禁）｜[STD-008](008-git-workflow.md)（提交纪律）

---

## 0. 一句话

> **`scripts/` = 正式交付的 CLI 入口，受全部静态/测试门禁；一次性取证/探针脚本不进 `scripts/`，直接落 `archive/spikes/`，不受门禁约束、不保证可运行。**

---

## 1. 目录边界

| 位置 | 是什么 | 门禁 | 生命周期 |
|---|---|---|---|
| `src/liveclip/` | 正式库代码 | ruff + mypy(strict) + pytest | 长期维护 |
| `scripts/` | **正式 CLI 入口**（`run_*.py` / `apply.py` / `probe_media.py` / `record_*.py` / `check_*.py` 等，当前 31 个） | ruff + mypy(strict) + pytest（部分被 tests importlib 加载） | 长期维护；改行为须同步测试 |
| `docs/research/` | 调研**文档**（证据/结论，`*.md`） | check_docs（断链/孤儿） | 结论可过期，过期须标注 |
| `archive/spikes/` | **一次性取证脚本**（写结论那次用的探针/实验，当前 13 个 `spike_*.py`） | ❌ 不跑 ruff / mypy / pytest | **write-only 终态**，留档备查 |
| `archive/` 其他 | 历史 PoC（如 `probe_replay_url.py`） | ❌ 同上 | 同上 |

**判定问句**：这个脚本会被正式流水线 / 人日常调用吗？
- 是 → `scripts/`（正式 CLI，补类型注解，过门禁）；
- 否（只为某次调查取证、产出已进 `docs/research/` 或 ADR）→ `archive/spikes/`。

---

## 2. 硬规则

1. **正式能力只进 `scripts/` / `src/`，一律过全部门禁**（ruff check、ruff format、mypy strict、单测）。
2. **一次性取证/探针脚本不入 `scripts/`**：直接写进 `archive/spikes/`（或随 `docs/research/<编号>-*.md` 一起入库时落在 `archive/spikes/`，文档里引用路径）。
3. **禁止用「忽略 `scripts/` 门禁」替代分目录**：`scripts/` 下是 31 个正式 CLI（STD-010 的唯一真源），且 `tests/test_orchestration.py` 等用 `importlib` 直接加载 `scripts/run_*.py`。整目录放宽 ruff/mypy 等于放过编排层。
4. **从 `archive/spikes/` 转正**：要被正式链路采用时，迁入 `scripts/`（薄 CLI）或 `src/liveclip/`（可复用逻辑），**补齐类型注解 + 单测 + 过全部门禁**；不得反向把离线依赖/一次性假设带进正式代码。
5. **归档区不维护**：`archive/` 下代码不随 API 演进保活（PyAV/依赖升级后报错属正常）；要复现按**当时 commit + 当时输出目录**（如 `data/spike/...`）运行，或把需要的逻辑重写进正式代码。
6. **新增目录前先问**：现有 `scripts/`（正式）/ `archive/spikes/`（一次性留档）/ `docs/research/`（证据文档）三处够不够？够就不新建（如 `res/` 之类的新层会增加门禁与索引维护成本）。

---

## 3. 为什么这样分（边界收益）

- **门禁边界 = 语义边界**：`pyproject.toml` 里 ruff `extend-exclude = ["archive", ...]`、mypy `files = ["src", "scripts", "tests"]`、pytest `testpaths = ["tests"]` —— 放 `archive/spikes/` 的脚本天然脱门禁，**不需要任何额外 exclude 配置**；放 `scripts/` 的必定受检。
- **位置即规则**：新人（含 AI 会话）看目录就知道这段代码「要不要过 strict mypy / 能不能直接跑」，避免再出现「取证脚本混进 `scripts/` 把 CI 打红」。
- **不把「一次性」误伤成「正式」**：也避免反向错误 —— 为过门禁给一次性脚本硬补类型而不再能复现原实验。

---

## 4. 历史与变更

- **2026-12-20 首次应用**：13 个 `spike_*.py` 从 `scripts/` `git mv` 到 `archive/spikes/`；同步更新 `pyproject.toml` 注释、`plan.md` 与 `timeline.py` 的路径引用；`scripts/` 仅保留 31 个正式 CLI 入口，CI lint 恢复绿。
