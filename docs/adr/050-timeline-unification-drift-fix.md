# ADR-050 — 时间轴统一（漂移修复：逐片 offset 映射）+ 封面 `-loop 1`

**状态**：accepted
**日期**：2026-12-18
**关联**：spec 003 §9（B-1/B-2 bug fix 清单，本 ADR 补 B-3）｜[ADR-014](014-cover-burn-first-frame.md)（封面烧首帧，bug② 是恢复其设计意图）｜[ADR-004](004-replay-download-route.md)（`fetch_hls` 是漂移产生点）｜取证三连：`data/spike/drift/survey.md`（场间一致性）→ `data/spike/two-bug-verify/FINDINGS.md`（adtstoasc 证伪 + 封面根因）→ `data/spike/two-bug-verify/linear.md`（单场内线性度）

## 背景

dense 取证（取证 1）附带发现：`raw.mp4` 容器时间轴与 ASR 解码音频轴存在 0.5% 线性漂移（60 分钟处错 ~9s，50 分钟处 ~15s），且 2.0 已产出的 `group24_素材.mp4` 已实测内容错位 8.9s。三步取证把机制钉死：

1. **场间一致性**（survey）：两场因子 1.00512 vs 1.005265，接近但非恒定常数 → 不能硬编码系数。
2. **adtstoasc 证伪**（two-bug-verify 验证 1）：4 个变体（base/adtstoasc/genpts/both）md5 全同，漂移在**源 TS 分片的 HE-AAC PTS 间距本身**，不在「缺 bsf」。
3. **单场内非线性**（linearity）：漂移是「**每个 ts 分片边界叠加 ~+24ms 台阶**」的阶梯式累积（777 边界合计 +18.78s，扣非边界 −1.50s + 首帧 offset 0.352s = 17.634s，精确等于容器−解码差），**不是全场平滑线性**。全局仿射拟合 `pts = 1.005042·decoded + 0.5196s` 的残差 std 0.131s、极差 −0.301~+0.262s（系统性摆动，非噪声）。

同时（two-bug-verify 验证 2）钉死了**独立于漂移的 bug②**：音画错位 448ms 的根因是**封面 jpg 没加 `-loop 1`，只出 1 帧（33ms）**，不是设计的 15 帧 0.5s。

## 决策

### 决策 1：bug① 修法 = 逐片 offset 映射（C′），否决 A 与 C

| 方案 | 精度 | 代价 | 结论 |
|---|---|---|---|
| A 重编码治本 | 根治 | 慢（1h HEVC 重编码 10–30min CPU）+ 有损（直播源低清再压一次） | ❌ 否决 |
| C 全局因子换算 | ±0.3s 残差 | 最小 | ❌ 否决（残差 > 句切点 150ms 边距容差） |
| **C′ 逐片 offset 映射** | **帧级（<42.7ms）** | 中（一次性的 offset 表生成） | ✅ 采用 |

**依据**：linearity 实测「片内帧间隔恒定（2047 样本）、只有片边界有台阶」⇒ 片内是干净线性，逐片补偿边界台阶后误差回到帧级，远优于 C 全局因子的 ±0.3s。

### 决策 2：offset 表在下载合并后一次性生成，落 `raw/<id>.mp4.timeline.json`

- **产出时机**：`fetch_hls` 的 concat 完成后立即生成（**副产品，非每次切分重扫**）。`raw/<id>.mp4` 的 offset 是其固有属性，下载后算一次即可，切分层多次复用。
- **数据来源**：① 每个 ts 片的音频包数（demux `seg_*.ts` 数包，零解码成本；`.parts/` 默认保留）→ 真实解码累计区间；② concat 后 `base.mp4` 音频流逐帧 PTS → 每个片边界的容器 PTS。两件事 linearity 脚本已跑通，是现成方法。
- **schema 草案**（实现细节交 03）：

```json
{
  "session_id": "…",
  "sample_rate": 48000,
  "samples_per_frame": 2048,
  "parts": [
    {"index": 0, "decoded_start_s": 0.0, "pts_start_s": 0.352, "pts_end_s": 4.11},
    {"index": 1, "decoded_start_s": 4.11, "pts_start_s": 4.134, "pts_end_s": 8.22}
  ]
}
```

- **换算**：任意 `decoded_s` → 定位到 `part i`（`decoded_start_i ≤ decoded_s < decoded_start_{i+1}`）→ 片内线性插值 `pts = pts_start_i + (decoded_s − decoded_start_i) × (pts_end_i − pts_start_i) / (part 时长)`。片内线性 ⇒ 误差 < 一帧。

### 决策 3：换算注入点 = 切点计算的最后一环，统一换算函数

所有「音频轴时间戳 → 容器 PTS」的换算集中在**切点计算最后一环**，由单一函数 `to_container_pts(decoded_s, timeline)` 完成：

| 调用点 | 现状问题 | 修法 |
|---|---|---|
| `subclip.py`（续切） | dense 绝对秒 = 容器起点 + 音频相对，混合轴 | 相对秒过 `to_container_pts` 再传给 `cut_range` |
| `trim15concat.py`（精剪） | 15s 窗口基于音频句时间戳 | 窗口两端过 `to_container_pts` |
| `analyze.py`（LLM 相对秒） | `relative = sentence.start − segment.start`（音频−容器） | relative 秒过换算，喂 LLM 的伪相对秒也对 |

**边界**：`gap.py` 段边界用 `pts_time`（容器轴），与 `cut.py` 的 `-ss`（容器轴）**自洽，不换算**——需要换算的只是「从 ASR 句时间戳（音频轴）出发」的切点。

### 决策 4：bug② 修法 = 封面输入加 `-loop 1`

`burn.py` 的 `build_cover_burn_args` 中，封面输入 `-i cover` 改为 `-loop 1 -i cover`，让静态 jpg 循环出满 30fps×0.5s = 15 帧，恢复 ADR-014 设计意图的 0.5s 封面卡。附带消解三个症状：封面卡只闪 33ms / 开场前 0.5s 画面超前 / 结尾视频先停音频多播 447.7ms。

**连带（实现时实测，03 上报、02 采纳）**：封面补回 15 帧后成片视频 = 15 + 原片 1454 帧 = 1469 帧（48.9667s，30fps 帧网格），而原片 probe 时长 48.948s（视频流元数据本就少报 ~19ms）⇒ `burn_cover` 的 `duration_delta = +0.019s`。**原容差 0.01s 比 30fps 一帧（33.3ms）还紧** ⇒ 修复后的正确产物必被误拒。故 `burn_cover` 默认容差 **0.01 → 0.05s**（≈1.5 帧，仍拦得住「时长明显变化」）。根因：旧 bug 时成片视频比音频短、容器时长由音频决定，才「碰巧」让 `duration_delta≈0` 蒙混过这个本已设错的容差。

### 决策 5：bug① + bug② 合并为「时间轴族 bug fix」编号 B-3

两者同属「时间轴/音画错位」族，一起定、一起交 03 实现。B-1（分辨率）/ B-2（成片<15s）已定案，B-3 是第三个。

## 后果

**正**：漂移修复从「重编码（慢+有损）」降级为「下载后一次性算一张 offset 表 + 切点查表换算」，代价极低且精度帧级；封面 `-loop 1` 是干净的一行修复，恢复 ADR-014 设计意图；三个时间轴 bug（内容错位 + 音画错位）一次性关闭。

**负**：`fetch_hls` 增加「生成 timeline.json」一步（纯 IO，几秒量级）；切分层引入「读 timeline + 换算」的新依赖，切分必须在 timeline.json 存在后进行（老场次需补生成或降级到不换算）。

**中性/诚实边界**：C′ 只换算「音频轴→容器轴」，隐含假设「源流音画同步」。视频轨与音频轨的漂移量有 0.01% 微小差异（1.00512 vs 1.00502），在句级切点（150ms 边距容差）下可忽略，且音画不同步的真根因已被决策 4 的 `-loop 1` 修复，故本 ADR 不单独处理该 0.01% 差异。

## 验证方式

1. 修复后对场 1 `7719888801599179541` 重跑续切，比对 `group24_素材.mp4` 的内容起点是否回到 transcript 标注时间（±0.1s 内）；
2. 对场 2 `7716544547778398996` 用新 timeline 换算切点，人工抽检切点是否落到正确句边界；
3. 封面烧帧后 probe 成片，音画差应回到 burn 前的 <20ms，且封面卡时长为 0.5s。
