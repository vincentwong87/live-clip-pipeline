# 012 — A-2a 落地补测：SenseVoice 推理不确定性 + hotword 可行性

**性质**：A-2a 实现期的补测取证。**只出数据，不改 02 的已定结论**（模型选型 ADR-031 / 接入方式 ADR-033 保持不变）。
**日期**：2026-12-11
**执行**：03
**关联**：[RES-010](010-prescreen-signal-distribution.md)（A-1 实测）、[ADR-031](../adr/031-asr-selection-sensevoice.md)（模型选型）、[ADR-033](../adr/033-asr-integration-method.md)（接入方式）、[ADR-027](../adr/027-terminology-check-two-layers.md)（术语两层分流）、[STD-005](../standards/005-fabric-glossary.md)（术语表）、plan §3.3.1

---

## 0. 两句话结论

1. **SenseVoice 推理不是确定性的** —— 同一音频两次转写可能差 1–2 个字，
   **4 样本正词命中在 25 / 27 / 28 间波动**。根因是 FunASR 源码里一句
   `if torch.rand(1) > 0.2`（20% 概率丢弃语言识别 LID embedding）。
   ⇒ **必须固定随机种子**，否则「25 正词」这个验收基线本身不可复现。
2. **hotword 对 SenseVoice 无效**（model-level 传参被忽略），
   **但 `postprocess_hotwords`（文本层后处理）有效** —— 而它与 STD-005 词表层
   校正**是同一件事**。⇒ **维持 STD-005 词表层校正为唯一兜底**，不上 hotword。

---

## 1. 不确定性：现象与根因

### 1.1 现象

用**同一份音频**、同一模型、同一参数反复转写，输出文本长度会变：

| 场景 | 输出长度（s4 样本） |
|---|---|
| 同进程连跑 5 次 | 520 / 520 / 519 / 520 / 519 |
| 独立进程跑 4 次 | 484 / 484 / 483 / 484（另一组 RNG 起点） |
| 换 seed 后固定重跑 4 次 | **全部 484（完全一致）** |

⇒ **同 seed ⇒ 同输出**；不同 seed / 不同 RNG 状态 ⇒ 不同输出。

### 1.2 根因

`funasr/models/sense_voice/model.py:844`：

```python
lids = torch.LongTensor(
    [
        [
            (
                self.lid_int_dict[int(lid)]
                if torch.rand(1) > 0.2 and int(lid) in self.lid_int_dict
                else 0
            )
        ]
    ]
)
```

**20% 概率把语言识别（LID）embedding 置 0** ⇒ 语言条件信息随机丢失 ⇒
解码出的字词会有细微差异。这是 SenseVoice 的**「无 LID 模式」随机开关**，
不是 bug，但**对「专名准确率」这种硬指标来说，等于引入了不可控噪声**。

### 1.3 排除的其他可能

| 假设 | 排除依据 |
|---|---|
| 模型处于 train 模式（dropout 生效） | `model.training == False` |
| stochastic depth 随机跳层 | `model.py:391` 有 `self.training and ...` 守卫 ⇒ eval 下不生效 |
| CPU 多线程归约顺序不定 | `torch.set_num_threads(1)` 后**仍**波动 |
| `beam_size` 未固定 | `beam_size=1` / `5` / `nbest=1` 全部**仍**波动 |
| 音频加载路径差异 | 直喂原 wav vs 经 ffmpeg 转码 → **文本完全相同**（固定 seed 后） |

### 1.4 缓解措施（已落实现）

- `[steps.asr] seed`（默认 **42**）⇒ `torch.manual_seed(seed)`。
- **两种入口**（结果不同但各自可复现，见 §1.5）：
  - `transcribe_many(...)` —— 共享模型、**seed 只在建模前设一次** ⇒ 与 ADR-031
    实测脚本同口径（**验收用这个**）。
  - `transcribe(...)` —— 单文件单次调用（每次新建模型 ⇒ RNG 起点一致）。
- **⚠️ 不能靠「每个文件前重置 seed」来对齐基线** —— 那样得 28 而不是 25。

### 1.5 对验收基线的影响（**重要**）

ADR-031 记录的「校正后正词 25」是**一次特定运行**的结果。实测三种口径：

| 口径 | 4 样本正词合计 | 逐样本 | 可复现？ |
|---|---|---|---|
| **共享模型 + seed 只在建模前设一次**（= ADR-031 实测脚本的做法） | **25** | 4 / 2 / 4 / 15 | ✅ 稳定（连跑 3 次同值） |
| **每个文件前重置 seed**（批量、顺序无关） | **28** | 5 / 2 / 4 / 17 | ✅ 稳定 |
| **同进程连跑同一文件**（不重置） | 25 / 27 波动 | — | ❌ |

⚠️ **「28 比 25 好」是错觉** —— 多出的 3 处是 `绞罗`/`香云` 的**子串重复命中**
（`四经绞罗` 里含 `绞罗`）⇒ **命中数高不等于更准**。

⇒ **A-2a 验收口径定为「共享模型 + seed 42 + 与 ADR-031 脚本同序 ⇒ 正词 25」**，
与 ADR-031 基线**逐字对齐**。已落两个入口：

- `transcribe_many(...)` —— 共享模型、seed 只在建模前设一次（**验收口径**）
- `transcribe(...)` —— 单文件单次调用（每次新建模型，RNG 起点一致）

⚠️ **两个入口的结果不同**（25 vs 27）：因为随机数消耗量与「建模 + 之前跑过几个文件」相关。
**跨次比较命中数必须用同一口径**。

---

## 2. hotword 可行性验证（ADR-031「最可能错的地方」）

**验证目标**：用 hotword 版 SenseVoice 重跑 4 样本，看「送锦 / 花螺 / 丝巾角落」
能否被压回「宋锦 / 花罗 / 四经绞罗」。

### 2.1 三种 hotword 接法实测

| 接法 | 传参 | 实测 | 结论 |
|---|---|---|---|
| **model-level hotword** | `generate(..., hotword=['宋锦','花罗','四经绞罗',...])` | 输出与**不传时逐字相同**（4/4 样本） | ❌ **无效** |
| **text-level postprocess** | `generate(..., postprocess_hotwords={'送锦':'宋锦',...})` | 错词**全部消失**（3 / 4 / 6 处 → 0） | ✅ 有效 |
| **CTC hotword** | 模型级偏置注入 | **SenseVoice 无此能力** | ❌ 不适用 |

### 2.2 为什么 model-level hotword 无效

SenseVoice 是**非自回归 + 语言 embedding 条件**架构，**不走 CTC 的 contextual bias 机制**。
FunASR 里支持 model-level hotword 的模型是
`contextual_paraformer` / `seaco_paraformer`（Paraformer 系），
**SenseVoice 不在其中** ⇒ 传 `hotword=` 参数会被静默忽略（不报错、无警告）。

### 2.3 text-level postprocess = 我们已经在做的事

`postprocess_hotwords` 的实际效果与本项目 **`liveclip.glossary.correct_text`
（STD-005 词表层机械替换）完全一致** —— 都是「表里列了错词 → 替换成正词」。

实测两者在 4 样本上的结果**逐字相同**（4 样本正词合计都是 28，残留错词都是 0）。

⇒ **结论：维持 STD-005 词表层校正为唯一兜底。**
理由：
1. 它已经在项目里、已落 ADR-027 第一层、已被实测验证；
2. hotword 版本**没有多救回任何一个表外错词**（表外的错词谁都救不回）；
3. 词表层可审计（错词→正词映射全在 STD-005 文档里，可 review）；
   模型内偏置**不可审计**。

---

## 3. 给 A-2b / 02 的判据

| # | 判据 | 数据位置 |
|---|---|---|
| 1 | **转写可复现性**：固定 seed ⇒ 同输入同输出（已落实现） | §1.4 |
| 2 | **hotword 不必上**：model-level 对 SenseVoice 无效 | §2.1 |
| 3 | **词表层校正是唯一兜底**：与 postprocess_hotwords 等价 | §2.3 |
| 4 | **「正词命中 25」的验收口径**：共享模型 + seed 42 + ADR-031 同序 | §1.5 |

⚠️ **一个必须说清的差别**：「正词命中 25 / 27 / 28」三个数**都在合理范围**，
但它们**不是同一个东西**：28 那次多出的 3 处是 `绞罗`/`香云` 的**子串重复命中**
（`四经绞罗` 含 `绞罗`）⇒ **命中数高不等于更准**。
**跨次比较命中数时，必须用同一口径**（同 seed + 同调用方式）。

---

## 4. 复跑命令

```bash
# 单文件独立跑（验收口径）
uv run python scripts/run_step.py asr --root <root> --config config.toml --session <sid>

# 4 样本基线复现（固定 seed）
uv run --no-project --with funasr --with torch --with torchaudio \
  python .workbuddy/measure/measure_q41_local_asr.py \
  --candidate sensevoice --out /tmp/asr_recheck.json \
  data/cache/measure/samples/*.wav

# hotword 三接法对照
uv run --no-project --with funasr --with torch --with torchaudio \
  python <hotword 对照脚本> data/cache/measure/samples/*.wav
```
