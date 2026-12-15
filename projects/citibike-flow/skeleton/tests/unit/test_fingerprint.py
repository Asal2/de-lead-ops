from typing import Any

import pytest

from citibike_flow import fingerprint as fpm

A = {"key": "202511-citibike-tripdata_1.zip", "size": 10, "last_modified": "2025-12-01T08:00:00Z",
     "yearly": False}  # fmt: skip
B = {**A, "key": "202511-citibike-tripdata_2.zip", "size": 20}
MONTHS = {"2025-11": [A, B]}
G = {"days": 40, "digest": "0" * 64}


def test_same_inputs_in_any_order_or_time_format_hash_the_same() -> None:
    a = fpm.fingerprint(MONTHS, G)
    c = {**A, "last_modified": "2025-12-01T03:00:00-05:00"}  # same instant, other format
    assert fpm.fingerprint({"2025-11": [B, c]}, G) == a
    assert len(a) == 64


@pytest.mark.parametrize(
    ("months", "gbfs"),
    [
        ({"2025-11": [{**A, "size": 11}, B]}, G),
        ({"2025-11": [{**A, "last_modified": "2025-12-01T08:00:01Z"}, B]}, G),
        ({"2025-11": [{**A, "key": "x.zip"}, B]}, G),
        ({"2025-11": [{**A, "yearly": True}, B]}, G),
        ({"2025-11": [A]}, G),
        ({"2025-10": [A, B]}, G),
        (MONTHS, {"days": 41, "digest": "0" * 64}),
        (MONTHS, {"days": 40, "digest": "1" * 64}),
    ],
)
def test_any_input_change_moves_the_hash(months: dict[str, Any], gbfs: dict[str, Any]) -> None:
    assert fpm.fingerprint(months, gbfs) != fpm.fingerprint(MONTHS, G)


@pytest.mark.parametrize(
    "bad",
    [
        [{**A, "size": "10"}],
        [{**A, "size": True}],
        [{**A, "size": -1}],
        [{**A, "yearly": "false"}],
        [{**A, "last_modified": "2025-12-01T08:00:00"}],  # no timezone
        [{**A, "key": ""}],
        [A, A],  # a key twice
        [],
        ["k.zip"],
    ],
)
def test_bad_refs_are_rejected(bad: list[Any]) -> None:
    with pytest.raises(ValueError):
        fpm.refs(bad)


@pytest.mark.parametrize(
    ("days", "digest"),
    [(0, "0" * 64), (True, "0" * 64), ("4", "0" * 64), (4, "0" * 63), (4, "G" * 64)],
)
def test_bad_gbfs_part_is_rejected(days: Any, digest: Any) -> None:
    with pytest.raises(ValueError, match="gbfs"):
        fpm.fingerprint(MONTHS, {"days": days, "digest": digest})


def test_month_inputs_reads_a_v3_report() -> None:
    rep = {"schema_version": 3, "months": {"2025-11": {"staged_rows": 1, "inputs": [B, A]}}}
    assert fpm.month_inputs(rep) == {
        "2025-11": [
            {"key": A["key"], "last_modified": "2025-12-01T08:00:00.000Z", "size": 10,
             "yearly": False},
            {"key": B["key"], "last_modified": "2025-12-01T08:00:00.000Z", "size": 20,
             "yearly": False},
        ]
    }  # fmt: skip


@pytest.mark.parametrize(
    ("rep", "match"),
    [
        ({"schema_version": 2, "months": {"2025-11": {}}}, "schema_version"),
        ([], "schema_version"),
        ({"schema_version": 3, "months": {}}, "no months"),
        ({"schema_version": 3, "months": {"2025-13": {"inputs": [A]}}}, "bad month"),
        ({"schema_version": 3, "months": {"2025-11": {"sources": ["k"]}}}, "no inputs"),
    ],
)
def test_month_inputs_rejects_other_reports(rep: Any, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        fpm.month_inputs(rep)
