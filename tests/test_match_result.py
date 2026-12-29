"""``core.match_result`` 单测 —— dedup 消费唯一口径。

下游三处（trim15concat / package / cover）共用 :func:`dedup_dropped_group_ids`，
本文件锁定它的容错口径：缺失 / 损坏 / 结构异常一律返回空集（不抛错、不阻断）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from liveclip.core.match_result import (
    MATCH_RESULT_REL,
    dedup_dropped_group_ids,
    kept_group_ids,
    load_match_result,
)


def _write(recut_dir: Path, payload: Any) -> Path:
    path = recut_dir / MATCH_RESULT_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_match_result_rel_points_to_match_subdir() -> None:
    assert MATCH_RESULT_REL == "match/match_result.json"


def test_load_match_result_reads_valid_dict(tmp_path: Path) -> None:
    payload = {"params": {"mode": "llm"}, "groups": [{"group_id": 1}]}
    _write(tmp_path, payload)
    assert load_match_result(tmp_path) == payload


def test_load_match_result_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_match_result(tmp_path) is None


def test_load_match_result_corrupt_json_returns_none(tmp_path: Path) -> None:
    path = tmp_path / MATCH_RESULT_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not valid json", encoding="utf-8")
    assert load_match_result(tmp_path) is None


def test_load_match_result_non_dict_root_returns_none(tmp_path: Path) -> None:
    _write(tmp_path, [{"group_id": 1}])
    assert load_match_result(tmp_path) is None


def test_dedup_dropped_group_ids_parses_group_ids(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "dedup": {
                "kept": [{"group_id": 17}],
                "dropped": [
                    {"group_id": 19, "sku": "101-25C10"},
                    {"group_id": "25"},
                    {"group_id": "abc"},
                    {"group_id": None},
                    {"no_group_id": 1},
                    "not-a-dict",
                ],
            }
        },
    )
    assert dedup_dropped_group_ids(tmp_path) == {19, 25}


def test_dedup_dropped_group_ids_missing_or_malformed_returns_empty(tmp_path: Path) -> None:
    # 1) 文件缺失
    assert dedup_dropped_group_ids(tmp_path) == set()

    # 2) dedup 块缺失
    _write(tmp_path, {"groups": []})
    assert dedup_dropped_group_ids(tmp_path) == set()

    # 3) dedup 不是 dict
    _write(tmp_path, {"dedup": ["x"]})
    assert dedup_dropped_group_ids(tmp_path) == set()

    # 4) 没有 dropped 字段
    _write(tmp_path, {"dedup": {"kept": []}})
    assert dedup_dropped_group_ids(tmp_path) == set()

    # 5) dropped 不是 list
    _write(tmp_path, {"dedup": {"dropped": {"group_id": 1}}})
    assert dedup_dropped_group_ids(tmp_path) == set()


def test_dedup_dropped_group_ids_corrupt_file_returns_empty(tmp_path: Path) -> None:
    path = tmp_path / MATCH_RESULT_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    assert dedup_dropped_group_ids(tmp_path) == set()


def test_kept_group_ids_missing_or_malformed_returns_none(tmp_path: Path) -> None:
    # 1) 文件缺失 → None（match 没跑）
    assert kept_group_ids(tmp_path) is None

    # 2) 损坏文件 → None
    path = tmp_path / MATCH_RESULT_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    assert kept_group_ids(tmp_path) is None

    # 3) 无 dedup 块 → None
    _write(tmp_path, {"groups": []})
    assert kept_group_ids(tmp_path) is None

    # 4) dedup 不是 dict → None
    _write(tmp_path, {"dedup": ["x"]})
    assert kept_group_ids(tmp_path) is None

    # 5) 无 kept 字段 → None
    _write(tmp_path, {"dedup": {"dropped": [{"group_id": 1}]}})
    assert kept_group_ids(tmp_path) is None

    # 6) kept 不是 list → None
    _write(tmp_path, {"dedup": {"kept": "7"}})
    assert kept_group_ids(tmp_path) is None


def test_kept_group_ids_empty_list_returns_empty_set(tmp_path: Path) -> None:
    _write(tmp_path, {"dedup": {"kept": [], "dropped": []}})
    result = kept_group_ids(tmp_path)
    assert result == set()
    assert result is not None


def test_kept_group_ids_parses_int_list_and_skips_invalid(tmp_path: Path) -> None:
    _write(tmp_path, {"dedup": {"kept": [7, 4, "9", None, "abc", True, 3.5]}})
    assert kept_group_ids(tmp_path) == {7, 4}
