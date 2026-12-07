import os, json, httpx
url=os.environ["WORKBUDDY_VLM_CHAT_URL"]
tok=os.environ["WORKBUDDY_VLM_AUTH_TOKEN"]
ctx=os.environ["WORKBUDDY_VLM_CONTEXT"]
model=os.environ["WORKBUDDY_VLM_MODEL"]
for hdrs in (
    {"Authorization":f"Bearer {tok}","X-Session-Context":ctx,"Content-Type":"application/json"},
    {"Authorization":f"Bearer {tok}","Content-Type":"application/json"},
):
    body={"model":model,"messages":[{"role":"user","content":"回复两个字：可用"}],"max_tokens":32}
    try:
        r=httpx.post(url,json=body,headers=hdrs,timeout=60)
        print(hdrs.keys(), r.status_code, r.text[:400])
    except Exception as e:
        print("ERR", type(e).__name__, str(e)[:200])
