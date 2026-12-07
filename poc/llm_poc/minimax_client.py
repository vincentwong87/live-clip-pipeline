"""MiniMax 视觉模型调用封装（凭据从 ~/.workbuddy/models.json 读，不硬编码）。"""
from __future__ import annotations
import base64, json, mimetypes
from pathlib import Path
import httpx

MODELS = Path.home()/".workbuddy"/"models.json"

def _cfg(model_id: str) -> dict:
    for m in json.loads(MODELS.read_text()):
        if m["id"] == model_id:
            return m
    raise KeyError(model_id)

def b64(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()

def chat(parts: list, model_id="MiniMax-M4", max_tokens=2000, timeout=300) -> str:
    """parts: OpenAI 风格 content 数组，文本用 {"type":"text","text":...}，图片用 {"type":"image_url","image_url":{"url":...}}"""
    c = _cfg(model_id)
    body = {"model": model_id, "messages":[{"role":"user","content":parts}],
            "max_tokens": max_tokens, "temperature": 0.0}
    r = httpx.post(c["url"], json=body, timeout=timeout,
                   headers={"Authorization": f"Bearer {c['apiKey']}", "Content-Type":"application/json"})
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code}: {r.text[:500]}")
    return r.json()["choices"][0]["message"]["content"]
