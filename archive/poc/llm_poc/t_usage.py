"""实测 token 开销：全量 168 张 vs 粗筛后 24 张。"""
from pathlib import Path
import json, httpx
from minimax_client import _cfg, b64
M=Path("material"); c=_cfg("MiniMax-M4")
PROMPT=open("t_batch.py").read().split('PROMPT = """')[1].split('"""')[0]
def run(pages, tag):
    parts=[{"type":"text","text":PROMPT},{"type":"text","text":"【图A 视频帧】"},
           {"type":"image_url","image_url":{"url":b64(M/"frames_B.jpg")}}]
    for i,p in enumerate(pages):
        parts.append({"type":"text","text":f"【图B 候选 第{i+1}页】"})
        parts.append({"type":"image_url","image_url":{"url":b64(M/p)}})
    body={"model":"MiniMax-M4","messages":[{"role":"user","content":parts}],"max_tokens":3000}
    import time; t0=time.time()
    r=httpx.post(c["url"],json=body,timeout=300,headers={"Authorization":f"Bearer {c['apiKey']}","Content-Type":"application/json"})
    dt=time.time()-t0
    d=r.json(); u=d.get("usage",{})
    print(f"{tag}: 耗时 {dt:.1f}s  usage={json.dumps(u,ensure_ascii=False)}")
    return u, dt
u168,_=run(["cand_168_p1.jpg","cand_168_p2.jpg","cand_168_p3.jpg","cand_168_p4.jpg"],"168全量")
u24,_=run(["cand_24_p1.jpg"],"24张")
print("\n单条视频(168全量) prompt_tokens =", u168.get("prompt_tokens"))
print("单条视频(24张)   prompt_tokens =", u24.get("prompt_tokens"))
