from pathlib import Path
from minimax_client import chat, b64
M=Path("material")
PROMPT=open("t_batch.py").read().split('PROMPT = """')[1].split('"""')[0]
PAGES=["cand_168_p1.jpg","cand_168_p2.jpg","cand_168_p3.jpg","cand_168_p4.jpg"]
def run(frames, tag):
    parts=[{"type":"text","text":PROMPT},{"type":"text","text":"【图A 视频帧】"},
           {"type":"image_url","image_url":{"url":b64(M/frames)}}]
    for i,p in enumerate(PAGES):
        parts.append({"type":"text","text":f"【图B 候选 第{i+1}页】"})
        parts.append({"type":"image_url","image_url":{"url":b64(M/p)}})
    print(f"\n===== {tag} ====="); print(chat(parts, max_tokens=8000))
run("q_best_B.jpg",  "视频B × 最好6帧")
run("q_worst_B.jpg", "视频B × 最差6帧")
