#!/usr/bin/env python3
"""构造 n×m 批量判定的测试材料：帧拼图 + 候选商品图拼图（匿名编号，防答案泄漏）。"""
from __future__ import annotations
import json, random, string
from pathlib import Path
import imageio_ffmpeg, subprocess
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).parent
VID = {Path.home()/"Downloads"/"20261207-115043.mp4": 24.0,
       Path.home()/"Downloads"/"20261207-115019.mp4": 132.0}
GAL = HERE.parent/"cache"/"feishu_img"
OUT = HERE/"material"; OUT.mkdir(exist_ok=True)
FF = imageio_ffmpeg.get_ffmpeg_exe()

def grab(video: Path, t: float) -> Image.Image:
    p = subprocess.run([FF,"-v","error","-ss",f"{t:.2f}","-i",str(video),
                        "-frames:v","1","-f","image2pipe","-vcodec","png","-"],
                       capture_output=True, check=True)
    import io; return Image.open(io.BytesIO(p.stdout)).convert("RGB")

def font(sz):
    for c in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/System/Library/Fonts/Helvetica.ttc"):
        if Path(c).exists():
            return ImageFont.truetype(c, sz)
    return ImageFont.load_default()

def sheet(tiles, cols, cell, label_size=26, path=None):
    rows = (len(tiles)+cols-1)//cols
    pad, lab = 8, label_size+6
    W = cols*(cell+pad)+pad
    H = rows*(cell+lab+pad)+pad
    im = Image.new("RGB",(W,H),(255,255,255))
    d = ImageDraw.Draw(im); f = font(label_size)
    for i,(label,img) in enumerate(tiles):
        r,c = divmod(i,cols)
        x = pad+c*(cell+pad); y = pad+r*(cell+lab+pad)
        t = img.copy(); t.thumbnail((cell,cell), Image.LANCZOS)
        im.paste(t,(x+(cell-t.width)//2, y+lab+(cell-t.height)//2))
        d.rectangle([x,y,x+cell,y+lab], fill=(20,20,20))
        d.text((x+6,y+3), label, fill=(255,255,255), font=f)
    if path: im.save(path, quality=92)
    return im

# ---------- 帧拼图 ----------
frames_meta = {}
for vi,(v,dur) in enumerate(VID.items()):
    key = "B" if "115043" in v.name else "A"
    tiles=[]
    for i in range(6):
        t = dur*(0.08+0.84*i/5)
        tiles.append((f"F{i+1}", grab(v,t)))
    sheet(tiles, 6, 300, path=OUT/f"frames_{key}.jpg")
    frames_meta[key]={"video":v.name,"secs":[round(dur*(0.08+0.84*i/5),2) for i in range(6)]}

# ---------- 候选拼图 ----------
all_imgs = sorted(p for p in GAL.glob("*.jpg"))
rng = random.Random(20261207)
answer_B = "101-ZLC26523"

def make_set(tag, skus, cols, cell):
    codes = {}
    pool = list(string.ascii_uppercase[:26])+[a+b for a in string.ascii_uppercase for b in string.ascii_uppercase]
    labels = pool[:len(skus)]
    rng.shuffle(labels)
    tiles=[]
    for lab,sku in zip(labels,skus):
        codes[lab]=sku
        p = next(x for x in all_imgs if x.name.startswith(sku+"__"))
        tiles.append((lab, Image.open(p).convert("RGB")))
    # 每张拼图最多 48 格，超出分页
    per = 48
    pages=[]
    for i in range(0,len(tiles),per):
        pg = OUT/f"cand_{tag}_p{i//per+1}.jpg"
        sheet(tiles[i:i+per], cols, cell, path=pg)
        pages.append(pg.name)
    return codes, pages

# set1: 24 张（含答案 B），3x8
others = [p.name.split("__")[0] for p in all_imgs if not p.name.startswith(answer_B+"__")]
rng.shuffle(others)
s24 = others[:23]+[answer_B]; rng.shuffle(s24)
c24,p24 = make_set("24", s24, 8, 230)

# set2: 全量 168 张，8 列
s168 = [p.name.split("__")[0] for p in all_imgs]
rng.shuffle(s168)
c168,p168 = make_set("168", s168, 8, 230)

meta = {"frames":frames_meta,
        "set24":{"codes":c24,"pages":p24},
        "set168":{"codes":c168,"pages":p168}}
(OUT/"meta.json").write_text(json.dumps(meta,ensure_ascii=False,indent=1))
print("frames:", [f.name for f in OUT.glob('frames_*.jpg')])
print("set24 pages:", p24, "n=",len(c24))
print("set168 pages:", p168, "n=",len(c168))
