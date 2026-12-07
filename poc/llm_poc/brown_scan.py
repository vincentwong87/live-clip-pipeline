"""筛出图库中"棕色/焦糖色系"占比高的图片，供人工(LLM)复核是否含目标长袍。"""
from pathlib import Path
import numpy as np
from PIL import Image
GAL=Path("cache/feishu_img")
def brown_ratio(p):
    im=Image.open(p).convert("RGB"); im.thumbnail((160,160))
    a=np.asarray(im).astype(np.float32)/255
    r,g,b=a[...,0],a[...,1],a[...,2]
    mx=a.max(-1); mn=a.min(-1); sat=(mx-mn)/(mx+1e-6)
    # 棕/焦糖/橙棕：r>g>b，暖色，中等饱和，非近白非近黑
    m=(r>g+0.03)&(g>b)&(sat>0.25)&(mx>0.35)&(mx<0.95)
    return float(m.mean())
rows=[]
for p in sorted(GAL.glob("*.jpg")):
    rows.append((brown_ratio(p), p.name.split("__")[0], p.name))
rows.sort(reverse=True)
for r,sku,fn in rows[:30]:
    print(f"{r:.3f}  {sku}")
