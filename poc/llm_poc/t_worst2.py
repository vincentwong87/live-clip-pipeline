import json, httpx
from pathlib import Path
from minimax_client import _cfg, b64
M=Path("material"); c=_cfg("MiniMax-M4")
PROMPT=open("t_batch.py").read().split('PROMPT = """')[1].split('"""')[0]
PAGES=["cand_168_p1.jpg","cand_168_p2.jpg","cand_168_p3.jpg","cand_168_p4.jpg"]
parts=[{"type":"text","text":PROMPT},{"type":"text","text":"【图A 视频帧】"},
       {"type":"image_url","image_url":{"url":b64(M/"q_worst_B.jpg")}}]
for i,p in enumerate(PAGES):
    parts.append({"type":"text","text":f"【图B 候选 第{i+1}页】"})
    parts.append({"type":"image_url","image_url":{"url":b64(M/p)}})
body={"model":"MiniMax-M4","messages":[{"role":"user","content":parts}],"max_tokens":8000}
r=httpx.post(c["url"],json=body,timeout=600,headers={"Authorization":f"Bearer {c['apiKey']}","Content-Type":"application/json"})
d=r.json()
print("status",r.status_code,"usage",json.dumps(d.get("usage",{}),ensure_ascii=False))
m=d["choices"][0]["message"]
print("finish:",d["choices"][0].get("finish_reason"))
print("CONTENT:",repr(m.get("content")))
print("REASONING tail:",repr((m.get("reasoning_content") or "")[-600:]))
