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


def test_missing_style_code_is_hard_failure(tmp_path: Path) -> None:
    clip = _make_clip(tmp_path)
    _write_meta(clip, style_code="")
    result = audit_directory(tmp_path)
    assert any("缺少款号" in i.message for i in result.hard_failures)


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
    log_path = tmp_path / "reviews.jsonl"
    log = ReviewLog.load(log_path)
    # 用局部变量承接，避免 mypy 把 log.decisions 窄化成空 tuple
    initial = log.decisions
    assert len(initial) == 0

    digest = "a" * 64
    assert log.append(ReviewDecision("A001", digest, True, "ok"))
    assert not log.append(ReviewDecision("A001", digest, False, "改判"))
    assert len(log.decisions) == 1
    first = log.decisions[0]
    assert first.approved is True
    assert first.note == "ok"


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
