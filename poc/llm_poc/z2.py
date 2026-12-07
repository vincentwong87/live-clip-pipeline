import json
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
GAL=Path("../cache/feishu_img")
skus=["101-ZLC26512","101-ZLC26523","101-25A23","727-XL61137","101-ZLC26665"]
def font(s):
    for c in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf","/System/Library/Fonts/Helvetica.ttc"):
        if Path(c).exists(): return ImageFont.truetype(c,s)
    return ImageFont.load_default()
cols=5; cell=340; pad=8; lab=30
im=Image.new("RGB",(cols*(cell+pad)+pad, (cell+lab+pad)+pad),(255,255,255))
d=ImageDraw.Draw(im); f=font(20)
for i,sku in enumerate(skus):
    p=next(x for x in GAL.glob("*.jpg") if x.name.startswith(sku+"__"))
    x=pad+i*(cell+pad); y=pad
    t=Image.open(p).convert("RGB"); t.thumbnail((cell,cell), Image.LANCZOS)
    im.paste(t,(x+(cell-t.width)//2,y+lab+(cell-t.height)//2))
    d.rectangle([x,y,x+cell,y+lab],fill=(20,20,20)); d.text((x+6,y+4),sku,fill=(255,255,255),font=f)
im.save("material/five.jpg",quality=92); print("ok")
