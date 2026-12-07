from pathlib import Path
from minimax_client import chat, b64
M=Path("material")
prompt = """你是服装质检专家。给你两张图：
图1 是视频里主播展示的一件衣服（挂在人台上）。
图2 是商品图库里某 SKU 的主图。

请严格只依据画面判断，不要猜测，不要因为"看起来像"就说是同款。

逐项对比并输出 JSON：
{
  "图1_描述": {"袖型": "", "长度": "", "领型": "", "图案": "", "面料": ""},
  "图2_描述": {"袖型": "", "长度": "", "领型": "", "图案": "", "面料": ""},
  "逐项是否一致": {"袖型": true/false, "长度": true/false, "领型": true/false, "图案": true/false},
  "是否同一件": true/false,
  "差异说明": ""
}
只输出 JSON。"""
parts=[{"type":"text","text":prompt},
       {"type":"text","text":"【图1 视频帧】"},
       {"type":"image_url","image_url":{"url":b64(M/"crop_14.02.jpg")}},
       {"type":"text","text":"【图2 商品图】"},
       {"type":"image_url","image_url":{"url":b64(M/"zlc26523_body.jpg")}}]
print(chat(parts, max_tokens=1500))
