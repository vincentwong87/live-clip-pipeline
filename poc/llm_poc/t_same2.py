from pathlib import Path
from minimax_client import chat, b64
import json
M=Path("material")
prompt = """你是服装质检专家。给你两张图：图1 是视频里主播展示的衣服（挂在人台上），图2 是商品图库某 SKU 的主图。
严格只依据画面判断，不要猜测。逐项对比，输出 JSON：
{"图1":{"袖型":"","长度":"","领型":"","图案":""},"图2":{"袖型":"","长度":"","领型":"","图案":""},"一致项":[""],"不一致项":[""],"是否同一件":false,"差异说明":""}
只输出 JSON，不要其他文字。"""
parts=[{"type":"text","text":prompt},
       {"type":"image_url","image_url":{"url":b64(M/"crop_14.02.jpg")}},
       {"type":"image_url","image_url":{"url":b64(M/"zlc26523_body.jpg")}}]
r=chat(parts, max_tokens=2000)
print("RAW:", repr(r[:2000]))
