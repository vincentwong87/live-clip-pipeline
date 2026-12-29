"""benchmark 输入快照（ADR-055）。

把评测 / 复核依赖的生产产物复制进 ``<version>/snapshot/<sid>/``，使 benchmark 尺子
自包含——生产目录（``data/recut`` / ``data/sessions``）删除或重建后，评测仍可复现。
"""

from __future__ import annotations

import shutil
from pathlib import Path

from liveclip.benchmark.label import l2_copy_source

#: 评测依赖的 json：``(recut 下相对段, 快照落点相对段)``。
_INPUT_FILES: tuple[tuple[str, str], ...] = (
    ("scoring/quality_score.json", "scoring/quality_score.json"),
    ("scoring/unmatched_words.json", "scoring/unmatched_words.json"),
    ("scoring/group_descriptions.json", "scoring/group_descriptions.json"),
    ("scoring/group_transcripts.json", "scoring/group_transcripts.json"),
    ("match/match_result.json", "match/match_result.json"),
    ("trimmed/trim_report.json", "trimmed/trim_report.json"),
    ("quality_checklist.json", "quality_checklist.json"),
)


def snapshot_session(
    version_dir: Path,
    sid: str,
    *,
    recut_dir: Path,
    session_dir: Path,
    skip_video: bool = False,
) -> dict[str, int]:
    """复制一场的输入快照到 ``version_dir/snapshot/<sid>/``。

    :return: ``{"json": n, "video": n, "missing": n}`` —— json 复制数、视频复制数、源缺失数。
    """
    snap_dir = version_dir / "snapshot" / sid
    snap_dir.mkdir(parents=True, exist_ok=True)

    copied = 0
    missing = 0
    for src_rel, dst_rel in _INPUT_FILES:
        src = recut_dir / src_rel
        if src.is_file():
            dst = snap_dir / dst_rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied += 1
        else:
            missing += 1

    # copy.json：沿用 l2_copy_source 的探测顺序（match/ → recut/ → sessions/segments/）
    copy_src = l2_copy_source(session_dir, recut_dir)
    if copy_src is not None:
        shutil.copy2(copy_src, snap_dir / "copy.json")
        copied += 1

    # L4 成片 mp4（含 trimmed/_negative/ 反例），--skip-video 跳过
    video = 0
    if not skip_video:
        trimmed = recut_dir / "trimmed"
        if trimmed.is_dir():
            for mp4 in sorted(trimmed.rglob("*.mp4")):
                rel = mp4.relative_to(trimmed)
                dst = snap_dir / "trimmed" / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mp4, dst)
                video += 1

    return {"json": copied, "video": video, "missing": missing}
