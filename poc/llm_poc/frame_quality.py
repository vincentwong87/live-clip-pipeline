"""帧质量打分：清晰度(Laplacian方差) × 稳定性(与邻帧差) ，零新依赖。"""
from __future__ import annotations
import imageio_ffmpeg, subprocess, io
from pathlib import Path
import numpy as np
from PIL import Image

FF = imageio_ffmpeg.get_ffmpeg_exe()

def grab(video: Path, t: float, w: int = 360) -> Image.Image:
    p = subprocess.run([FF,"-v","error","-ss",f"{t:.3f}","-i",str(video),
                        "-frames:v","1","-vf",f"scale={w}:-2",
                        "-f","image2pipe","-vcodec","png","-"],
                       capture_output=True, check=True)
    return Image.open(io.BytesIO(p.stdout)).convert("L")

def laplacian_var(a: np.ndarray) -> float:
    """3x3 Laplacian 方差，衡量清晰度/运动模糊。"""
    k = np.array([[0,1,0],[1,-4,1],[0,1,0]], dtype=np.float32)
    p = np.pad(a.astype(np.float32), 1)
    out = np.zeros_like(a, dtype=np.float32)
    for dy in range(3):
        for dx in range(3):
            out += k[dy,dx] * p[dy:dy+a.shape[0], dx:dx+a.shape[1]]
    return float(out.var())

def score_frames(video: Path, step: float, dur: float) -> list[dict]:
    ts = np.arange(step/2, dur, step)
    arrs = [np.asarray(grab(video, t)) for t in ts]
    sharp = np.array([laplacian_var(a) for a in arrs])
    # 稳定性：与前后帧的平均绝对差，越小越稳（画面没在动）
    stab = np.zeros(len(arrs))
    for i in range(len(arrs)):
        d = []
        if i > 0: d.append(np.abs(arrs[i].astype(np.int16)-arrs[i-1].astype(np.int16)).mean())
        if i < len(arrs)-1: d.append(np.abs(arrs[i].astype(np.int16)-arrs[i+1].astype(np.int16)).mean())
        stab[i] = np.mean(d) if d else 0.0
    s_n = sharp/ (sharp.max()+1e-6)
    st_n = 1 - stab/(stab.max()+1e-6)
    q = s_n*0.5 + st_n*0.5
    return [{"t":float(t),"sharp":float(s),"stab":float(st),"q":float(qq)}
            for t,s,st,qq in zip(ts,sharp,stab,q)]
