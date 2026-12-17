# 011 — A-1 预筛的 gold data（含废段样片规格）

**性质**：测试资产规格（RES-010 §5.5 实测的固化）
**日期**：2026-12-11
**关联**：[RES-010](../../docs/research/010-prescreen-signal-distribution.md)、[ADR-032](../../docs/adr/032-prescreen-role-and-granularity.md)、[ADR-024](../../docs/adr/024-local-prescreen-signals.md)、`tests/`（04 单测）、05 自动化

## 用途

A-1 的判定核心是纯函数 `prescreen()`（吃信号值 + `SegmentView`，输出 `decision`）。gold data 分两层，**层次不同、用法不同**：

| 层 | 输入 | 用途 | 归属 |
|---|---|---|---|
| **纯函数级** | 信号值 → 期望 decision（**不需要视频**） | 单测 `tests/test_prescreen.py` 直接固化 | 04 |
| **端到端级** | 合成废段视频 → 期望完整判定 | 跑完整 A-1 链路比对期望 | 05（先跑生成命令产样片） |

## 一、纯函数级 gold data（已可靠固化，可直接进单测）

来自 RES-010 §5.5.3 实测，**八种情形全对**：

| # | 输入信号 | 期望 decision | 期望 reasons |
|---|---|---|---|
| 1 | 低信息占比 0.95 | `rejected` | `('P1',)` |
| 2 | 低信息占比 0.60 | `flagged` | `('F2',)` |
| 3 | 低信息占比 0（正常段） | `kept` | `()` |
| 4 | 静止占比 0.95 | `rejected` | `('P2',)` |
| 5 | 时长 10s（极短） | `rejected` | `('P3',)` |
| 6 | 2 款边界重叠 | `flagged`（永不硬淘汰） | `('F4',)` |
| 7 | 时长极短 + 低信息 + 静止（多判据） | `rejected`（**只记 1 条**） | `('P3',)`（时长优先） |
| 8 | 静止 0.60 + 低信息 0.60（多软标记） | `flagged`（**可多条**） | `('F1', 'F2')` |

> 判定顺序固定（`_judge`）：硬淘汰先判（时长 → 低信息 → 静止），再判软标记。
> #7 验证「硬淘汰只记最先命中的一条」，#8 验证「软标记可累加多条」。

## 二、端到端级 gold data（需要合成样片）

来自 RES-010 §5.5.2 实测：

| 样片 | 特征 | 期望结果 |
|---|---|---|
| **ps4** | 段01 = 0–641s，含 320s 黑屏噪点 + 321s 正常 footage | 保留 1 + 软标记 1（F2）+ 硬淘汰 0（低信息 50%，宁漏勿杀不淘汰） |
| **ps5** | 段01 = 0–351s，91% 是黑屏噪点 | 硬淘汰 1（P1）+ 软删除到 `clips/_rejected/0-351/`（clip 文件仍在 ⇒ 误杀可发现） |

> 这两个样片是「低信息信号不可替代」的端到端证据：黑屏噪点运动量 2.39 > 2.0（gap 抓不到），
> 但 YAVG 20.58 < 30（低信息抓到）。ps4 验证「半废段只软标记」，ps5 验证「全废段硬淘汰 + 软删除」。

## 三、合成样片生成规格

**已可靠**（ffmpeg lavfi 标准滤镜，可直接复用）：

| 素材 | 生成命令（示意） | 期望信号 |
|---|---|---|
| 纯黑 | `ffmpeg -f lavfi -i color=c=black:s=320x240:r=1 -t 10 out.mp4` | YAVG≈16、对比度 0 |
| 纯白 | `color=c=white:...` | YAVG≈235、对比度 0 |
| 纯灰 | `color=c=gray:...` | YAVG≈126、对比度 0 |
| 正常 | `ffmpeg -f lavfi -i testsrc=s=320x240:r=1 -t 10 out.mp4` | 都不命中 |

### 3.1 完整样片生成命令（03 现场生成，2026-12-11 固化）

⚠️ **必须用 720x1280 / 25fps**（竖屏直播的真实规格）。用小尺寸会让运动量与低信息比值对不上。
⚠️ **必须带音轨**（`sine`）—— 后续 segment 步会做音频相关的判定，缺音轨行为不一致。
⚠️ `FF` 取项目内自带的 ffmpeg（imageio_ffmpeg），不依赖系统 PATH：

```bash
FF=$(uv run python -c "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())")
mkdir -p /tmp/ps_test && cd /tmp/ps_test
```

**基础素材**（ps4 / ps5 复用）：

```bash
# A1 / C1 —— 正常动态 160s（测试图卡 + 440Hz 音轨）
for name in A1 C1; do
"$FF" -hide_banner -loglevel error -y \
  -f lavfi -i "testsrc=size=720x1280:rate=25:duration=160" \
  -f lavfi -i "sine=frequency=440:duration=160" -shortest \
  -c:v libx264 -pix_fmt yuv420p -c:a aac "$name.mp4"
done

# E —— ⚠️ 关键素材：黑屏 + 强噪点 320s
#   noise=alls=90:allf=t+u ⇒ 实测 YAVG=20.58（< dark_threshold 30 ⇒ 判暗帧）
#   同时噪点让画面「看起来在动」⇒ 运动量 2.39 > gap 阈值 2.0
#   ⇒ gap 检测抓不到，只有低信息信号能抓到（两信号正交）
"$FF" -hide_banner -loglevel error -y \
  -f lavfi -i "color=c=black:size=720x1280:rate=25:duration=320,noise=alls=90:allf=t+u" \
  -f lavfi -i "sine=frequency=440:duration=320" -shortest \
  -c:v libx264 -pix_fmt yuv420p -c:a aac E.mp4

# G —— 纯灰 10s（低信息但非暗 ⇒ 只验 flat 通道）
"$FF" -hide_banner -loglevel error -y \
  -f lavfi -i "color=c=gray:size=720x1280:rate=25:duration=10" \
  -f lavfi -i "sine=frequency=440:duration=10" -shortest \
  -c:v libx264 -pix_fmt yuv420p -c:a aac G.mp4

# H —— 正常动态 30s（ps5 用：短正常段，让黑噪点段占比冲到 91%）
"$FF" -hide_banner -loglevel error -y \
  -f lavfi -i "testsrc=size=720x1280:rate=25:duration=30" \
  -f lavfi -i "sine=frequency=440:duration=30" -shortest \
  -c:v libx264 -pix_fmt yuv420p -c:a aac H.mp4

# C —— 正常动态 320s（>300s min_style_seconds ⇒ 独立成段）
"$FF" -hide_banner -loglevel error -y \
  -f lavfi -i "testsrc=size=720x1280:rate=25:duration=320" \
  -f lavfi -i "sine=frequency=440:duration=320" -shortest \
  -c:v libx264 -pix_fmt yuv420p -c:a aac C.mp4
```

**ps4**（半废段 ⇒ 只软标记）：A1(160 正常) + E(320 黑噪点) + C1(160 正常) + G(10 灰) + C(320 正常) = 970s

```bash
printf "file 'A1.mp4'\nfile 'E.mp4'\nfile 'C1.mp4'\nfile 'G.mp4'\nfile 'C.mp4'\n" > list4.txt
"$FF" -hide_banner -loglevel error -y -f concat -safe 0 -i list4.txt -c copy ps4.mp4
```

> 段结构：段01 = A1+E+C1 = **0–641s**（320s 黑噪点 + 321s 正常 ⇒ 低信息 ≈ 50%），
> 段02 = G+C = **650–970s**（正常）。

**ps5**（全废段 ⇒ 硬淘汰 + 软删除）：H(30 正常) + E(320 黑噪点) + G(10 灰) + C(320 正常) = 680s

```bash
printf "file 'H.mp4'\nfile 'E.mp4'\nfile 'G.mp4'\nfile 'C.mp4'\n" > list5.txt
"$FF" -hide_banner -loglevel error -y -f concat -safe 0 -i list5.txt -c copy ps5.mp4
```

> 段结构：段01 = H+E = **0–351s**（320s 黑噪点 + 31s 正常 ⇒ 低信息 ≈ 91%），
> 段02 = G+C = **360–680s**（正常）。

### 3.2 跑样片的完整链路

```bash
# 1) 登记（软链，不复制大文件）
uv run python scripts/ingest_local.py --local /tmp/ps_test/ps4.mp4 --session ps4 --root /tmp/ps4_data

# 2) segment → cut → prescreen
uv run python scripts/run_step.py segment  --root /tmp/ps4_data --config config.toml --session ps4
uv run python scripts/run_step.py cut      --root /tmp/ps4_data --config config.toml --session ps4
uv run python scripts/run_step.py prescreen --root /tmp/ps4_data --config config.toml --session ps4

# 3) 查淘汰清单
cat /tmp/ps4_data/sessions/ps4/segments/prescreen.json
```

**实测期望**（03 于 2026-12-11 复现，输出与下表一致）：

| 样片 | 实测输出 | 与 §二 期望 |
|---|---|---|
| ps4 | `预筛 2 段：保留 1、软标记 1、硬淘汰 0（淘汰率 0.0%）`；段01 `[0-641s]` 低信息 50.08% ⇒ **flagged F2** | ✅ 一致 |
| ps5 | `预筛 2 段：保留 1、软标记 0、硬淘汰 1（淘汰率 50.0%）；软删除 1 段`；段01 `[0-351s]` 低信息 91% ⇒ **rejected P1** | ✅ 一致 |

> ⚠️ **ps4 的 `chat_analysis` 步会失败**（合成片 clip_01.mp4 ≈ 3GB > 上游 1024MB 上限）——
> 这是样片体积问题、不是流水线缺陷。**验 A-1 到 `prescreen.json` 为止**，别把 chat 失败算成回归。


## 四、给 04 / 05 的用法

- **04 单测**：纯函数级 gold data 直接进 `tests/test_prescreen.py` —— 构造 `PrescreenConfig` + `SegmentView` + 两个信号回调（`static_ratio_of` / `low_info_of` 返回固定值），断言 `decision` + `reasons` 与上表一致。**不依赖视频、不依赖 ffmpeg。**
- **05 自动化**：端到端级需先按 §三 跑生成命令产出样片 → `ingest_local` → `run_step segment` → 跑 A-1 → 比对 §二 的期望结果（decision + `_rejected/` 落点 + `prescreen.json` 留痕）。
