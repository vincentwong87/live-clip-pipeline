# 013 — A-2a 分片转写：内存根因与片长实测

**性质**：A-2a 实现期的补测取证。**只出数据，不改 02 的已定结论**（模型选型 ADR-031 / 接入方式 ADR-033 保持不变）。
**日期**：2026-12-11
**执行**：03
**关联**：[RES-012](012-asr-nondeterminism-and-hotword.md)（推理不确定性）、[ADR-031](../adr/031-asr-selection-sensevoice.md)（模型选型）、[ADR-033](../adr/033-asr-integration-method.md)（接入方式）、plan §3.3.1

---

## 0. 三句话结论

1. **整场音频一次性喂模型 = 进程被杀** —— 实测 67 分钟（4019s）音频一次性喂
   SenseVoice，进程被 **SIGKILL（退出码 137）**，零输出。根因是**特征张量常驻内存**，
   内存占用与**片长**成正比（不是与总长成正比）。
2. **片长有质量天花板** —— 600s 时输出 cps 掉到 1.8（180s 是 4.4）、
   句末标点稀疏，**长上下文下 SenseVoice 的输出被截断**。⇒ 600s 不是「更稳」，
   是「更慢更糊更费内存」。
3. **180s 是平衡点** —— 峰值 4.0GB、cps 4.4、句末标点正常；
   且必须**分片边界截断**（不是事后判重）才不丢字不重复。

---

## 1. 根因

### 1.1 现象

`run_step.py asr` 跑真实回放（`data/archive/7716544547778398996`，67 分钟）：

```
[asr] 转写 … （退出码 137 = SIGKILL）
```

SIGKILL = 进程被系统直接杀掉（无 Python 异常、无 traceback）⇒ 典型**内存耗尽**
（macOS 对超限进程的默认处置）。

### 1.2 为什么

SenseVoice 的输入是**整段音频的特征张量**（FBank），推理时**常驻内存**：

```
内存占用 ≈ 模型基线（约 2.9 GB）+ f(片长)
```

⇒ **片长是内存的唯一变量**，与音频总长无关。总长只决定跑几片。

⚠️ 这一点很反直觉：**总长 2h 不会爆内存，整场 67min 一次性喂才会爆** ——
因为后者是「一片 = 全长」。分片后每片都只有 180s，内存就被钉住了。

### 1.3 实测方法

- **机器**：Apple M1 Pro / arm64 / 32GB / macOS 27.2.1（`uname -m` + `sysctl hw.memsize`）
- **音频源**：真实回放 `data/archive/7716544547778398996/raw/7716544547778398996.mp4`
  → 抽 16k 单声道 wav（4019s / 约 123MB）
- **峰值内存**：`resource.getrusage(RUSAGE_SELF).ru_maxrss // 1024 // 1024`（MB）
  —— 进程内取样，**含模型基线**（加载完模型后约 2929MB）
- **输出质量**：`text` 字符数 ÷ 片长 = cps（字/秒）；句末标点数 = `text.count('。')`
- **复现脚本**：见 §4

---

## 2. 对照表（实测，2026-12-11）

输入音频：真实回放开头，同一模型（SenseVoice-Small）、同一 seed（42）、同一
`batch_size_s=60`、同一 `use_itn=True`，只改片长。

| 片长 | 峰值 RSS | 增量（vs 模型基线 2.9GB） | 输出字数 | cps（字/秒） | 句末标点 | 句数 | 字符级对齐 |
|---|---|---|---|---|---|---|---|
| 60s | 2.9 GB | ≈0 | 260 | 4.3 | 4 | 4 | ✅ |
| 120s | 2.9 GB | ≈0 | 555 | 4.6 | 13 | 14 | ✅ |
| **180s** | **4.0 GB** | **+1.1 GB** | **787** | **4.4** | **17** | **17** | ✅ |
| 240s | 5.5 GB | +2.6 GB | 880 | 3.7 | 12 | 12 | ✅ |
| 300s | 6.6 GB | +3.7 GB | 1161 | 3.9 | 24 | 24 | ✅ |
| 600s | **13.3 GB** | **+10.4 GB** | 1048 | **1.8** | 10 | 10 | ✅ |

**读法**：

1. **内存增量随片长近似线性**：60/120s 增量≈0（特征太小，被基线吸收），
   180s +1.1GB、300s +3.7GB、600s +10.4GB ⇒ **约 17MB / 秒片长**。
2. **600s 的输出字数比 300s 还少**（1048 vs 1161）⇒ **输出被截断**，不是「内容变少」。
3. **cps 在 240s 起开始下滑**（4.4 → 3.7）⇒ 质量拐点在 180–240s 之间。
4. **600s 占 32GB 机器的 41%** ⇒ 单片就吃掉四成内存，多进程并行直接不可行。

⇒ **180s = 平衡点**：内存增量可控（+1.1GB）、cps 处于峰值（4.4）、
标点与句级切分正常。

⚠️ **600s 不是「更稳」** —— 早期注释写的「600s ≈ 19MB wav ⇒ 稳」是**错的**
（已于 2026-12-11 修正，见 `config.toml` 与 `AsrConfig.chunk_seconds` docstring）。

---

## 3. 分片边界：为什么不重叠就会丢字

### 3.1 朴素做法的问题

片与片**不重叠**时，跨界的句子会被切成两半：前半句在片 N 末尾（被截断），
后半句在片 N+1 开头（丢了主语）。⇒ 文本缺内容。

### 3.2 重叠 + **片内截断**（当前实现）

**重叠**：相邻片重叠 `overlap_seconds`（默认 15s）⇒ 跨界句在两片里都被完整识别。

**关键：不要事后判重，要在片内就截断。**

实现（`src/liveclip/asr.py` 的 `transcribe_chunks`）：

```
第 k 片覆盖 [k·step, k·step + chunk]，step = chunk - overlap
本片只保留 end ≤ step 的字符 ⇒ 内容截止到「下一片起点」
```

⇒ **各片内容天然不交叠**，跨界句只归下一片，**不重复也不丢字**。

⚠️ **为什么不能靠事后判重**：实测三种判据都不可靠 ——
- 「文本相同」：两片的识别文本**不完全相同**（上下文不同 ⇒ 措辞有出入）
- 「起点相同」：跨界句的**起点不同**（被切碎的前半句 vs 完整句）
- 「时间区间交叠」：说话节奏快时**正常的相邻句**也只隔 0.06s ⇒ 误删一半文本

**截断是唯一可靠的做法** —— 依据是字符级时间戳，不是猜。

### 3.3 字符级时间戳对齐（前置依赖）

片内截断要求**字符 ↔ 时间戳**严格对齐。⚠️ FunASR 的 `timestamp` 字段与
`text` **不逐字对齐**（实测 787 字 ↔ 747 个时间戳）⇒ 直接用会让对齐失败。

**正确来源是 `words` 字段**（747 项 ↔ 747 个时间戳，严格对齐），但它把
英文**按字母拆开**（`hello` → `h`/`e`/`l`/`l`/`o`）。

⇒ 实现（`_align_char_timestamps`）：把 `words` 里连续英文字符合并成单词，
再与 `text` **去掉空格后的字符串**做等值校验（实测 **8/8 片全等**），
然后按 token 的**字符数**消费文本、整词共享同一时间区间。

---

## 4. 复现命令

### 4.1 片长对照（本文 §2 的表）

```bash
cd /Users/vincent/WorkBuddy/spaces/2026_12_05_23-41-35

# 抽 16k 单声道 wav（真实回放）
uv run python - <<'EOF'
import sys; sys.path.insert(0,'src')
from pathlib import Path
from liveclip.asr import extract_audio
extract_audio(Path('data/archive/7716544547778398996/raw/7716544547778398996.mp4'), Path('/tmp/full.wav'))
EOF

# 逐档测峰值 RSS 与输出质量
uv run python /tmp/chunk_bench.py
```

`/tmp/chunk_bench.py` 的核心：

```python
import resource, numpy as np, torch, sys

sys.path.insert(0, "src")
from pathlib import Path
from liveclip.asr import (
    read_wav_16k_mono,
    strip_rich_tags,
    _align_char_timestamps,
    _build_sentences,
)
from liveclip.glossary import load_glossary
from funasr import AutoModel


def rss():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024 // 1024


arr, sr = read_wav_16k_mono(Path("/tmp/full.wav"))
m = AutoModel(model="iic/SenseVoiceSmall", disable_update=True, log_level="ERROR")
g = load_glossary()
print("BASE model RSS", rss(), "MB")
for sec in [60, 120, 180, 240, 300, 600]:
    torch.manual_seed(42)
    r = m.generate(
        input=arr[: int(sec * sr)], batch_size_s=60, use_itn=True, output_timestamp=True
    )[0]
    st = strip_rich_tags(r["text"])
    al = _align_char_timestamps(st, r.get("words"), r.get("timestamp") or [])
    sents = _build_sentences(st, r.get("timestamp") or [], g, r.get("words"))
    print(
        f"BENCH sec={sec} peakRSS={rss()}MB textlen={len(st)} "
        f"cps={len(st) / sec:.2f} periods={st.count('。')} nsents={len(sents)} "
        f"aligned={'OK' if al else 'FAIL'}"
    )
EOF
```

### 4.2 整场转写（分片模式）

```bash
uv run python scripts/run_step.py asr --root /tmp/a2b_test --config config.toml --session real001
```

### 4.3 复现 SIGKILL（不推荐，会被杀）

把 `config.toml` 的 `chunk_seconds` 改成一个大值（如 `4200`），
再跑 4.2 ⇒ 进程被 SIGKILL（退出码 137）。

---

## 5. 证据强度

| 结论 | 强度 | 依据 |
|---|---|---|
| 整场一次性喂 ⇒ SIGKILL | **强** | 真实回放实测，退出码 137，无 traceback |
| 内存增量与片长近似线性 | **强** | 6 档实测，60→600s 单调 |
| 180s 是 cps 峰值档 | **中** | 单条真实音频的 6 档对比；换音频后拐点可能小幅移动 |
| 600s 输出被截断 | **强** | 600s 输出字数（1048）**少于** 300s（1161），且 cps 腰斩 |
| 事后判重不可靠 | **强** | 三种判据各失败一次（见 §3.2），均实测 |
| 字符级对齐靠 `words` 字段 | **强** | 8/8 片 `words` ↔ `timestamp` 严格等长且等值 |

⚠️ **未覆盖**：多进程并行的内存叠加（未测）；GPU 推理路径（本机无 CUDA，
模型回退 CPU）；非中文语音（`words` 合并逻辑对英文/数字的边界未系统验证）。

---

## 6. 对 02 的影响（**待 02 判断，本文档不自行决策**）

- **分片长度是否进配置**：当前是 `config.toml` 的 `chunk_seconds`（可调）。
  02 若认为「片长」属于**实现细节不应由用户调**，可决定是否收敛为常量。
- **重叠长度 15s 的依据**：来自「主播长句可达 30s+」的观察，
  但**未测「15s 重叠对句级准确率的影响」** ⇒ 02 可决定是否要专项验证。

---

## 7. 不在本文档范围

- **换模型 / 换接入方式**：ADR-031 / ADR-033 已定，不在本文范围。
- **云端 ASR 对照**：DashScope key 缺失，**未跑**（RES-012 §3 同此状态）。
- **字幕烧字（A-4）**：不在本文范围。
