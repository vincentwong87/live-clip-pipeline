import imageio_ffmpeg, subprocess, io
from pathlib import Path
from PIL import Image
FF=imageio_ffmpeg.get_ffmpeg_exe()
v=Path.home()/"Downloads"/"20261207-115043.mp4"
# 关键时间点：衣身完整展示的帧
for t in (5.95, 9.98, 14.02, 22.08):
    p=subprocess.run([FF,"-v","error","-ss",f"{t:.2f}","-i",str(v),"-frames:v","1","-f","image2pipe","-vcodec","png","-"],capture_output=True,check=True)
    im=Image.open(io.BytesIO(p.stdout)).convert("RGB")
    w,h=im.size
    # 裁中间竖条，放大 2x
    c=im.crop((int(w*0.10),int(h*0.18),int(w*0.92),int(h*0.92)))
    c=c.resize((c.width*2,c.height*2), Image.LANCZOS)
    c.save(f"material/crop_{t:.2f}.jpg",quality=95)
    print(t, im.size, "->", c.size)
