import json, sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
HERE=Path(__file__).parent; MAT=HERE/"material"; GAL=HERE.parent/"cache"/"feishu_img"
meta=json.loads((MAT/"meta.json").read_text())
codes=meta["set24"]["codes"]
inv={v:k for k,v in codes.items()}
want=sys.argv[1].split(",")
tiles=[]
for sku in want:
    p=next(x for x in GAL.glob("*.jpg") if x.name.startswith(sku+"__"))
    tiles.append((inv[sku], Image.open(p).convert("RGB")))
def font(sz):
    for c in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf","/System/Library/Fonts/Helvetica.ttc"):
        if Path(c).exists(): return ImageFont.truetype(c,sz)
    return ImageFont.load_default()
cols=3; cell=420; pad=10; lab=40
rows=(len(tiles)+cols-1)//cols
im=Image.new("RGB",(cols*(cell+pad)+pad, rows*(cell+lab+pad)+pad),(255,255,255))
d=ImageDraw.Draw(im); f=font(30)
for i,(lab_,img) in enumerate(tiles):
    r,c=divmod(i,cols); x=pad+c*(cell+pad); y=pad+r*(cell+lab+pad)
    t=img.copy(); t.thumbnail((cell,cell), Image.LANCZOS)
    im.paste(t,(x+(cell-t.width)//2,y+lab+(cell-t.height)//2))
    d.rectangle([x,y,x+cell,y+lab],fill=(20,20,20)); d.text((x+8,y+4),lab_,fill=(255,255,255),font=f)
out=MAT/f"zoom_{'_'.join(want)[:40]}.jpg"; im.save(out,quality=92); print(out)
