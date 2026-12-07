"""抽 20 个 SKU 主图做同质化评估（只读，不改原图）。

做法：
1. 分层抽样 20 个 SKU（按批次分层），每个取第一张图
2. ffmpeg 缩到 8x8 rgb24 → 64 维颜色指纹（纯 stdlib，不装 numpy/PIL）
3. 两两余弦相似度 → 看同质化程度
4. ffmpeg 拼 contact sheet 供人眼复核
"""

from __future__ import annotations

import json
import random
import struct
import subprocess
import sys
from pathlib import Path

SRC = Path.home() / "Documents" / "商品图"
OUT = Path(__file__).resolve().parent
FFMPEG = "/Users/vincent/WorkBuddy/spaces/2026_12_05_23-41-35/.venv/lib/python3.12/site-packages/imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v9.0"
IMG_EXT = {".jpg", ".jpeg", ".png", ".JPG", ".JPEG", ".PNG"}
N_SAMPLE = 20
GRID = 8
SEED = 20261206


def list_skus() -> dict[str, list[Path]]:
    """按批次列出 SKU 目录。"""
    batches: dict[str, list[Path]] = {}
    for batch in sorted(p for p in SRC.iterdir() if p.is_dir()):
        skus = sorted(p for p in batch.iterdir() if p.is_dir())
        batches[batch.name] = skus
    return batches


def first_image(sku_dir: Path) -> Path | None:
    imgs = sorted(
        p for p in sku_dir.iterdir() if p.is_file() and p.suffix in IMG_EXT
    )
    return imgs[0] if imgs else None


def fingerprint(img: Path) -> list[float] | None:
    """ffmpeg 缩到 GRID x GRID rgb24，返回归一化向量。"""
    cmd = [
        FFMPEG, "-v", "error", "-i", str(img),
        "-vf", f"scale={GRID}:{GRID}:flags=area",
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    try:
        raw = subprocess.run(cmd, capture_output=True, timeout=60, check=True).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"  ! 指纹失败 {img.name}: {exc}", file=sys.stderr)
        return None
    if len(raw) < GRID * GRID * 3:
        return None
    vec = [b / 255.0 for b in raw[: GRID * GRID * 3]]
    norm = sum(v * v for v in vec) ** 0.5
    return [v / norm for v in vec] if norm > 0 else None


def mean_rgb(img: Path) -> tuple[float, float, float] | None:
    cmd = [
        FFMPEG, "-v", "error", "-i", str(img),
        "-vf", "scale=1:1:flags=area",
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    try:
        raw = subprocess.run(cmd, capture_output=True, timeout=60, check=True).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    if len(raw) < 3:
        return None
    return (raw[0] / 255.0, raw[1] / 255.0, raw[2] / 255.0)


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def main() -> int:
    batches = list_skus()
    total = sum(len(v) for v in batches.values())
    print(f"SKU 总数 {total}，批次 {list(batches)}")

    rng = random.Random(SEED)
    # 分层抽样：按批次比例分配，至少 1 个
    picked: list[tuple[str, Path]] = []
    for name, skus in batches.items():
        k = max(1, round(N_SAMPLE * len(skus) / total))
        for sku in rng.sample(skus, min(k, len(skus))):
            picked.append((name, sku))
    picked = picked[:N_SAMPLE]
    print(f"抽样 {len(picked)} 个 SKU")

    records = []
    for batch, sku in picked:
        img = first_image(sku)
        if img is None:
            print(f"  ! {sku.name} 无图片，跳过")
            continue
        fp = fingerprint(img)
        rgb = mean_rgb(img)
        if fp is None or rgb is None:
            continue
        records.append({
            "batch": batch, "sku": sku.name, "image": img.name,
            "path": str(img), "fp": fp, "rgb": rgb,
        })

    # 两两相似度
    sims = []
    for i in range(len(records)):
        for j in range(i + 1, len(records)):
            sims.append((cosine(records[i]["fp"], records[j]["fp"]), i, j))
    sims.sort(reverse=True)
    vals = [s for s, _, _ in sims]
    n = len(vals)
    print(f"\n=== 颜色指纹余弦相似度（{len(records)} 图，{n} 对）===")
    print(f"均值 {sum(vals)/n:.4f}  中位 {vals[n//2]:.4f}  "
          f"最小 {vals[-1]:.4f}  最大 {vals[0]:.4f}")
    print(f">0.995 的对数: {sum(1 for v in vals if v > 0.995)} / {n}")

    print("\n=== 最相似的 8 对 ===")
    for s, i, j in sims[:8]:
        print(f"  {s:.4f}  {records[i]['sku']}  <->  {records[j]['sku']}")

    print("\n=== 最不相似的 5 对 ===")
    for s, i, j in sims[-5:]:
        print(f"  {s:.4f}  {records[i]['sku']}  <->  {records[j]['sku']}")

    print("\n=== 平均色（按亮度排序）===")
    for r in sorted(records, key=lambda x: sum(x["rgb"])):
        rr, gg, bb = r["rgb"]
        print(f"  #{int(rr*255):02x}{int(gg*255):02x}{int(bb*255):02x}  "
              f"({rr:.2f},{gg:.2f},{bb:.2f})  {r['sku']}")

    # 落盘
    out = [{k: v for k, v in r.items() if k != "fp"} for r in records]
    (OUT / "sample.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    # 拼 contact sheet
    tiles = []
    for idx, r in enumerate(records):
        tile = OUT / f"tile_{idx:02d}.jpg"
        cmd = [
            FFMPEG, "-v", "error", "-y", "-i", r["path"],
            "-vf", "scale=320:320:force_original_aspect_ratio=decrease,"
                   "pad=320:320:(ow-iw)/2:(oh-ih)/2:color=gray",
            "-frames:v", "1", "-q:v", "3", str(tile),
        ]
        if subprocess.run(cmd, capture_output=True, timeout=120).returncode == 0:
            tiles.append(tile)
    if tiles:
        sheet = OUT / "sheet.jpg"
        cols = 5
        rows = (len(tiles) + cols - 1) // cols
        inputs: list[str] = []
        for t in tiles:
            inputs += ["-i", str(t)]
        layout = "|".join(
            f"{(i % cols) * 320}_{(i // cols) * 320}" for i in range(len(tiles))
        )
        filt = "".join(f"[{i}:v]" for i in range(len(tiles)))
        filt += f"xstack=inputs={len(tiles)}:layout={layout}:fill=gray[o]"
        cmd = [FFMPEG, "-v", "error", "-y", *inputs, "-filter_complex", filt,
               "-map", "[o]", "-frames:v", "1", "-q:v", "3", str(sheet)]
        rc = subprocess.run(cmd, capture_output=True, timeout=180).returncode
        print(f"\ncontact sheet: {sheet} (rc={rc}, {len(tiles)} 图, {cols}x{rows})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
