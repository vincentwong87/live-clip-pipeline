"""core —— 纯工具层（ADR-020）。

本子包收拢 9 个「纯计算 + 本地文件 IO、无业务编排」的基础模块：
config / errors / outcome / hashing / ffmpeg / probe / workspace / report / meta。

业务模块（audit/burn/copy/cover/cut/download/feishu/frames/gap/l1/ledger/
match/package/preselect/segment/upload）保持在 ``liveclip/`` 拍平，
编排层在 ``liveclip/steps/`` —— 三层各司其职，详见 docs/adr/020-*。
"""
