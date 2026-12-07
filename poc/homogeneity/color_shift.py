"""验证「拍摄 vs 直播录屏的颜色差异」对相似度的破坏力。

用户质疑：商品图是专业拍摄（白底/棚拍），直播录屏是手机+直播间灯光，
颜色会有差异 —— 这个方案是不是没救了？

本实验无法用真直播帧（还没有回放），所以用**模拟色偏**做压力测试：
对同一批商品图施加直播常见的色彩扰动，看颜色指纹相似度掉多少。

⚠️ 局限（务必一起读）：
- 8x8 粗指纹**主要就是颜色**。所以它对色偏**极度敏感**，会**高估**破坏力。
  真实 768 维 embedding 含纹理/结构信息，抗色偏能力应显著更强。
- 模拟色偏 ≠ 真实直播色偏（真实还含压缩、暗部噪点、色带）。
- 本实验测的是「同图 + 色偏」的自相似度下降，不是「跨款判别力」。
⇒ 本实验只能回答「色偏会不会让同一张图认不出自己」，
  不能回答「色偏后还能不能区分不同款」。后者需真实回放。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

FFMPEG = "/Users/vincent/WorkBuddy/spaces/2026_12_05_23-41-35/.venv/lib/python3.12/site-packages/imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v9.0"
HERE = Path(__file__).resolve().parent
GRID = 8


def fp(img: str, vf: str) -> list[float] | None:
    cmd = [FFMPEG, "-v", "error", "-i", img, "-vf",
           f"{vf},scale={GRID}:{GRID}:flags=area",
           "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        raw = subprocess.run(cmd, capture_output=True, timeout=60, check=True).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    if len(raw) < GRID * GRID * 3:
        return None
    vec = [b / 255.0 for b in raw[: GRID * GRID * 3]]
    norm = sum(v * v for v in vec) ** 0.5
    return [v / norm for v in vec] if norm > 0 else None


def cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


# 直播常见的色彩扰动（ffmpeg 滤镜模拟）
PERTURB = {
    "无（基线）": "null",
    "暖光 +偏红黄": "colorbalance=rs=0.15:gs=0.05:bs=-0.15:rm=0.12:gm=0.03:bm=-0.12",
    "强暖光 +偏黄": "colorbalance=rs=0.25:gs=0.12:bs=-0.25:rm=0.20:gm=0.10:bm=-0.20",
    "偏冷（冷白光）": "colorbalance=rs=-0.15:bs=0.15:rm=-0.12:bm=0.12",
    "过曝 +25%": "eq=brightness=0.12:contrast=1.15:saturation=1.1",
    "欠曝 -25%": "eq=brightness=-0.12:contrast=0.9:saturation=0.9",
    "饱和度 -40%（灰蒙蒙）": "eq=saturation=0.6",
    "饱和度 +40%（过艳）": "eq=saturation=1.4",
    "对比度 -30%": "eq=contrast=0.7",
    "暖光+欠曝（最差组合）": "colorbalance=rs=0.20:bs=-0.20:rm=0.15:bm=-0.15,eq=brightness=-0.10:contrast=0.85:saturation=0.8",
}

# 预处理：对抗色偏的候选手段
FIX = {
    "灰世界白平衡": "colorchannelmixer=rr=0.9:gg=1.0:bb=1.1",
    "直方图均衡(CLAHE)": "eq=contrast=1.0,unsharp=5:5:0.5",
    "饱和度归一": "eq=saturation=1.0",
}


def main() -> int:
    recs = json.loads((HERE / "sample.json").read_text(encoding="utf-8"))
    paths = [r["path"] for r in recs]
    base = [fp(p, "null") for p in paths]
    print(f"样本 {len(paths)} 张\n")

    print("=== A. 色偏对「同一张图认不出自己」的影响 ===")
    print("（自相似度 = 原图 vs 加色偏后的同一张图；越低=破坏越大）\n")
    print(f"{'扰动':<26} {'自相似度均值':>12} {'最小':>8} {'<0.95 张数':>10}")
    print("-" * 60)
    base_ok = [b for b in base if b]
    self_sims: dict[str, list[float]] = {}
    for name, vf in PERTURB.items():
        fps = [fp(p, vf) for p in paths]
        sims = [cos(b, f) for b, f in zip(base, fps, strict=True) if b and f]
        if not sims:
            print(f"{name:<26} 失败")
            continue
        self_sims[name] = sims
        mean = sum(sims) / len(sims)
        print(f"{name:<26} {mean:>12.4f} {min(sims):>8.4f} "
              f"{sum(1 for v in sims if v < 0.95):>7}/{len(sims)}")

    print("\n=== B. 色偏后「跨款相似度」怎么变（判别力是否被压缩）===")
    print("（跨款均值越高=不同款越难区分；关键看它与自相似度的差距）\n")
    print(f"{'扰动':<26} {'跨款均值':>10} {'自相似':>10} {'差距':>8}")
    print("-" * 58)
    for name, vf in PERTURB.items():
        fps = [f for f in (fp(p, vf) for p in paths) if f]
        if len(fps) < len(paths):
            continue
        cross = [cos(fps[i], fps[j])
                 for i in range(len(fps)) for j in range(i + 1, len(fps))]
        cm = sum(cross) / len(cross)
        sm = sum(self_sims.get(name, [0])) / max(1, len(self_sims.get(name, [1])))
        print(f"{name:<26} {cm:>10.4f} {sm:>10.4f} {sm-cm:>8.4f}")

    print("\n=== C. 预处理能否救回自相似度 ===")
    worst = "暖光+欠曝（最差组合）"
    wvf = PERTURB[worst]
    print(f"最差扰动：{worst}\n")
    print(f"{'预处理':<26} {'自相似度均值':>12} {'vs 未处理':>10}")
    print("-" * 52)
    raw = self_sims.get(worst, [])
    if raw:
        rmean = sum(raw) / len(raw)
        print(f"{'（不处理）':<26} {rmean:>12.4f} {'—':>10}")
        for name, fvf in FIX.items():
            fps = [fp(p, f"{wvf},{fvf}") for p in paths]
            sims = [cos(b, f) for b, f in zip(base, fps, strict=True) if b and f]
            if not sims:
                continue
            m = sum(sims) / len(sims)
            print(f"{name:<26} {m:>12.4f} {m-rmean:>+10.4f}")

    print("\n=== D. 灰度化后还剩多少判别力（颜色完全不可靠时的下界）===")
    print("（若直播色偏严重到颜色不可用，灰度化是最后的退路）\n")
    gray = [f for f in (fp(p, "hue=s=0") for p in paths) if f]
    if len(gray) == len(paths):
        cross = [cos(gray[i], gray[j])
                 for i in range(len(gray)) for j in range(i + 1, len(gray))]
        cross.sort()
        n = len(cross)
        print(f"灰度跨款均值 {sum(cross)/n:.4f}  中位 {cross[n//2]:.4f}  "
              f"最大 {cross[-1]:.4f}")
        print(f"（对比彩色整图基线：均值 0.8808 / 中位 0.9315 / 最大 0.9999）")
        hi = sum(1 for v in cross if v > 0.995)
        print(f"灰度 >0.995 对数: {hi}/{n}（彩色基线 3/153）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
