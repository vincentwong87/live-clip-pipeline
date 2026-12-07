#!/usr/bin/env python3
"""PoC：视频帧 ↔ 商品主图 匹配，验证 FashionSigLIP 在香云纱品类上是否可用。

用法：
    .venv/bin/python match_poc.py --gallery local --videos A B

不依赖飞书（图库用本地 ~/Documents/商品图）。飞书凭据到位后换 --gallery feishu。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image

MODEL = Path(__file__).parent / "models" / "vision_model_fp16.onnx"
LOCAL_GALLERY = Path.home() / "Documents" / "商品图"
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".JPG", ".JPEG", ".PNG"}

# 本地货盘污染：这些不是商品主图（飞书表里没有，见 ADR-005 §P-3 复核）
EXCLUDE_KW = ("详情页", "尺码", "参数", "信息", "洗涤", "说明", "Thumbs")
PREFER_KW = ("白底", "主图", "挂拍", "正面")
SKIP_EXT = {".db", ".psd", ".zip", ".html", ".DS_Store"}


@dataclass
class Product:
    sku: str
    paths: list[Path] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.paths)


def pick_main_images(sku_dir: Path, limit: int = 4) -> list[Path]:
    """选主图：排除污染，优先白底/挂拍/主图，其次按文件名数字序。"""
    cands: list[Path] = []
    for p in sorted(sku_dir.rglob("*")):
        if not p.is_file() or p.suffix in SKIP_EXT or p.suffix not in IMG_EXT:
            continue
        if any(k in p.name for k in EXCLUDE_KW):
            continue
        cands.append(p)
    if not cands:
        return []

    def rank(p: Path) -> tuple[int, int, str]:
        pref = 0 if any(k in p.name for k in PREFER_KW) else 1
        depth = len(p.relative_to(sku_dir).parts)
        return (pref, depth, p.name)

    return sorted(cands, key=rank)[:limit]


def build_feishu_gallery(limit: int = 4) -> list[Product]:
    """用飞书表缓存图（poc/cache/feishu_img），不筛上架状态。"""
    cache = Path(__file__).parent / "cache" / "feishu_img"
    by_sku: dict[str, list[Path]] = {}
    for p in sorted(cache.glob("*")):
        if p.suffix not in IMG_EXT:
            continue
        sku = p.name.split("__", 1)[0]
        by_sku.setdefault(sku, []).append(p)
    return [Product(sku=k, paths=v[:limit]) for k, v in sorted(by_sku.items())]


def build_local_gallery(limit: int = 4) -> list[Product]:
    out: list[Product] = []
    for sku_dir in sorted(LOCAL_GALLERY.glob("*/*")):
        if not sku_dir.is_dir():
            continue
        paths = pick_main_images(sku_dir, limit)
        if paths:
            out.append(Product(sku=sku_dir.name, paths=paths))
    return out


def preprocess(img: Image.Image, mode: str = "squash") -> np.ndarray:
    """官方预处理：224x224 / bicubic / mean=std=0.5。

    mode="squash"  = 官方 resize_mode，直接拉伸变形（细长款会被横向拉宽）
    mode="letterbox" = 等比缩放 + 灰底 pad，不变形
    mode="crop60"  = 先中心裁 60% 再 squash（近似"裁主体"）
    """
    img = img.convert("RGB")
    if mode == "crop60":
        w, h = img.size
        cw, ch = int(w * 0.6), int(h * 0.6)
        img = img.crop(((w - cw) // 2, (h - ch) // 2, (w - cw) // 2 + cw, (h - ch) // 2 + ch))
    if mode == "letterbox":
        w, h = img.size
        s = 224 / max(w, h)
        nw, nh = max(1, int(w * s)), max(1, int(h * s))
        canvas = Image.new("RGB", (224, 224), (128, 128, 128))
        canvas.paste(img.resize((nw, nh), Image.BICUBIC), ((224 - nw) // 2, (224 - nh) // 2))
        img = canvas
    else:
        img = img.resize((224, 224), Image.BICUBIC)
    a = np.asarray(img, dtype=np.float32) / 255.0
    a = (a - 0.5) / 0.5
    return a.transpose(2, 0, 1)


class Embedder:
    def __init__(self) -> None:
        self.sess = ort.InferenceSession(str(MODEL), providers=["CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0].name

    def embed(self, imgs: list[Image.Image], mode: str = "squash", batch: int = 8) -> np.ndarray:
        vecs: list[np.ndarray] = []
        for i in range(0, len(imgs), batch):
            x = np.stack([preprocess(im, mode) for im in imgs[i : i + batch]])
            y = self.sess.run(None, {self.inp: x})[0]
            vecs.append(y)
        v = np.concatenate(vecs).astype(np.float32)
        return v / np.linalg.norm(v, axis=1, keepdims=True)


def extract_frames(video: Path, n: int) -> list[tuple[float, Image.Image]]:
    """用 ffmpeg 均匀抽 n 帧，返回 (秒, 图像)。"""
    import subprocess

    import imageio_ffmpeg

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    probe = subprocess.run([ff, "-i", str(video)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.?\d*)", probe)
    if not m:
        raise RuntimeError(f"无法解析时长: {video}")
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    out: list[tuple[float, Image.Image]] = []
    for i in range(n):
        sec = dur * (i + 0.5) / n
        raw = subprocess.run(
            [ff, "-v", "error", "-ss", f"{sec:.3f}", "-i", str(video),
             "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
            capture_output=True,
        ).stdout
        if not raw:
            continue
        import io

        out.append((sec, Image.open(io.BytesIO(raw)).convert("RGB")))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gallery", default="feishu", choices=["feishu", "local"])
    ap.add_argument("--videos", nargs="+", required=True)
    ap.add_argument("--frames", type=int, default=12)
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--modes", nargs="+", default=["squash", "crop60"])
    ap.add_argument("--limit", type=int, default=4, help="每 SKU 最多用几张主图")
    args = ap.parse_args()

    print(f"=== 构建图库（{args.gallery}）===", flush=True)
    gallery = (
        build_feishu_gallery(args.limit)
        if args.gallery == "feishu"
        else build_local_gallery(args.limit)
    )
    print(f"SKU 数: {len(gallery)}  主图总数: {sum(p.n for p in gallery)}", flush=True)
    if not gallery:
        print("图库为空", file=sys.stderr)
        return 2

    emb = Embedder()
    imgs: list[Image.Image] = []
    owner: list[int] = []
    for gi, prod in enumerate(gallery):
        for p in prod.paths:
            try:
                imgs.append(Image.open(p).convert("RGB"))
                owner.append(gi)
            except Exception as exc:  # noqa: BLE001
                print(f"  跳过 {p.name}: {exc}", flush=True)
    owner_arr = np.array(owner)
    print(f"可读主图: {len(imgs)}\n", flush=True)

    vids = [Path(v).expanduser() for v in args.videos]
    frames = {v: extract_frames(v, args.frames) for v in vids}
    for v, fr in frames.items():
        print(f"{v.name}: {len(fr)} 帧", flush=True)

    results: dict[str, dict] = {}
    for mode in args.modes:
        t0 = time.perf_counter()
        gv = emb.embed(imgs, mode)
        fv = {v: emb.embed([im for _, im in fr], mode) for v, fr in frames.items()}
        print(f"\n=== mode={mode}  图库 {len(imgs)} 张 + 帧 {sum(len(f) for f in frames.values())} 张 "
              f"耗时 {time.perf_counter()-t0:.1f}s ===", flush=True)

        for v, fr in frames.items():
            sims = fv[v] @ gv.T  # (n_frames, n_imgs)
            print(f"\n--- {v.name} ---", flush=True)
            per_frame: list[dict] = []
            for fi, (sec, _) in enumerate(fr):
                s = sims[fi]
                # 每 SKU 取其多张主图的 max
                per_sku = np.full(len(gallery), -1.0, dtype=np.float32)
                np.maximum.at(per_sku, owner_arr, s)
                order = np.argsort(-per_sku)[: args.topk]
                top = [(gallery[i].sku, float(per_sku[i])) for i in order]
                margin = top[0][1] - top[1][1]
                per_frame.append({"sec": sec, "top": top, "margin": margin})
                print(f"  {sec:6.1f}s  1st={top[0][0]:<22s} {top[0][1]:.4f}  "
                      f"2nd={top[1][0]:<22s} {top[1][1]:.4f}  margin={margin:.4f}", flush=True)

            # 汇总：Top-1 投票一致性
            votes: dict[str, int] = {}
            for pf in per_frame:
                votes[pf["top"][0][0]] = votes.get(pf["top"][0][0], 0) + 1
            ranked = sorted(votes.items(), key=lambda kv: -kv[1])
            margins = [pf["margin"] for pf in per_frame]
            print(f"  >> Top-1 投票: " + ", ".join(f"{k}×{n}" for k, n in ranked[:4]), flush=True)
            print(f"  >> margin 均值={np.mean(margins):.4f} 中位={np.median(margins):.4f} "
                  f"最小={min(margins):.4f}", flush=True)
            results.setdefault(v.name, {})[mode] = {
                "votes": ranked, "margin_mean": float(np.mean(margins)),
                "margin_median": float(np.median(margins)), "frames": per_frame,
            }

    out = Path(__file__).parent / "poc_result.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果落盘: {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
