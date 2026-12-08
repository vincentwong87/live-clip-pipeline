from pathlib import Path
import json, httpx
from minimax_client import _cfg, b64
M=Path("material")
c=_cfg("MiniMax-M4")
parts=[{"type":"text","text":"对比这两张图的服装，袖型和长度是否一致？简短回答。"},
       {"type":"image_url","image_url":{"url":b64(M/"crop_14.02.jpg")}},
       {"type":"image_url","image_url":{"url":b64(M/"zlc26523_body.jpg")}}]
body={"model":"MiniMax-M4","messages":[{"role":"user","content":parts}],"max_tokens":3000}
r=httpx.post(c["url"],json=body,timeout=300,headers={"Authorization":f"Bearer {c['apiKey']}","Content-Type":"application/json"})
print(r.status_code)
d=r.json()
print(json.dumps(d, ensure_ascii=False)[:2500])
