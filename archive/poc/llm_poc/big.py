import imageio_ffmpeg, subprocess, io
from pathlib import Path
from PIL import Image
FF = imageio_ffmpeg.get_ffmpeg_exe()
v = Path.home()/"Downloads"/"20261207-115043.mp4"
for i in range(6):
    t = 24.0*(0.08+0.84*i/5)
    p = subprocess.run([FF,"-v","error","-ss",f"{t:.2f}","-i",str(v),"-frames:v","1","-f","image2pipe","-vcodec","png","-"],capture_output=True,check=True)
    im = Image.open(io.BytesIO(p.stdout)).convert("RGB")
    print(i, round(t,2), im.size)
    im.thumbnail((900,900)); im.save(f"material/big_B_f{i+1}.jpg",quality=90)
