import sys; sys.path.insert(0,'.')
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from frame_quality import score_frames, grab
import imageio_ffmpeg, subprocess, io
FF=imageio_ffmpeg.get_ffmpeg_exe()
M=Path("material")
def font(s):
    for c in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf","/System/Library/Fonts/Helvetica.ttc"):
        if Path(c).exists(): return ImageFont.truetype(c,s)
    return ImageFont.load_default()
def sheet(tiles, path, cols=6, cell=300):
    pad,lab=8,32
    rows=(len(tiles)+cols-1)//cols
    im=Image.new("RGB",(cols*(cell+pad)+pad, rows*(cell+lab+pad)+pad),(255,255,255))
    d=ImageDraw.Draw(im); f=font(24)
    for i,(lab_,img) in enumerate(tiles):
        r,c=divmod(i,cols); x=pad+c*(cell+pad); y=pad+r*(cell+lab+pad)
        t=img.copy(); t.thumbnail((cell,cell), Image.LANCZOS)
        im.paste(t,(x+(cell-t.width)//2,y+lab+(cell-t.height)//2))
        d.rectangle([x,y,x+cell,y+lab],fill=(20,20,20)); d.text((x+6,y+3),lab_,fill=(255,255,255),font=f)
    im.save(path,quality=92)
def full(v,t):
    p=subprocess.run([FF,"-v","error","-ss",f"{t:.3f}","-i",str(v),"-frames:v","1","-f","image2pipe","-vcodec","png","-"],capture_output=True,check=True)
    return Image.open(io.BytesIO(p.stdout)).convert("RGB")
for key,name,dur,step in (("B","20261207-115043",24.0,0.5),("A","20261207-115019",132.0,2.0)):
    v=Path.home()/"Downloads"/f"{name}.mp4"
    r=score_frames(v,step,dur); r.sort(key=lambda x:-x['q'])
    # 最好 6 帧：加时间分散约束（避免 6 帧全挤在同一秒）
    best=[]; used=[]
    for x in r:
        if all(abs(x['t']-u) >= dur/12 for u in used):
            best.append(x); used.append(x['t'])
        if len(best)==6: break
    worst=r[-6:]
    sheet([(f"F{i+1}", full(v,x['t'])) for i,x in enumerate(best)], M/f"q_best_{key}.jpg")
    sheet([(f"F{i+1}", full(v,x['t'])) for i,x in enumerate(worst)], M/f"q_worst_{key}.jpg")
    print(key,"best t=",[round(x['t'],1) for x in best], "worst t=",[round(x['t'],1) for x in worst])
