"""运行报告测试。

对应 spec §3.2「运行报告必须显式列出失败款数，不能只报完成」。
"""

from __future__ import annotations

import json
from pathlib import Path

from liveclip.core.report import ReportWriter, Severity


def test_counts_by_severity() -> None:
    writer = ReportWriter("run1", "segment")
    writer.success("segment", "A001", "ok")
    writer.warning("segment", "A002", "时长偏离")
    writer.local_failure("segment", "A003", "匹配不上")
    report = writer.build()

    assert report.success_count == 1
    assert report.warning_count == 1
    assert report.failed_count == 1
    assert not report.has_hard_failure


def test_hard_failure_flag() -> None:
    writer = ReportWriter("run1", "segment")
    writer.hard_failure("segment", "A001", "款清单为空")
    assert writer.build().has_hard_failure


def test_json_is_serializable() -> None:
    writer = ReportWriter("run1", "segment")
    writer.success("segment", "A001", "ok", duration=12.5)
    payload = json.loads(writer.build().to_json())
    assert payload["summary"]["success"] == 1
    assert payload["entries"][0]["detail"]["duration"] == 12.5
    assert payload["entries"][0]["severity"] == "success"


def test_write_to_disk(tmp_path: Path) -> None:
    writer = ReportWriter("run1", "audit")
    writer.warning("audit", "A001", "文案为空")
    path = writer.write(tmp_path / "reports" / "run1.json")
    assert path.exists()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["summary"]["warning"] == 1


def test_environment_captured() -> None:
    writer = ReportWriter("run1", "segment")
    writer.set_environment(ffmpeg="ffmpeg version 6.0", python="3.11.9")
    assert writer.build().environment["python"] == "3.11.9"


def test_severity_values() -> None:
    assert Severity.WARNING.value == "warning"
    assert Severity.LOCAL_FAILURE.value == "local_failure"
