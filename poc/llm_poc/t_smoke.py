from pathlib import Path
from minimax_client import chat, b64
p = Path("material/zlc26523_body.jpg")
out = chat([{"type":"text","text":"用一句话描述这件衣服：袖型、长度、领型、图案。"},
            {"type":"image_url","image_url":{"url":b64(p)}}])
print(out)
