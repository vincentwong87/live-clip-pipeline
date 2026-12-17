# ADR-033 — ASR 生产接入方式：funasr 路线（supersede ADR-011 决策 4 的 llama.cpp）

**状态**：accepted
**日期**：2026-12-11
**关联**：[ADR-011](011-style-boundary-detection.md) 决策 4、[ADR-031](031-asr-selection-sensevoice.md)、A-2a（ASR 转写接入，plan §6.2）

## 背景

ADR-011（2026-12-07）决策 4 定「ASR 接入方式 = llama.cpp 预编译二进制 + SenseVoice q8（零 torch）」，并**明确否决**「ASR 用 Python `funasr` 包」（理由：torch venv 约 1.3GB + macOS/Py3.13 版本钉死风险）。

但 ADR-031（2026-12-11）的 Q41 选型实测，03 **实际用的是 funasr 路线**（`uv run --no-project --with funasr --with torch --with torchaudio`），模型 `iic/SenseVoiceSmall`（936MB），跑出了选型依据的全部数据。llama.cpp 路线**从未被实测**。

两个 ADR 对「ASR 怎么接」说法冲突，A-2a 开工前必须澄清，否则 03 无法确定用哪条路线。

## 决策

1. **A-2a 生产接入用 funasr 路线**（`funasr` + `torch` + `torchaudio`），模型 `iic/SenseVoiceSmall`。
2. **llama.cpp 零 torch 路线降级为「待验证优化项」**：若日后验证 llama.cpp 跑 SenseVoice q8 的专名准确率不低于 funasr 路线，再替换（换取 venv 干净的收益）。

## 依据

| 路线 | 实测状态 | 专名准确率（N-8 硬门槛） |
|---|---|---|
| funasr + torch（ADR-031 实测） | ✅ 已跑通，数据全（25 正词 / 残留 0 / RTF 0.034 / 毫秒级句边界） | 已验证 |
| llama.cpp + q8（ADR-011 决策 4） | ❌ 从未实测 | **未知** |

**核心依据**：专名准确率是 spec N-8 硬门槛，funasr 路线是唯一有实测数据支撑的路线。llama.cpp 的 q8 量化模型（254MB）相对 funasr 完整模型（936MB）有损，专名准确率是否受影响**未知**——在「专名准确率」这个最不能赌的维度上，不能押在未验证的路线。

**对 ADR-011「funasr 污染 venv」担忧的回应**：测量阶段用 `uv run --no-project --with ...` 临时环境，不污染主 venv；生产进 pyproject 的 torch 依赖确为真实代价（1.3GB），但这是**本地一次性安装**，且可用独立 uv 环境/tool 隔离，非致命。

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| torch 依赖进 pyproject（venv 约 1.3GB） | 相对 llama.cpp 零 torch 是净增 | 本地一次性；ADR-001 两问（依赖进 pyproject）届时过；如需隔离可用独立 uv tool |
| 放弃 ADR-011 决策 4 的「二进制入库免疫上游改名」 | llama.cpp 二进制入库是 ADR-011 的附加收益 | funasr 走 PyPI/modelscope 标准分发，上游改名风险低于 ADR-011 当时担心的场景（当时 FunAudioLLM→QwenAudio 抢注） |

## supersede

- **ADR-011 决策 4**（llama.cpp 接入方式）：被本 ADR 取代。ADR-011 其余决策（可配置空档检测、ASR 不进阶段一）不受影响。

## 不在本 ADR 范围内

- **hotword 是否启用**：ADR-031「最可能错的地方」的可验证子任务，A-2a 落地时验证。
- **llama.cpp 路线的实测**：不阻塞，作为后续优化项单独评估。
