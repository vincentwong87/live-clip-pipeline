"""发布模块单测（``src/liveclip/publish.py``）—— 定时取整 + 回读 HH:MM 解析。

纯逻辑，不连 Chrome / 不碰网络：
- ``_round_to_schedule_slot``：分钟向下取整到 5 的倍数、秒/微秒归零、保留 tzinfo
- ``TikTokPublisher._schedule_hm``：从回读串解析 HH:MM；空串/脏串/非时间格式 → ``None``
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from liveclip.publish import TikTokPublisher, _round_to_schedule_slot

TZ = timezone(timedelta(hours=8))


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (
            datetime(2026, 12, 21, 20, 3, 45, 123456, tzinfo=TZ),
            datetime(2026, 12, 21, 20, 0, 0, 0, tzinfo=TZ),
        ),
        (
            datetime(2026, 12, 21, 20, 5, 59, 999999, tzinfo=TZ),
            datetime(2026, 12, 21, 20, 5, 0, 0, tzinfo=TZ),
        ),
        (
            datetime(2026, 12, 21, 23, 59, 30, 0, tzinfo=TZ),
            datetime(2026, 12, 21, 23, 55, 0, 0, tzinfo=TZ),
        ),
        (
            datetime(2026, 12, 21, 0, 2, 15, 0, tzinfo=TZ),
            datetime(2026, 12, 21, 0, 0, 0, 0, tzinfo=TZ),
        ),
    ],
)
def test_publish_round_to_schedule_slot_floors_to_five_minutes(
    when: datetime, expected: datetime
) -> None:
    assert _round_to_schedule_slot(when) == expected


def test_publish_round_to_schedule_slot_preserves_tzinfo_and_zeros_subminute() -> None:
    when = datetime(2026, 12, 21, 20, 3, 45, 123456, tzinfo=TZ)
    rounded = _round_to_schedule_slot(when)
    assert rounded.tzinfo == TZ
    assert rounded.utcoffset() == timedelta(hours=8)
    assert rounded.second == 0
    assert rounded.microsecond == 0


def test_publish_schedule_hm_parses_hh_mm() -> None:
    assert TikTokPublisher._schedule_hm("20:00") == (20, 0)
    assert TikTokPublisher._schedule_hm("2026年12月21日 20:00") == (20, 0)
    assert TikTokPublisher._schedule_hm("09:05") == (9, 5)


def test_publish_schedule_hm_empty_or_dirty_returns_none() -> None:
    assert TikTokPublisher._schedule_hm("") is None
    assert TikTokPublisher._schedule_hm("   ") is None
    assert TikTokPublisher._schedule_hm("garbage") is None
    assert TikTokPublisher._schedule_hm("2026年12月21日") is None
    assert TikTokPublisher._schedule_hm("12点30分") is None
