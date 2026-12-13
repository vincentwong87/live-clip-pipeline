# 03 交接：出片 dry-run 预览（0 豆，先不烧豆）

## 背景

ADR-038「选片后 LLM 视觉一次调用（款号前置 + 封面帧）」已闭环，验收全过。
下一步是**出片**：把最终候选剪成成片 + 配封面 + 走开拍包装。

**用户已拍板两件事**：
1. 最终成片 **4 条**：group 42、15、03、22（03 衬衫「应该没上架」也先留着，出片备用）
2. 节奏：**先 dry-run 预览**，看过成片/封面方案后，再决定烧豆

## 你要做的：产出一份「0 豆预览包」，不烧任何豆

本任务**只做本地 ffmpeg + 打印 prompt**，不调开拍 chat 出图、不提交 smartedit。
全部 0 豆、0 LLM 成本（match 补跑除外，见下）。

---

## 第一步（前置）：补跑 15 / 03 的 match 三合一

`match_result.json` 目前只有 42/22/18（上次验收只跑了 `--only-styles 42,22,18`），
**15 和 03 缺封面帧号**。补跑拿封面帧：

```bash
.venv/bin/python scripts/run_step.py match --root data --session s25 --only-styles 15,3
```

- 目的：拿到 15 / 03 的 `cover_frame`（封面帧号）+ 顺手二次确认 03 衬衫是不是真「无匹配」
- 成本：MiniMax 订阅内 ≈ 0，可以跑
- 已知锚点：42 = F44(43.0s)、22 = F38(37.0s)

## 第二步：本地 trim 4 条成片（0 豆）

按用户目视口径，从**组素材开头剪掉 N 秒**：

| 组 | 素材 | 剪前 N 秒 | 剪后起点（全场） | 备注 |
|---|---|---|---|---|
| 42 | `group42_素材.mp4` | **15s** | 3736.5s | 前 15s 空镜（人和衣服都不在镜头） |
| 15 | `group15_素材.mp4` | **10s** | 1444.8s | 前 10s 信息密度低（≈卖点起点 1443.7s） |
| 03 | `group03_素材.mp4` | **3s** | 554.4s | 前 3s 不在镜头 |
| 22 | `group22_素材.mp4` | **0s** | 2105.3s | 不剪，直接复用 |

**输出命名**：`data/recut/s25/group{id}_成片.mp4`

参考命令（`-ss` 放 `-i` 后 = 精确 seek + 重编码，保证剪点不因关键帧对齐偏移）：
```bash
FF=.venv/lib/python3.12/site-packages/imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v9.0
"$FF" -i data/recut/s25/group42_素材.mp4 -ss 15 \
  -c:v libx264 -preset veryfast -crf 20 -c:a aac -b:a 128k \
  -y data/recut/s25/group42_成片.mp4
```
（15 用 `-ss 10`、03 用 `-ss 3`；22 直接 `cp group22_素材.mp4 group22_成片.mp4`）

## 第三步：抽 4 张封面参考帧（0 豆）

用 match 的 `cover_frame` 帧号，从**原素材**抽对应秒的帧（不是从 trim 后的成片抽）：

| 组 | 封面帧 | 秒 |
|---|---|---|
| 42 | F44 | 43.0s |
| 22 | F38 | 37.0s |
| 15 / 03 | 第一步补跑 match 后取 | — |

**输出**：`data/recut/s25/group{id}_封面.jpg`

## 第四步：打印封面 prompt（0 豆，不真调开拍）

用 `liveclip.cover.build_cover_prompt`（复用 `copy.json` 三行文案 + 术语表），
把 4 条的封面 prompt 文本打印出来存一份 `data/recut/s25/封面prompt预览.md`，
**只打印不调开拍**（`generate_cover` 会烧 15 豆，这轮不碰）。

---

## 产出清单（给我回看 + 用户预览）

1. 4 条 trim 成片：`data/recut/s25/group{42,15,03,22}_成片.mp4`
2. 4 张封面参考帧：`data/recut/s25/group{42,15,03,22}_封面.jpg`
3. 封面 prompt 文本：`data/recut/s25/封面prompt预览.md`
4. 15/03 的 match 结果（封面帧 + 03 是否真无匹配）

## 边界（硬约束）

- **不烧豆**：不调 `generate_cover`（15 豆/次）、不提交 `smartedit`（8 豆/次）
- **不写正式 step**：这轮是「手搓预览验证方案」，先别把出片做成正式 step / 改 run_package CLI
  （等用户确认方案后，再决定是否配置化、接组素材）
- **不写测试**（04/05 的活）
- **release/V2.0 分支** commit/push，不碰 main
- 裁剪秒数这轮硬编码在脚本里即可（42:15 / 15:10 / 03:3 / 22:0），
  是否进配置等方案确认后再说，别提前搭脚手架

## 验收

- 4 条成片时长正确（42≈44.9s、15≈48.6s、03≈62.1s、22=74.7s）
- 封面参考帧抽的是原素材对应秒、不是 trim 后成片
- 全程开拍余额不变（929 豆）、MiniMax 除 15/03 match 外无其他调用
