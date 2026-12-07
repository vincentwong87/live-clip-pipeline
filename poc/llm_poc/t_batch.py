"""n×m 批量判定测试：MiniMax-M4 看帧拼图 + 候选拼图，直接给答案。"""
from pathlib import Path
from minimax_client import chat, b64
M=Path("material")

PROMPT = """你是服装商品匹配专家。

【任务】
图A 是从一段直播/展示视频里抽取的 6 帧（按时间顺序 F1-F6），展示的是同一件（或少数几件）服装。
图B 是商品图库的候选主图，每张左上角有编号（字母）。

请找出：图A 中展示的服装，对应图B 中的哪一个编号？

【判断依据】
- 面料图案（条纹/提花/刺绣/印花）是最强特征，优先级最高
- 其次是颜色组合
- 再次是款式廓形（领型、袖型、长度）
- 忽略：模特姿势、背景、灯光色差、图像清晰度、图库图上的文案横幅/水印/二维码
- 注意：图库图可能是"营销拼贴图"，含文案和多个小图，要从中识别商品主体
- 人台展示与真人穿着会造成长度视觉差，不要仅因长度不同就否定

【输出】
严格输出 JSON，不要其他文字：
{"视频中商品描述":"","候选编号":[""],"置信度":"高/中/低","理由":"","若无匹配":false}"""

def run(frames, cand_pages, tag):
    parts=[{"type":"text","text":PROMPT},
           {"type":"text","text":"【图A 视频帧】"},
           {"type":"image_url","image_url":{"url":b64(M/frames)}}]
    for i,p in enumerate(cand_pages):
        parts.append({"type":"text","text":f"【图B 候选商品图 第{i+1}页】"})
        parts.append({"type":"image_url","image_url":{"url":b64(M/p)}})
    r=chat(parts, max_tokens=3000)
    print(f"\n===== {tag} =====")
    print(r)
    return r

# 24 张
run("frames_B.jpg", ["cand_24_p1.jpg"], "B视频 × 24候选")
# 168 张全量
run("frames_B.jpg", ["cand_168_p1.jpg","cand_168_p2.jpg","cand_168_p3.jpg","cand_168_p4.jpg"], "B视频 × 168候选")
