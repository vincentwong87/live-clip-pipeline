"""失败重试机制单测（``src/liveclip/core/retry.py``，ADR-019 决策 1）。

覆盖：
- ``RetryPolicy.delay_for``：指数退避 + ``max_delay`` 封顶 + 第 1 次不等
- ``existing_session_ids``：history 查询解析 / 指纹过滤 / 各类失败（非零退出、
  坏 JSON、OSError、超时）一律返回空列表（查不到不算错）
- ``run_with_retry``：首次成功 / 失败后重试成功 / 全失败 / ``max_attempts<=0``
  视为 1 / ``on_retry`` 与 ``sleep_fn`` 注入 / **fingerprint 失败后才查 history**、
  命中则 ``reused_session=True`` 不再重试
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from liveclip.core import retry
from liveclip.core.retry import (
    RetryOutcome,
    RetryPolicy,
    RetryResult,
    existing_session_ids,
    run_with_retry,
)


def _completed(
    stdout: str = "{}", returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kaipai"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _raise_os_error(*args: Any, **kwargs: Any) -> Any:
    raise OSError("kaipai not found")


def _raise_timeout(*args: Any, **kwargs: Any) -> Any:
    raise subprocess.TimeoutExpired(cmd="kaipai", timeout=30.0)


# ── RetryPolicy / 数据类默认值 ───────────────────────────────────────────


def test_retry_policy_defaults() -> None:
    policy = RetryPolicy()
    assert policy.max_attempts == 1
    assert policy.base_delay == 2.0
    assert policy.max_delay == 60.0
    assert policy.check_history is True
    assert policy.history_command == ("kaipai", "history", "--limit", "20")
    assert policy.history_timeout == 30.0


def test_retry_outcome_and_result_defaults() -> None:
    outcome: RetryOutcome[int] = RetryOutcome(ok=False)
    assert outcome.value is None
    assert outcome.error == ""
    assert outcome.attempts == 0
    assert outcome.reused_session is False
    result = RetryResult(outcome=outcome)
    assert result.history == []
    assert result.waits == []


# ── delay_for ────────────────────────────────────────────────────────────


def test_delay_for_first_attempt_zero_and_exponential() -> None:
    policy = RetryPolicy(base_delay=2.0)
    assert policy.delay_for(0) == 0.0
    assert policy.delay_for(1) == 0.0
    assert policy.delay_for(2) == 2.0
    assert policy.delay_for(3) == 4.0
    assert policy.delay_for(4) == 8.0


def test_delay_for_caps_at_max_delay() -> None:
    policy = RetryPolicy(base_delay=2.0, max_delay=5.0)
    assert policy.delay_for(2) == 2.0
    assert policy.delay_for(3) == 4.0
    assert policy.delay_for(4) == 5.0
    assert policy.delay_for(5) == 5.0
    assert policy.delay_for(20) == 5.0


def test_delay_for_custom_base() -> None:
    policy = RetryPolicy(base_delay=0.5, max_delay=60.0)
    assert policy.delay_for(2) == 0.5
    assert policy.delay_for(3) == 1.0
    assert policy.delay_for(4) == 2.0


# ── existing_session_ids ─────────────────────────────────────────────────


def test_existing_session_ids_check_history_false_skips_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_run(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("check_history=False 不应调 subprocess.run")

    monkeypatch.setattr(subprocess, "run", fail_run)
    assert existing_session_ids(RetryPolicy(check_history=False)) == []


def test_existing_session_ids_parses_items_and_filters_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "response": {
            "items": [
                {"id": "s-1", "title": "clip 101-25B31"},
                {"id": "s-2", "title": "clip other"},
                {"title": "no id"},
                "junk",
                {"id": "", "title": "empty id"},
            ]
        }
    }
    captured: list[tuple[list[str], float]] = []

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured.append((list(args), float(kwargs["timeout"])))
        return _completed(stdout=json.dumps(payload))

    monkeypatch.setattr(subprocess, "run", fake_run)
    policy = RetryPolicy(check_history=True)
    assert existing_session_ids(policy) == ["s-1", "s-2"]
    assert existing_session_ids(policy, fingerprint="101-25B31") == ["s-1"]
    assert existing_session_ids(policy, fingerprint="not-present") == []
    assert captured[0] == (["kaipai", "history", "--limit", "20"], 30.0)


@pytest.mark.parametrize(
    "payload",
    [{}, {"response": {}}, {"response": {"items": []}}, {"response": {"items": "oops"}}],
)
def test_existing_session_ids_missing_shape_returns_empty(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> None:
    def fake_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _completed(stdout=json.dumps(payload))

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert existing_session_ids(RetryPolicy()) == []


def test_existing_session_ids_bad_json_or_failed_process_returns_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def bad_json(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _completed(stdout="{not json")

    monkeypatch.setattr(subprocess, "run", bad_json)
    assert existing_session_ids(RetryPolicy()) == []

    def non_zero(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _completed(stdout='{"response": {"items": [{"id": "x"}]}}', returncode=2)

    monkeypatch.setattr(subprocess, "run", non_zero)
    assert existing_session_ids(RetryPolicy()) == []


def test_existing_session_ids_os_error_and_timeout_return_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subprocess, "run", _raise_os_error)
    assert existing_session_ids(RetryPolicy()) == []
    monkeypatch.setattr(subprocess, "run", _raise_timeout)
    assert existing_session_ids(RetryPolicy()) == []


# ── run_with_retry ───────────────────────────────────────────────────────


def test_run_with_retry_first_attempt_success() -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    def fn(attempt: int) -> str:
        calls.append(attempt)
        return "ok"

    result = run_with_retry(fn, RetryPolicy(max_attempts=3), sleep_fn=sleeps.append)
    assert calls == [1]
    assert result.outcome.ok is True
    assert result.outcome.value == "ok"
    assert result.outcome.attempts == 1
    assert result.outcome.error == ""
    assert result.outcome.reused_session is False
    assert result.waits == []
    assert sleeps == []
    assert result.history == []


def test_run_with_retry_retries_after_failure_and_succeeds() -> None:
    calls: list[int] = []
    sleeps: list[float] = []
    events: list[tuple[int, float, str]] = []

    def fn(attempt: int) -> str:
        calls.append(attempt)
        if attempt == 1:
            raise ValueError("boom")
        return "ok"

    def on_retry(attempt: int, wait: float, error: str) -> None:
        events.append((attempt, wait, error))

    result = run_with_retry(
        fn,
        RetryPolicy(max_attempts=3, base_delay=2.0),
        on_retry=on_retry,
        sleep_fn=sleeps.append,
    )
    assert calls == [1, 2]
    assert result.outcome.ok is True
    assert result.outcome.value == "ok"
    assert result.outcome.attempts == 2
    assert result.waits == [2.0]
    assert sleeps == [2.0]
    assert events == [(2, 2.0, "ValueError: boom")]


def test_run_with_retry_all_attempts_fail_max_one_does_not_retry() -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    def fn(attempt: int) -> str:
        calls.append(attempt)
        raise RuntimeError("nope")

    result = run_with_retry(fn, RetryPolicy(max_attempts=1), sleep_fn=sleeps.append)
    assert calls == [1]
    assert result.outcome.ok is False
    assert result.outcome.value is None
    assert result.outcome.attempts == 1
    assert result.outcome.error == "RuntimeError: nope"
    assert result.outcome.reused_session is False
    assert result.waits == []
    assert sleeps == []


def test_run_with_retry_all_attempts_fail_records_waits_and_events() -> None:
    calls: list[int] = []
    sleeps: list[float] = []
    events: list[tuple[int, float, str]] = []

    def fn(attempt: int) -> str:
        calls.append(attempt)
        raise RuntimeError(f"e{attempt}")

    def on_retry(attempt: int, wait: float, error: str) -> None:
        events.append((attempt, wait, error))

    result = run_with_retry(
        fn,
        RetryPolicy(max_attempts=3, base_delay=2.0),
        on_retry=on_retry,
        sleep_fn=sleeps.append,
    )
    assert calls == [1, 2, 3]
    assert result.outcome.ok is False
    assert result.outcome.attempts == 3
    assert result.outcome.error == "RuntimeError: e3"
    assert result.waits == [2.0, 4.0]
    assert sleeps == [2.0, 4.0]
    assert events == [
        (2, 2.0, "RuntimeError: e1"),
        (3, 4.0, "RuntimeError: e2"),
    ]


@pytest.mark.parametrize("max_attempts", [0, -5])
def test_run_with_retry_non_positive_max_attempts_treated_as_one(
    max_attempts: int,
) -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    def fn(attempt: int) -> str:
        calls.append(attempt)
        raise RuntimeError("x")

    result = run_with_retry(fn, RetryPolicy(max_attempts=max_attempts), sleep_fn=sleeps.append)
    assert calls == [1]
    assert result.outcome.attempts == 1
    assert sleeps == []


def test_run_with_retry_waits_capped_by_max_delay() -> None:
    sleeps: list[float] = []

    def fn(attempt: int) -> str:
        raise RuntimeError("x")

    result = run_with_retry(
        fn,
        RetryPolicy(max_attempts=5, base_delay=2.0, max_delay=5.0),
        sleep_fn=sleeps.append,
    )
    assert result.outcome.attempts == 5
    assert result.waits == [2.0, 4.0, 5.0, 5.0]
    assert sleeps == [2.0, 4.0, 5.0, 5.0]


def test_run_with_retry_fingerprint_hit_marks_reused_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_fingerprints: list[str] = []

    def fake_existing(policy: RetryPolicy, *, fingerprint: str = "") -> list[str]:
        seen_fingerprints.append(fingerprint)
        return ["sess-9"]

    monkeypatch.setattr(retry, "existing_session_ids", fake_existing)
    sleeps: list[float] = []

    def fn(attempt: int) -> str:
        raise RuntimeError(f"e{attempt}")

    result = run_with_retry(
        fn,
        RetryPolicy(max_attempts=2, base_delay=1.0, check_history=True),
        fingerprint="fp-1",
        sleep_fn=sleeps.append,
    )
    assert result.outcome.ok is False
    assert result.outcome.reused_session is True
    assert result.outcome.attempts == 2
    assert result.outcome.error == "RuntimeError: e2"
    assert result.history == [{"id": "sess-9"}]
    assert seen_fingerprints == ["fp-1"]
    assert sleeps == [1.0]


def test_run_with_retry_fingerprint_miss_keeps_reused_session_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[str] = []

    def fake_existing(policy: RetryPolicy, *, fingerprint: str = "") -> list[str]:
        called.append(fingerprint)
        return []

    monkeypatch.setattr(retry, "existing_session_ids", fake_existing)
    sleeps: list[float] = []

    def fn(attempt: int) -> str:
        raise RuntimeError("x")

    result = run_with_retry(
        fn, RetryPolicy(max_attempts=1), fingerprint="fp-2", sleep_fn=sleeps.append
    )
    assert result.outcome.ok is False
    assert result.outcome.reused_session is False
    assert result.history == []
    assert called == ["fp-2"]


def test_run_with_retry_does_not_query_history_when_successful(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[str] = []

    def fake_existing(policy: RetryPolicy, *, fingerprint: str = "") -> list[str]:
        called.append(fingerprint)
        return ["should-not-matter"]

    monkeypatch.setattr(retry, "existing_session_ids", fake_existing)

    def fn(attempt: int) -> str:
        return "ok"

    result = run_with_retry(fn, RetryPolicy(max_attempts=2), fingerprint="fp-3")
    assert result.outcome.ok is True
    assert result.outcome.reused_session is False
    assert called == []


def test_run_with_retry_empty_fingerprint_never_queries_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[str] = []

    def fake_existing(policy: RetryPolicy, *, fingerprint: str = "") -> list[str]:
        called.append(fingerprint)
        return ["sess-x"]

    monkeypatch.setattr(retry, "existing_session_ids", fake_existing)

    def fn(attempt: int) -> str:
        raise RuntimeError("x")

    result = run_with_retry(fn, RetryPolicy(max_attempts=1, check_history=True))
    assert result.outcome.ok is False
    assert result.outcome.reused_session is False
    assert called == []
