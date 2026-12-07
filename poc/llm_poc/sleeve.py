import imageio_ffmpeg, subprocess, io
from pathlib import Path
from PIL import Image
FF=imageio_ffmpeg.get_ffmpeg_exe()
v=Path.home()/"Downloads"/"20261207-115043.mp4"
tiles=[]
for t in (5.95, 9.98, 14.02):
    p=subprocess.run([FF,"-v","error","-ss",f"{t:.2f}","-i",str(v),"-frames:v","1","-f","image2pipe","-vcodec","png","-"],capture_output=True,check=True)
    im=Image.open(io.BytesIO(p.stdout)).convert("RGB")
    w,h=im.size
    # 肩部到上臂区域
    c=im.crop((0,int(h*0.15),w,int(h*0.60)))
    c=c.resize((c.width*2,c.height*2), Image.LANCZOS)
    tiles.append((t,c))
W=sum(t[1].width for t in tiles)+20; H=max(t[1].height for t in tiles)
out=Image.new("RGB",(W,H),(255,255,255)); x=0
for t,c in tiles:
    out.paste(c,(x,0)); x+=c.width+10
out.save("material/sleeve_zoom.jpg",quality=95); print(out.size)
