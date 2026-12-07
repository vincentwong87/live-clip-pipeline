"""验证「剔除背景能否降低相似度」——裁中心区域 vs 整图，对比颜色指纹。

用户主张：剔除背景变白底图再算相似度。
本实验用「中心裁 50%」近似「抠主体」，量化背景对 8x8 粗指纹的贡献。

注意：8x8 粗指纹**恰好是测背景贡献的合适工具**（背景就是低频颜色布局），
这与 P-3 里「粗指纹不能测款式」的限制正好相反 —— 两种用途，结论强度不同。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

FFMPEG = "/Users/vincent/WorkBuddy/spaces/2026_12_05_23-41-35/.venv/lib/python3.12/site-packages/imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v9.0"
HERE = Path(__file__).resolve().parent
GRID = 8


def fingerprint(img: str, crop: str | None) -> list[float] | None:
    vf = f"crop={crop}," if crop else ""
    vf += f"scale={GRID}:{GRID}:flags=area"
    cmd = [FFMPEG, "-v", "error", "-i", img, "-vf", vf,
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


def stats(fps: list[list[float]]) -> tuple[float, float, float, int, int]:
    sims = [cos(fps[i], fps[j])
            for i in range(len(fps)) for j in range(i + 1, len(fps))]
    sims.sort()
    n = len(sims)
    return (sum(sims) / n, sims[n // 2], sims[-1],
            sum(1 for v in sims if v > 0.995), n)


def main() -> int:
    recs = json.loads((HERE / "sample.json").read_text(encoding="utf-8"))
    paths = [r["path"] for r in recs]
    print(f"样本 {len(paths)} 张\n")

    variants = {
        "整图": None,
        "中心裁 60%": "iw*0.6:ih*0.6:(iw-iw*0.6)/2:(ih-ih*0.6)/2",
        "中心裁 40%": "iw*0.4:ih*0.4:(iw-iw*0.4)/2:(ih-ih*0.4)/2",
        "上半 60%": "iw:ih*0.6:0:0",
        "下半 60%": "iw:ih*0.6:0:ih*0.4",
    }

    print(f"{'方案':<12} {'均值':>8} {'中位':>8} {'最大':>8} {'>0.995':>10}")
    print("-" * 52)
    results: dict[str, tuple[float, float, float, int, int]] = {}
    for name, crop in variants.items():
        fps = [fp for fp in (fingerprint(p, crop) for p in paths) if fp]
        if len(fps) < len(paths):
            print(f"{name}: 失败 {len(paths)-len(fps)} 张，跳过")
            continue
        mean, med, mx, hi, n = stats(fps)
        results[name] = (mean, med, mx, hi, n)
        print(f"{name:<12} {mean:>8.4f} {med:>8.4f} {mx:>8.4f} {hi:>5}/{n}")

    print("\n=== 裁剪相对整图的变化（均值越低=差异越大=越有判别力）===")
    base = results.get("整图")
    if base:
        for name, (mean, med, mx, hi, n) in results.items():
            if name == "整图":
                continue
            print(f"  {name:<12} 均值 {mean-base[0]:+.4f}  "
                  f"中位 {med-base[1]:+.4f}  >0.995 对数 {hi-base[3]:+d}")

    # 裁剪后最相似对是否仍是尺码表
    for name in ("整图", "中心裁 40%"):
        crop = variants[name]
        fps = [(fingerprint(p, crop), i) for i, p in enumerate(paths)]
        fps = [(f, i) for f, i in fps if f]
        sims = sorted(
            ((cos(fps[a][0], fps[b][0]), fps[a][1], fps[b][1])
             for a in range(len(fps)) for b in range(a + 1, len(fps))),
            reverse=True,
        )
        print(f"\n=== {name}：最相似 4 对 ===")
        for s, i, j in sims[:4]:
            print(f"  {s:.4f}  {recs[i]['sku']}  <->  {recs[j]['sku']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
