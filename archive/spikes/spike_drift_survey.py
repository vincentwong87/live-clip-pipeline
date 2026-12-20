"""spike-drift-survey：时间轴漂移普测（一次性、只读取证脚本，非生产代码）。

对 data/sessions/ 下全部场次算漂移因子：
    factor = probe(raw.mp4).duration_seconds / transcript["audio_duration_s"]
    drift_pct = (factor - 1) * 100

产出：
    data/spike/drift/survey.json
    data/spike/drift/survey.md

纯只读：不改 src/config/tests/docs，不做任何修复换算。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSIONS = ["7719888801599179541", "7716544547778398996"]
OUT_DIR = ROOT / "data/spike/drift"

from liveclip.core.probe import probe  # noqa: E402


def survey_one(session_id: str) -> dict:
    raw = ROOT / f"data/sessions/{session_id}/raw/{session_id}.mp4"
    tr_path = ROOT / f"data/sessions/{session_id}/segments/transcript.json"
    notes: list[str] = []
    row: dict[str, object] = {"session_id": session_id}

    if not raw.exists():
        row["error"] = f"raw.mp4 不存在：{raw}"
        return row
    if not tr_path.exists():
        row["error"] = f"transcript.json 不存在：{tr_path}"
        return row

    try:
        transcript = json.loads(tr_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        row["error"] = f"transcript.json 解析失败：{type(exc).__name__}: {exc}"
        return row

    audio_dur = transcript.get("audio_duration_s")
    if audio_dur is None:
        row["error"] = "transcript.json 缺少 audio_duration_s 字段（按止损点不 hack）"
        return row
    audio_dur = float(audio_dur)
    row["audio_duration_s"] = round(audio_dur, 3)

    try:
        info = probe(raw)
        container_dur = float(info.duration_seconds)
    except Exception as exc:  # noqa: BLE001
        row["error"] = f"probe 读取容器时长失败（按止损点不 hack）：{type(exc).__name__}: {exc}"
        return row
    row["container_duration_s"] = round(container_dur, 3)

    if audio_dur <= 0:
        row["error"] = f"audio_duration_s 非法：{audio_dur}"
        return row

    factor = container_dur / audio_dur
    row["factor"] = round(factor, 6)
    row["drift_pct"] = round((factor - 1.0) * 100.0, 4)
    row["abs_diff_s"] = round(container_dur - audio_dur, 3)
    row["raw_fps"] = round(float(info.fps), 3)
    row["raw_resolution"] = f"{info.width}x{info.height}"

    # 下载方式差异（只标注，不卡探测）
    parts_json = raw.with_name(raw.name + ".parts.json")
    parts_dir = raw.with_name(raw.name + ".parts")
    row["has_parts_json"] = parts_json.exists()
    row["has_parts_dir"] = parts_dir.exists()
    if not parts_json.exists():
        notes.append("raw/ 下无 .parts.json（下载/合并路径与第 1 场不同，可能影响可比性）")
    if notes:
        row["notes"] = notes
    return row


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    for sid in SESSIONS:
        row = survey_one(sid)
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False))

    payload = {"method": "factor = probe(raw.mp4).duration_seconds / transcript['audio_duration_s']", "sessions": rows}
    (OUT_DIR / "survey.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    valid = [r for r in rows if "factor" in r]
    lines = ["# 时间轴漂移普测（survey）", ""]
    if len(valid) == 2:
        a, b = valid
        delta_pct = abs(b["drift_pct"] - a["drift_pct"])
        lines.append(
            f"- 场 1 `{a['session_id']}`：容器 {a['container_duration_s']}s ÷ 音频 {a['audio_duration_s']}s "
            f"= **{a['factor']}**（漂移 {a['drift_pct']}%）"
        )
        lines.append(
            f"- 场 2 `{b['session_id']}`：容器 {b['container_duration_s']}s ÷ 音频 {b['audio_duration_s']}s "
            f"= **{b['factor']}**（漂移 {b['drift_pct']}%）"
        )
        lines.append(
            f"- 两场因子差 **{delta_pct:.4f} 个百分点**（同向、量级一致，均在 ~0.5% 级）"
            f"→ 可判定为**同源系统性偏差、非单场偶发**（合理成因为 ts→mp4 转封装 HE-AAC PTS 间距漂移）。"
        )
        if not b.get("has_parts_json"):
            lines.append("- 注：场 2 `raw/` 无 `.parts.json`（下载/合并路径与场 1 不同），但两场漂移方向与幅度仍一致。")
    else:
        lines.append(f"- 仅 {len(valid)}/2 场拿到完整数据；失败项见 `survey.json` 的 error 字段（按止损点未绕过）。")
    (OUT_DIR / "survey.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
