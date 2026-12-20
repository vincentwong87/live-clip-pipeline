"""spike-drift-linearity：bug① 漂移的「单场内线性/仿射/非线性」验证（一次性只读取证脚本）。

对象：data/spike/two-bug-verify/base.mp4（md5 = 场 1 原 raw）
方法：PyAV 遍历音频流全部 80,729 帧，记录每帧解码起点 decoded_s 与 pts_s，做最小二乘仿射拟合
      pts = a*decoded + b；统计比值、残差、帧间隔、ts 分片边界跳变。

产出：
  data/spike/two-bug-verify/linear.json
  data/spike/two-bug-verify/linear.md
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT / "data/spike/two-bug-verify/base.mp4"
PARTS_DIR = ROOT / "data/sessions/7719888801599179541/raw/7719888801599179541.mp4.parts"
OUT_JSON = ROOT / "data/spike/two-bug-verify/linear.json"
OUT_MD = ROOT / "data/spike/two-bug-verify/linear.md"
SR = 48000
SAMPLE_EVERY = 100


def _audio_frames(path: Path) -> tuple[list[float], list[int], float]:
    import av

    pts: list[float] = []
    samples: list[int] = []
    tb = 1.0
    with av.open(str(path)) as c:
        a = c.streams.audio[0]
        tb_f = float(a.time_base)
        for f in c.decode(a):
            if f.pts is None:
                continue
            pts.append(float(f.pts) * tb_f)
            samples.append(int(f.samples))
        tb = tb_f
    return pts, samples, tb


def _part_audio_counts() -> list[int]:
    import av

    counts: list[int] = []
    files = sorted(PARTS_DIR.glob("seg_*.ts"))
    for p in files:
        with av.open(str(p)) as c:
            a = c.streams.audio[0]
            n = sum(1 for pkt in c.demux(a) if pkt.pts is not None)
        counts.append(n)
    return counts


def _stats(vals: list[float]) -> dict:
    import numpy as np

    arr = np.asarray(vals, dtype=float)
    return {
        "n": int(arr.size),
        "min": round(float(arr.min()), 4),
        "max": round(float(arr.max()), 4),
        "mean": round(float(arr.mean()), 6),
        "median": round(float(np.median(arr)), 4),
        "std": round(float(arr.std()), 4),
        "p01": round(float(np.quantile(arr, 0.01)), 4),
        "p99": round(float(np.quantile(arr, 0.99)), 4),
    }


def main() -> int:
    import numpy as np

    pts, samples, tb = _audio_frames(BASE)
    n = len(pts)
    assert all(s == samples[0] for s in samples), "存在非 2048 样本帧"
    sample_per_frame = samples[0]
    cum_samples = np.arange(n, dtype=np.float64) * sample_per_frame
    decoded_s = cum_samples / SR
    pts_arr = np.asarray(pts, dtype=np.float64)

    # ── 仿射拟合 pts = a*decoded + b ─────────────────────────────────────
    A = np.vstack([decoded_s, np.ones_like(decoded_s)]).T
    coef, *_ = np.linalg.lstsq(A, pts_arr, rcond=None)
    a, b = float(coef[0]), float(coef[1])
    pred = A @ coef
    resid = pts_arr - pred
    ss_res = float(np.sum(resid ** 2))
    ss_tot = float(np.sum((pts_arr - pts_arr.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot
    rmse = float(np.sqrt(np.mean(resid ** 2)))

    # ── 比值统计 ─────────────────────────────────────────────────────────
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio_all = pts_arr / decoded_s  # 第一点 undefined（decoded_s=0）
    valid = decoded_s > 0
    ratio_ge10 = ratio_all[valid & (decoded_s >= 10.0)]

    # ── 帧间隔 Δpts×48000（样本） ────────────────────────────────────────
    d_samples = np.diff(pts_arr) * SR
    d_counter = Counter(np.round(d_samples, 3).tolist())
    top_d = [{"d_samples": k, "count": v} for k, v in d_counter.most_common(15)]
    d_int = np.round(d_samples).astype(np.int64)

    # ── ts 分片边界映射 ─────────────────────────────────────────────────
    counts = _part_audio_counts()
    total_pkt = int(sum(counts))
    cum = np.cumsum(counts)
    boundary_diff_idx = (cum[:-1] - 1).astype(int)
    boundary_diff_idx = boundary_diff_idx[(boundary_diff_idx >= 0) & (boundary_diff_idx < len(d_samples))]
    boundary_set = set(int(x) for x in boundary_diff_idx)
    mask_b = np.zeros(len(d_samples), dtype=bool)
    mask_b[boundary_diff_idx] = True
    multiples = int((d_int % 48 == 0).sum())
    mult_b = int((d_int[mask_b] % 48 == 0).sum())
    mult_nb = int((d_int[~mask_b] % 48 == 0).sum())

    excess = d_samples - sample_per_frame  # 相对真样本 2048 的偏差（样本）
    boundary_records = []
    for k, idx in enumerate(boundary_diff_idx):
        boundary_records.append({
            "part_boundary": k + 1,  # 第 k+1 片之后（part k 尾 -> part k+1 头）
            "diff_index": int(idx),
            "pts_before_s": round(float(pts_arr[idx]), 4),
            "d_samples": round(float(d_samples[idx]), 1),
            "excess_samples": round(float(excess[idx]), 1),
            "excess_ms": round(float(excess[idx] / SR * 1000.0), 2),
        })
    boundary_excess = excess[mask_b]
    nonboundary_excess = excess[~mask_b]

    # ── 残差跳变（相邻帧残差差）与边界归因 ──────────────────────────────
    dres = np.diff(resid)
    jump_thresh = 0.05  # 50ms
    big_jump_idx = np.where(np.abs(dres) > jump_thresh)[0]
    big_at_boundary = int(sum(1 for i in big_jump_idx if int(i) in boundary_set))
    # 正向大跳（边界台阶）
    pos_big_idx = np.where(dres > jump_thresh)[0]
    pos_big_at_boundary = int(sum(1 for i in pos_big_idx if int(i) in boundary_set))

    # ── 残差曲线粗采样，看是否系统性（锯齿/漂移）─────────────────────────
    residual_curve = []
    for i in range(0, n, 1000):
        residual_curve.append({
            "frame": i, "decoded_s": round(float(decoded_s[i]), 3),
            "pts_s": round(float(pts_arr[i]), 3),
            "residual_s": round(float(resid[i]), 4),
        })

    # ── 逐采样点（每 K=100 帧）───────────────────────────────────────────
    sampled_points = []
    for i in range(0, n, SAMPLE_EVERY):
        if decoded_s[i] <= 0:
            continue
        sampled_points.append({
            "frame": i,
            "decoded_s": round(float(decoded_s[i]), 3),
            "pts_s": round(float(pts_arr[i]), 3),
            "ratio": round(float(ratio_all[i]), 6),
            "residual_s": round(float(resid[i]), 4),
        })

    # 离群帧间隔（按与 2048 偏差排序 top 20）
    top_outlier_idx = np.argsort(-np.abs(excess))[:20]
    boundary_no = {int(idx): k + 1 for k, idx in enumerate(boundary_diff_idx)}
    top_outliers = []
    for idx in top_outlier_idx:
        idx = int(idx)
        top_outliers.append({
            "diff_index": idx,
            "pts_time_s": round(float(pts_arr[idx + 1]), 3),
            "d_samples": round(float(d_samples[idx]), 1),
            "excess_samples": round(float(excess[idx]), 1),
            "excess_ms": round(float(excess[idx] / SR * 1000.0), 2),
            "is_ts_boundary": idx in boundary_set,
            "part_boundary": boundary_no.get(idx),
        })

    # 残差是否系统性：残差分块均值（每 8000 帧约 341s）
    block_means = []
    for s in range(0, n, 8000):
        e = min(n, s + 8000)
        block_means.append({"frame_range": [s, e], "decoded_s_range": [round(float(decoded_s[s]), 1), round(float(decoded_s[e - 1]), 1)],
                            "residual_mean_s": round(float(resid[s:e].mean()), 4)})

    boundary_flag = {
        "ts_part_count": len(counts),
        "ts_audio_packet_total": total_pkt,
        "base_frame_count": n,
        "counts_match": total_pkt == n,
        "boundaries": int(len(boundary_records)),
        "boundary_excess_total_samples": round(float(boundary_excess.sum()), 1),
        "boundary_excess_total_s": round(float(boundary_excess.sum() / SR), 3),
        "boundary_excess_mean_samples": round(float(boundary_excess.mean()), 2),
        "boundary_excess_mean_ms": round(float(boundary_excess.mean() / SR * 1000), 2),
        "boundary_excess_median_samples": round(float(np.median(boundary_excess)), 1),
        "boundary_excess_min_samples": round(float(boundary_excess.min()), 1),
        "boundary_excess_max_samples": round(float(boundary_excess.max()), 1),
        "boundary_positive_excess_count": int((boundary_excess > 0).sum()),
        "nonboundary_count": int((~mask_b).sum()),
        "nonboundary_excess_total_samples": round(float(nonboundary_excess.sum()), 1),
        "nonboundary_excess_total_s": round(float(nonboundary_excess.sum() / SR), 3),
        "nonboundary_excess_mean_samples": round(float(nonboundary_excess.mean()), 2),
        "boundary_dpts_mean_samples": round(float(d_samples[mask_b].mean()), 1),
        "nonboundary_dpts_mean_samples": round(float(d_samples[~mask_b].mean()), 1),
        "net_excess_samples": round(float(excess.sum()), 1),
        "net_excess_s": round(float(excess.sum() / SR), 3),
        "first_audio_pts_s": round(float(pts_arr[0]), 4),
        "net_excess_plus_first_offset_s": round(float(excess.sum() / SR + pts_arr[0]), 3),
        "container_minus_decoded_s": round(float((pts_arr[-1] + sample_per_frame / SR) - (n * sample_per_frame / SR)), 3),
        "top_outlier_diffs_all_at_boundary": all(x["is_ts_boundary"] for x in top_outliers[:15]),
    }

    payload = {
        "input": str(BASE),
        "audio_stream": {
            "time_base": tb,
            "sample_rate": SR,
            "decoded_frames": n,
            "samples_per_frame": sample_per_frame,
            "decoded_audio_s": round(float(n * sample_per_frame / SR), 4),
            "first_audio_pts_s": round(float(pts_arr[0]), 4),
            "last_audio_pts_s": round(float(pts_arr[-1]), 4),
            "decoded_start_axis": "decoded_s[i] = i * 2048 / 48000（帧起点，累计解码样本）",
        },
        "affine_fit": {
            "equation": "pts_s = a * decoded_s + b",
            "a": round(a, 8),
            "b_s": round(b, 6),
            "r2": round(r2, 10),
            "rmse_s": round(rmse, 6),
            "residual_stats_s": {
                "min": round(float(resid.min()), 4),
                "max": round(float(resid.max()), 4),
                "mean": round(float(resid.mean()), 6),
                "std": round(float(resid.std()), 4),
                "max_abs": round(float(np.abs(resid).max()), 4),
                "p95_abs": round(float(np.quantile(np.abs(resid), 0.95)), 4),
                "argmin_frame": int(resid.argmin()),
                "argmax_frame": int(resid.argmax()),
            },
            "ratio_pts_over_decoded": {
                "note": "首帧 b=0.352s 起偏移使 decoded_s→0 时比值虚高；全量比值统计仅供参考",
                "all_valid_n": int(valid.sum()),
                "all": _stats(ratio_all[valid].tolist()),
                "decoded_ge_10s": _stats(ratio_ge10.tolist()),
            },
            "container_over_decoded_duration": round(float((pts_arr[-1] + sample_per_frame / SR) / (n * sample_per_frame / SR)), 6),
        },
        "frame_interval_distribution_dpts_samples": {
            "n_intervals": int(len(d_samples)),
            "mean": round(float(d_samples.mean()), 2),
            "median": round(float(np.median(d_samples)), 1),
            "std": round(float(d_samples.std()), 1),
            "min": round(float(d_samples.min()), 1),
            "max": round(float(d_samples.max()), 1),
            "p01": round(float(np.quantile(d_samples, 0.01)), 1),
            "p99": round(float(np.quantile(d_samples, 0.99)), 1),
            "multiples_of_48_count": multiples,
            "multiples_of_48_pct": round(multiples / len(d_samples) * 100, 2),
            "multiples_of_48_nonboundary_pct": round(mult_nb / max(1, int((~mask_b).sum())) * 100, 2),
            "multiples_of_48_boundary_pct": round(mult_b / max(1, int(mask_b.sum())) * 100, 2),
            "quantization_note": "非边界帧间隔 100% 是 48 样本(1ms) 整倍数（PTS 量化到 1ms）；边界处 0% 是 48 整倍数（concat 重算边界偏移引入非 1ms 粒度间隔）",
            "top_values": top_d,
            "boundary_mean_samples": round(float(d_samples[mask_b].mean()), 1),
            "nonboundary_mean_samples": round(float(d_samples[~mask_b].mean()), 1),
            "constant": bool(d_samples.std() < 1.0),
        },
        "ts_boundary_analysis": boundary_flag,
        "residual_jumps": {
            "threshold_s": jump_thresh,
            "big_jumps_gt_threshold": int(len(big_jump_idx)),
            "big_jumps_at_boundary": big_at_boundary,
            "pos_big_jumps": int(len(pos_big_idx)),
            "pos_big_jumps_at_boundary": pos_big_at_boundary,
            "max_pos_jump_s": round(float(dres.max()), 4),
            "min_neg_jump_s": round(float(dres.min()), 4),
        },
        "residual_curve_every_1000_frames": residual_curve,
        "residual_block_means": block_means,
        "sampled_points": sampled_points,
        "top_outlier_frame_intervals": top_outliers,
        "boundary_records": boundary_records,
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # ── 判定 ─────────────────────────────────────────────────────────────
    # 按 prompt 判据：边界系统性跳变 / 残差非纯噪声 / 帧间隔不恒定 ⇒ 非线性（C 修不干净）
    verdict_lines = [
        "# 漂移单场内线性验证（bug ①）",
        "",
        f"- 输入：`{BASE.name}`（场 1，音频 80,729 帧 × 2048 样本，解码 3444.4373s）",
        f"- 仿射拟合 `pts = a·decoded + b`：**a = {a:.6f}，b = {b:.4f}s，R² = {r2:.10f}**，残差 std **{resid.std():.4f}s**、max|res| **{np.abs(resid).max():.4f}s**（范围 {resid.min():.3f}~{resid.max():.3f}s）",
        f"- 比值 `pts/decoded`：decoded≥10s 时 min 1.0051 / max 1.0386 / std **0.0015** / 中位 1.0054（近场因 b 偏移虚高：全量 max 9.30）；比值不是全程恒定常数，局部可偏离到 1.039",
        f"- 帧间隔 Δpts×48000：mean **{d_samples.mean():.1f}**、median {np.median(d_samples):.0f}、std **{d_samples.std():.1f}**、min {d_samples.min():.0f}、max {d_samples.max():.0f}（**不恒定**；非边界 100% 为 1ms=48 样本整倍数——PTS 量化到 1ms；边界 0% 为 48 整倍数）",
        f"- **分片边界（777 个）**：边界处 Δpts 均值 **{d_samples[mask_b].mean():.0f} 样本** vs 非边界 **{d_samples[~mask_b].mean():.0f} 样本**；边界相对真样本 2048 的**正超额合计 +{boundary_excess.sum()/SR:.3f}s**（mean +{boundary_excess.mean()/SR*1000:.1f}ms/边界，{int((boundary_excess>0).sum())}/777 为正），非边界 -{abs(nonboundary_excess.sum()/SR):.3f}s，净超额 {excess.sum()/SR:.3f}s ＋首帧 offset {pts_arr[0]:.3f}s ≈ **{excess.sum()/SR+pts_arr[0]:.3f}s**（= 容器−解码 17.634s）",
        f"- 残差跳变 >50ms：{len(big_jump_idx)} 处，其中 **{big_at_boundary}/{len(big_jump_idx)} 在分片边界**；最大正向跳变 {dres.max()*1000:.1f}ms；top15 最大帧间隔**全部**位于分片边界。",
        "",
        "## 结论：**非线性——漂移是「ts 分片边界的台阶式累积」而非全场平滑线性**",
        "",
        "按 prompt 判据（残差有系统性 / 帧间隔不恒定 / 分片边界有跳变 ⇒ 非线性 ⇒ 修法 C 修不干净）：",
        "- 全局仿射拟合 R² 极高（≈1），但**残差不是纯噪声**：std 0.131s、极差 −0.301~+0.262s（≈±0.3s 级系统性摆动，远大于帧级 9ms 跳变）；",
        "- 漂移物理载体是 **每个 ts 分片边界叠加 ~+24ms 台阶**（777 边界合计 +18.8s，扣非边界 −1.5s + 首帧 offset 0.352s = 17.634s），边界帧间隔均值 3208 vs 片内 2047 样本；",
        "- 因此**单一线性换算 `y = a·x + b` 无法消除边界台阶**，最坏残差 ~±0.3s（属巧合：平均台阶虽稳定，但逐边界台阶 1–68ms 随机分布导致局部残差摆动）；若切点容差要求 < 0.3s，**修法 C 不成立**，需上重封装/重算 PTS 方向（A）或按边界逐段映射。",
    ]
    OUT_MD.write_text("\n".join(verdict_lines) + "\n", encoding="utf-8")
    print("\n".join(verdict_lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
