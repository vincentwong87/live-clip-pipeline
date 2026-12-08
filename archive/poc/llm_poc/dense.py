import imageio_ffmpeg, subprocess, io
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
FF=imageio_ffmpeg.get_ffmpeg_exe()
v=Path.home()/"Downloads"/"20261207-115043.mp4"
def font(s):
    for c in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf","/System/Library/Fonts/Helvetica.ttc"):
        if Path(c).exists(): return ImageFont.truetype(c,s)
    return ImageFont.load_default()
tiles=[]
for i in range(24):
    t=i*1.0+0.5
    p=subprocess.run([FF,"-v","error","-ss",f"{t:.2f}","-i",str(v),"-frames:v","1","-f","image2pipe","-vcodec","png","-"],capture_output=True,check=True)
    tiles.append((f"{t:.1f}s", Image.open(io.BytesIO(p.stdout)).convert("RGB")))
cols=8; cell=200; pad=6; lab=26
rows=(len(tiles)+cols-1)//cols
im=Image.new("RGB",(cols*(cell+pad)+pad, rows*(cell+lab+pad)+pad),(255,255,255))
d=ImageDraw.Draw(im); f=font(18)
for i,(lab_,img) in enumerate(tiles):
    r,c=divmod(i,cols); x=pad+c*(cell+pad); y=pad+r*(cell+lab+pad)
    t=img.copy(); t.thumbnail((cell,cell), Image.LANCZOS)
    im.paste(t,(x+(cell-t.width)//2,y+lab+(cell-t.height)//2))
    d.rectangle([x,y,x+cell,y+lab],fill=(20,20,20)); d.text((x+5,y+3),lab_,fill=(255,255,255),font=f)
im.save("material/dense_B.jpg",quality=92); print("ok")
