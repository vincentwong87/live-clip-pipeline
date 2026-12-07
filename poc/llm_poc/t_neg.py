from pathlib import Path
from minimax_client import chat, b64
M=Path("material")
PROMPT = open("t_batch.py").read().split('PROMPT = """')[1].split('"""')[0]
def run(frames, pages, tag):
    parts=[{"type":"text","text":PROMPT},
           {"type":"text","text":"【图A 视频帧】"},
           {"type":"image_url","image_url":{"url":b64(M/frames)}}]
    for i,p in enumerate(pages):
        parts.append({"type":"text","text":f"【图B 候选商品图 第{i+1}页】"})
        parts.append({"type":"image_url","image_url":{"url":b64(M/p)}})
    print(f"\n===== {tag} ====="); print(chat(parts, max_tokens=3000))
run("frames_A.jpg", ["cand_24_p1.jpg"], "A视频 × 24候选")
run("frames_A.jpg", ["cand_168_p1.jpg","cand_168_p2.jpg","cand_168_p3.jpg","cand_168_p4.jpg"], "A视频 × 168候选")
