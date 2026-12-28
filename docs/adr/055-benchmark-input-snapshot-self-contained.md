# ADR-055 — benchmark 输入快照自包含（gold 评测不依赖生产目录）

**状态**：proposed
**日期**：2026-12-28
**关联**：[ADR-051](051-benchmark-evaluation-system.md)（benchmark 体系）｜ [ADR-054](054-gold-layering-and-gating.md)（gold 四层）｜ [STD-013](../standards/013-gold-labeling-sop.md)（标注手册）

## 背景

ADR-051 把 gold 落在 `data/benchmark/`，评测「只读生产产物」（`data/recut/`、`data/sessions/`）。这隐含一个未声明的假设：**生产产物永远留在本地**。实际不成立——`data/recut/<id>` 一旦被清理/重建（如源视频失效后重跑、目录治理 ADR-020 的直删默认），gold 就退化成孤立 key：

- L1/L2/L4 的 gold 只有 `group_id`，评测要回 `quality_score.json` / `copy.json` / `trimmed/` 找排序、文本、成片；
- L3 虽存了 `word`，但 reject_rate/typo_rate 的分母来自 `unmatched_words.json` 的计数。

**为什么是现在**：gold 正在真标（L3 已 212 词、L1 待标），尺子一旦建成却因生产目录被删而失效，损失的是人标成本，不可逆。

## 决策

### 1. 快照目录 + 显式命令

评测/复核依赖的输入，在 `data/benchmark/<version>/snapshot/<sid>/` 各存一份副本。新增子命令：

```
benchmark snapshot --version v1            # 复制该版本所有场次的输入快照
benchmark snapshot --version v1 --skip-video   # 只快照 json，跳过成片 mp4（磁盘紧张时）
```

快照文件清单（与 eval 的读取一一对应）：

| 源 | 快照落点 |
|---|---|
| `recut/<id>/scoring/quality_score.json` | `snapshot/<id>/scoring/quality_score.json` |
| `recut/<id>/scoring/unmatched_words.json` | `snapshot/<id>/scoring/unmatched_words.json` |
| `recut/<id>/match/match_result.json` | `snapshot/<id>/match/match_result.json` |
| `recut/<id>/trimmed/trim_report.json` | `snapshot/<id>/trimmed/trim_report.json` |
| `recut/<id>/quality_checklist.json` | `snapshot/<id>/quality_checklist.json` |
| `copy.json`（`l2_copy_source` 探测到的任一落点） | `snapshot/<id>/copy.json` |
| `recut/<id>/trimmed/*.mp4`（含 `_negative/`） | `snapshot/<id>/trimmed/`（`--skip-video` 跳过） |

### 2. 评测读快照优先、回退生产

`eval.run_eval` 读取输入时，**优先读 `version_dir/snapshot/<sid>/`，缺失则回退 `root/recut/<sid>` / `root/sessions/<sid>`**。回退保证旧版本（尚无快照）行为不变，读快照保证生产目录删除后评测仍可复现。

### 3. manifest 记快照路径

`SessionEntry` 增加 `snapshot` 字段（默认 `data/benchmark/<version>/snapshot/<sid>/`，旧 manifest 无此字段 → `None`）。快照路径作为约定落点，不由命令写死进 manifest，避免与 ADR-051「旧版本不可变」冲突。

### 4. 成片 mp4 默认快照

L4 gold 的判据是「看片判对错」，成片 mp4 删除后 L4 无法复核。默认快照（体积接受），`--skip-video` 供磁盘紧张场景降级——降级时 L4 复核能力随之失去，报告须标注。

## 备选与否决理由

| 方案 | 否决理由 |
|---|---|
| 把输入内容内联进 gold 文件 | gold 语义膨胀（混入「被量物」），且 L4 成片无法内联 |
| 只加依赖校验、缺失报错 | 只提前报错，不解决「删了就没了」；尺子仍不自包含 |
| 快照放独立 git 仓库 | 单人单机，沿用 ADR-051「data/ 不入库」先例，暂不需要跨机同步 |

## 代价

| 代价 | 说明 | 缓解 |
|---|---|---|
| 磁盘体积 | L4 成片 mp4 每场数十～数百 MB | `--skip-video` 降级；3.0 多场时按需清理旧版本快照 |
| 快照与生产产物可能漂移 | 快照后生产被改，快照就过时 | 快照是「钉住标注当刻」的语义，过时=有意为之；重建走 `snapshot` 重跑 |

## 最可能错的地方

1. **回退逻辑改错**——改 eval 读路径时误伤旧数据（无快照时读不到生产）。**发现方式**：无快照跑 `run`，指标须与改动前完全一致（对比 baseline）。
2. **快照不完整**——漏了某层输入，删生产后该层静默变 None。**发现方式**：`snapshot` 后删临时副本再 `run`，各层指标不得出现新 None。

## 验证方式

- 无快照跑 `run` → 指标与 baseline 一致（回退路径等价）。
- 生成快照 → 删（或改）`recut` → 再 `run` → 指标不变（读快照生效）。
- `--skip-video` 后 L4 复核能力丢失有明确标注。

## 不在本 ADR 范围内

- 快照的增量更新/去重（当前全量复制，体积够用）。
- 多标注人协作、跨机同步（ADR-051「可选增强」，3.0 再议）。
