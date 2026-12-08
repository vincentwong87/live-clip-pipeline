"""待审目录机械校验（环节 4）测试。

对应 spec §3.3 环节 4 判据、§3.5 幂等键、§4.1「审核结论必须单独落盘」。
"""

from __future__ import annotations

import json
from pathlib import Path

from liveclip.audit import (
    ReviewDecision,
    ReviewLog,
    audit_directory,
    file_sha256,
)


def _write_meta(clip: Path, **overrides: object) -> None:
    payload: dict[str, object] = {
        "style_code": "A001",
        "replay_id": "r1",
        "title": "真丝衬衫 30 秒上手",
        "description": "东南亚新品",
        "hashtags": ["香云纱", "真丝"],
        "duration_seconds": 31.0,
        "template_version": "v1",
        "product_id": "P100",
    }
    payload.update(overrides)
    clip.with_suffix(".json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _make_clip(directory: Path, name: str = "A001.mp4") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    clip = directory / name
    clip.write_bytes(b"clip-bytes")
    return clip


def test_ok_directory_has_no_issues(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path)
    _write_meta(clip)

    result = audit_directory(tmp_path)
    assert result.ok
    assert result.issues == ()
    assert result.checked == 1


def test_missing_meta_is_hard_failure(tmp_path: Path) -> None:
    _make_clip(tmp_path)
    result = audit_directory(tmp_path)
    assert not result.ok
    assert any("缺少同名元数据" in i.message for i in result.hard_failures)


def test_missing_style_code_is_warning_not_failure(tmp_path: Path) -> None:
    """⚠️ **款号为空是警告不是硬失败**（用户 2026-12-09 定，本轮 Step 2）。

    款号靠匹配落地，未落地是**已知状态**不是错误 ——
    与 spec §3.3 环节 2「匹配关闭或整体失败时款号为空不算失败」/ ADR-007 一致。

    **来源回放 ID 仍保持硬失败**（那是自己能填的，填不上才是真问题）。
    """
    clip = _make_clip(tmp_path)
    _write_meta(clip, style_code="")
    result = audit_directory(tmp_path)
    assert result.ok  # 不阻断
    assert not any("缺少款号" in i.message for i in result.hard_failures)
    warnings = [i.message for i in result.warnings]
    assert any("款号为空" in m for m in warnings)
    assert any("人工补" in m for m in warnings)


def test_missing_replay_id_is_hard_failure(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path)
    _write_meta(clip, replay_id="")
    result = audit_directory(tmp_path)
    assert any("缺少来源回放 ID" in i.message for i in result.hard_failures)


def test_empty_title_is_warning_not_failure(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path)
    _write_meta(clip, title="")
    result = audit_directory(tmp_path)
    assert result.ok
    assert any("文案（标题）为空" in i.message for i in result.warnings)


def test_absolute_word_is_warning(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path)
    _write_meta(clip, title="国家级真丝工艺")
    result = audit_directory(tmp_path)
    assert result.ok
    assert any("绝对化用语" in i.message for i in result.warnings)


def test_missing_directory_is_hard_failure(tmp_path: Path) -> None:
    result = audit_directory(tmp_path / "nope")
    assert not result.ok


def test_review_log_is_append_only(tmp_path: Path) -> None:
    """**append-only：旧记录一个字节都不动**（spec §3.5）。

    ⚠️ **D-4（2026-12-09）**：同键**不再拒绝写入** —— 记错时追加一条
    带 ``corrects`` 的更正记录。这里断言的正是「旧记录保持原样 +
    新记录追加在后面」。
    """
    log_path = tmp_path / "reviews.jsonl"
    log = ReviewLog.load(log_path)
    # 用局部变量承接，避免 mypy 把 log.decisions 窄化成空 tuple
    initial = log.decisions
    assert len(initial) == 0

    digest = "a" * 64
    assert log.append(ReviewDecision("A001", digest, True, "ok"))
    # 同键再追加 —— **不拒绝**，追加为更正
    assert not log.append(
        ReviewDecision("A001", digest, False, "改判", corrects="2026-01-01#aaaaaaaaaaaa")
    )
    assert len(log.decisions) == 2
    # ⚠️ 旧记录**一个字节都没变**
    first = log.decisions[0]
    assert first.approved is True
    assert first.note == "ok"
    assert first.corrects == ""
    # 新记录是更正
    second = log.decisions[1]
    assert second.approved is False
    assert second.note == "改判"
    assert second.corrects == "2026-01-01#aaaaaaaaaaaa"


def test_review_log_get_returns_latest_correction(tmp_path: Path) -> None:
    """``get()`` 返回**最新一条** —— 更正记录才是当前有效结论（spec §2.7）。"""
    log = ReviewLog.load(tmp_path / "reviews.jsonl")
    digest = "e" * 64
    log.append(ReviewDecision("A001", digest, True, "通过"))
    log.append(ReviewDecision("A001", digest, False, "改判", corrects="x#eeeeeeeeeeee"))

    latest = log.get("A001", digest)
    assert latest is not None
    assert latest.approved is False
    assert latest.note == "改判"
    assert len(log.corrections("A001", digest)) == 1


def test_review_log_save_appends_without_rewriting(tmp_path: Path) -> None:
    """⚠️ ``save()`` 只追加新记录 —— 不能重写旧记录（spec §3.5）。"""
    log_path = tmp_path / "reviews.jsonl"
    log = ReviewLog.load(log_path)
    log.append(ReviewDecision("A001", "f" * 64, True, "第一"))
    log.save(log_path)

    # 重新载入后再追加 —— 旧的那行必须逐字节不变
    again = ReviewLog.load(log_path)
    original_line = log_path.read_text(encoding="utf-8").splitlines()[0]

    again.append(ReviewDecision("A001", "f" * 64, False, "更正", corrects="z#ffffffffffff"))
    again.save(log_path)

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0] == original_line


def test_review_log_roundtrip(tmp_path: Path) -> None:
    log_path = tmp_path / "reviews.jsonl"
    log = ReviewLog.load(log_path)
    log.append(ReviewDecision("A001", "b" * 64, True, "通过"))
    log.save(log_path)

    again = ReviewLog.load(log_path)
    assert len(again.decisions) == 1
    assert again.get("A001", "b" * 64) is not None


def test_audit_flags_hash_change_against_existing_review(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path)
    _write_meta(clip)

    old_digest = "c" * 64
    log = ReviewLog.load(tmp_path / "reviews.jsonl")
    log.append(ReviewDecision("A001", old_digest, True))

    result = audit_directory(tmp_path, review_log=log)
    assert result.ok  # 新版本不算硬失败
    assert any("hash 已变化" in i.message for i in result.warnings)


def test_file_sha256_is_stable(tmp_path: Path) -> None:
    target = tmp_path / "x.bin"
    target.write_bytes(b"hello")
    assert file_sha256(target) == file_sha256(target)
    assert len(file_sha256(target)) == 64
