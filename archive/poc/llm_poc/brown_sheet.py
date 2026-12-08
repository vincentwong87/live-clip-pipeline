from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
GAL=Path("../cache/feishu_img")
skus="101-25A23,727-XL61137,101-ZLC26813,101-CMC26165,101-ZLC26665,708-Y8896,999-6116,101-ZLC26568,959-567925X,906-99237,765-T166,955-8999Z,101-CMQ26303,101-25A19,966-C26765,101-25C30".split(",")
def font(s):
    for c in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf","/System/Library/Fonts/Helvetica.ttc"):
        if Path(c).exists(): return ImageFont.truetype(c,s)
    return ImageFont.load_default()
cols=4; cell=380; pad=8; lab=30
rows=(len(skus)+cols-1)//cols
im=Image.new("RGB",(cols*(cell+pad)+pad, rows*(cell+lab+pad)+pad),(255,255,255))
d=ImageDraw.Draw(im); f=font(22)
for i,sku in enumerate(skus):
    p=next(x for x in GAL.glob("*.jpg") if x.name.startswith(sku+"__"))
    r,c=divmod(i,cols); x=pad+c*(cell+pad); y=pad+r*(cell+lab+pad)
    t=Image.open(p).convert("RGB"); t.thumbnail((cell,cell), Image.LANCZOS)
    im.paste(t,(x+(cell-t.width)//2,y+lab+(cell-t.height)//2))
    d.rectangle([x,y,x+cell,y+lab],fill=(20,20,20)); d.text((x+6,y+3),f"{i+1:02d} {sku}",fill=(255,255,255),font=f)
im.save("material/brown_top16.jpg",quality=92); print("ok")
