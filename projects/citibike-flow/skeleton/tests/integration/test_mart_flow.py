"""M2c end to end: fixture zips -> `stage` CLI -> `dbt build` -> station flow marts.

A small hand-made month (2025-11, GBFS short_name ids) and its 2019 baseline (integer
ids, as in legacy files) go through the real stage and dbt build. Every expected number
below is worked out by hand in the comments, so the marts are checked exactly: hourly
flow, net/imbalance ratios, peak ratios, ranks, and the nearest-station baseline match
(many-to-one, exact distance tie, out of range). The conservation test is shown to fail
on a tampered mart, the P6 gate is shown to apply to current-era months only, and a
rebuild gives identical content checksums (P11).
"""

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest

from tests.conftest import CURRENT_HEADER, station, write_gbfs_day, write_trip_zip
from tests.integration.test_dbt_flow import DBT, _build, _checksums, _query, project_env
from tests.integration.test_stage_flow import Bucket, _plan, _run

# Current-era stations (GBFS day 2025-01-01, before both months). 6004 is 33 m north of
# 6001; 6005 is far from everything.
CUR = {
    "6001.01": (40.7, -73.9),
    "6002.01": (40.71, -73.9),
    "6003.01": (40.72, -73.9),
    "6004.01": (40.7003, -73.9),
    "6005.01": (40.75, -73.9),
}
# Baseline stations (2019 ids; coordinates are inferred from the trips, P62). 79 and 80
# sit on the same spot (exact tie for 6002), 82 is 445 m from 6003 (out of range).
BASE = {"72": (40.7001, -73.9), "79": (40.71, -73.9), "80": (40.71, -73.9), "82": (40.724, -73.9)}
COORDS = CUR | BASE


def _trip(rid: str, s: str, e: str, start: str, end: str) -> list[str]:
    (slat, slng), (elat, elng) = COORDS.get(s, (0.0, 0.0)), COORDS.get(e, (0.0, 0.0))
    return [
        rid, "classic_bike", start, end, f"Name {s}", s, f"Name {e}", e,
        str(slat), str(slng), str(elat), str(elng), "member",
    ]  # fmt: skip


NOV_2025 = [
    # Mon 11-03, weekday AM (07-09 h)
    _trip("C01", "6001.01", "6002.01", "2025-11-03 08:00:00", "2025-11-03 08:20:00"),
    _trip("C02", "6001.01", "6002.01", "2025-11-03 08:10:00", "2025-11-03 08:30:00"),
    _trip("C03", "6001.01", "6003.01", "2025-11-03 08:30:00", "2025-11-03 08:50:00"),
    _trip("C04", "6004.01", "6002.01", "2025-11-03 07:15:00", "2025-11-03 07:35:00"),
    # weekday PM (16-18 h)
    _trip("C05", "6002.01", "6001.01", "2025-11-03 17:00:00", "2025-11-03 17:20:00"),
    _trip("C06", "6003.01", "6005.01", "2025-11-03 17:30:00", "2025-11-03 17:55:00"),
    # Sat 11-08
    _trip("C07", "6005.01", "6001.01", "2025-11-08 12:00:00", "2025-11-08 12:30:00"),
    # Fri 23:50 -> Sat 00:10: weekday h23 departure, weekend h0 arrival
    _trip("C08", "6002.01", "6003.01", "2025-11-07 23:50:00", "2025-11-08 00:10:00"),
    # Sun 11-02 fall-back hour: both land in weekend hour 1
    _trip("C09", "6001.01", "6002.01", "2025-11-02 01:10:00", "2025-11-02 01:30:00"),
    _trip("C10", "6002.01", "6001.01", "2025-11-02 01:40:00", "2025-11-02 01:50:00"),
    # Sun 11-30 -> Mon 12-01: stays in 2025-11, weekday h0 arrival
    _trip("C11", "6003.01", "6001.01", "2025-11-30 23:50:00", "2025-12-01 00:15:00"),
    # flagged, not in the marts: short same-station, dockless
    _trip("C12", "6001.01", "6001.01", "2025-11-03 10:00:00", "2025-11-03 10:00:30"),
    _trip("C13", "6001.01", "", "2025-11-03 10:00:00", "2025-11-03 10:20:00"),
]

NOV_2019 = [
    _trip("B01", "72", "79", "2019-11-04 08:00:00", "2019-11-04 08:20:00"),  # Mon AM
    _trip("B02", "72", "80", "2019-11-04 08:05:00", "2019-11-04 08:25:00"),  # Mon AM
    _trip("B03", "82", "72", "2019-11-05 17:00:00", "2019-11-05 17:20:00"),  # Tue PM
    _trip("B04", "79", "82", "2019-11-09 12:00:00", "2019-11-09 12:20:00"),  # Sat
]

MONTHS = {"2019-11": "201911-citibike-tripdata.zip", "2025-11": "202511-citibike-tripdata.zip"}


def _csv(rows: list[list[str]]) -> str:
    return ",".join(CURRENT_HEADER) + "\n" + "\n".join(",".join(r) for r in rows) + "\n"


@pytest.fixture
def bucket(tmp_path: Path) -> Path:
    b = tmp_path / "bucket"
    b.mkdir()
    write_trip_zip(b / MONTHS["2025-11"], {"202511-citibike-tripdata.csv": _csv(NOV_2025)})
    write_trip_zip(b / MONTHS["2019-11"], {"201911-citibike-tripdata.csv": _csv(NOV_2019)})
    return b


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gbfs_dt: str) -> Path:
    proj = project_env(tmp_path, monkeypatch)
    stations = [station(s, lat=lat, lon=lon) for s, (lat, lon) in CUR.items()]
    write_gbfs_day(tmp_path / "gbfs", gbfs_dt, stations)
    return proj


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return _project(tmp_path, monkeypatch, "2025-01-01")


def _stage(tmp_path: Path, bucket: Path, legacy: bool = True) -> None:
    rc, _, _ = _run(tmp_path, _plan(bucket, MONTHS, set()), Bucket(bucket))
    assert rc == 0
    if legacy:
        # The 2019 fixture uses the current header (the legacy mapping is M1c), so mark
        # the month the way M1c's stage will: era 'legacy'.
        path = tmp_path / "stage_report.json"
        report = json.loads(path.read_text())
        report["months"]["2019-11"]["era"] = "legacy"
        path.write_text(json.dumps(report))


MONTHLY_COLS = (
    "station_id, departures, arrivals, net_departures, imbalance_ratio, "
    "am_peak_net_per_weekday, pm_peak_net_per_weekday, am_peak_imbalance_ratio, "
    "pm_peak_imbalance_ratio, imbalance_rank, is_baseline"
)
BASELINE_COLS = (
    "station_id, baseline_month, baseline_station_id, baseline_distance_m, "
    "baseline_match_count, baseline_match_status, baseline_net_departures, "
    "baseline_imbalance_ratio, baseline_am_peak_imbalance_ratio, "
    "baseline_pm_peak_imbalance_ratio, imbalance_ratio_change, "
    "am_peak_imbalance_ratio_change, pm_peak_imbalance_ratio_change"
)
# Matches: 6001 -> 72 (11.1 m) and 6004 -> 72 (22.2 m): many-to-one, count 2.
# 6002 -> 79 (0 m, tied with 80; the lower id wins). 6003: 82 is 445 m away, 6005 has
# nothing near: baseline_month set, station columns NULL, status none_in_range.
_NONE = ("2019-11", None, None, None, "none_in_range", None, None, None, None, None, None, None)
EXPECTED_BASELINE = {
    "6001.01": ("2019-11", "72", 11.1, 2, "matched", 1, 0.333333, 1.0, -1.0, -0.333333, 0.0, 0.0),
    "6002.01": ("2019-11", "79", 0.0, 1, "matched", 0, 0.0, -1.0, None, -0.142857, 0.0, None),
    "6003.01": _NONE,
    "6004.01": ("2019-11", "72", 22.2, 2, "matched", 1, 0.333333, 1.0, -1.0, 0.666667, 0.0, None),
    "6005.01": _NONE,
}


def _monthly(tmp_path: Path, month: str, cols: str) -> dict[str, tuple[Any, ...]]:
    rows = _query(
        tmp_path,
        f"SELECT {cols} FROM mart_station_imbalance_monthly WHERE month = '{month}'",
    )
    return {r[0]: r[1:] for r in rows}


def test_marts_exact_and_rebuild_identically(project: Path, tmp_path: Path, bucket: Path) -> None:
    _stage(tmp_path, bucket)
    ok, status = _build(project)
    assert ok
    assert not [k for k, v in status.items() if v not in ("success", "pass")], status

    # 11 clean trips in 2025-11 (C12, C13 flagged); 20 weekdays and 10 weekend days.
    # dep: 6001 C01 C02 C03 C09 | 6002 C05 C08 C10 | 6003 C06 C11 | 6004 C04 | 6005 C07
    # arr: 6001 C05 C07 C10 C11 | 6002 C01 C02 C04 C09 | 6003 C03 C08 | 6005 C06
    # AM net (weekday 7-9 h): 6001 +3, 6002 -3, 6003 -1, 6004 +1; PM: 6002 +1, 6001 -1,
    # 6003 +1, 6005 -1. Rank by the larger |peak net|: 6001 and 6002 have 3 (tie -> id),
    # the rest 1 (by id). 6001 empties hardest at 8 h, though its whole day nets to 0.
    assert _monthly(tmp_path, "2025-11", MONTHLY_COLS) == {
        "6001.01": (4, 4, 0, 0.0, 0.15, -0.05, 1.0, -1.0, 1, False),
        "6002.01": (3, 4, -1, -0.142857, -0.15, 0.05, -1.0, 1.0, 2, False),
        "6003.01": (2, 2, 0, 0.0, -0.05, 0.05, -1.0, 1.0, 3, False),
        "6004.01": (1, 0, 1, 1.0, 0.05, 0.0, 1.0, None, 4, False),
        "6005.01": (1, 1, 0, 0.0, 0.0, -0.05, None, -1.0, 5, False),
    }
    # 2019-11: 21 weekdays. 72: dep 2 arr 1; 79: 1/1; 80: 0/1; 82: 1/1. Peak |net|:
    # 72 has 2, the rest 1.
    assert _monthly(tmp_path, "2019-11", MONTHLY_COLS) == {
        "72": (2, 1, 1, 0.333333, 0.095, -0.048, 1.0, -1.0, 1, True),
        "79": (1, 1, 0, 0.0, -0.048, 0.0, -1.0, None, 2, True),
        "80": (0, 1, -1, -1.0, -0.048, 0.0, -1.0, None, 3, True),
        "82": (1, 1, 0, 0.0, 0.0, 0.048, None, 1.0, 4, True),
    }
    assert _monthly(tmp_path, "2025-11", BASELINE_COLS) == EXPECTED_BASELINE
    base_rows = _monthly(tmp_path, "2019-11", BASELINE_COLS).values()
    assert all(r == (None, None, None, None, "is_baseline", *(None,) * 7) for r in base_rows)
    names = _query(
        tmp_path,
        "SELECT station_id, station_name, lat FROM mart_station_imbalance_monthly "
        "WHERE station_id IN ('6001.01', '72') ORDER BY 1",
    )
    assert names == [("6001.01", "Station 6001.01", 40.7), ("72", "Name 72", 40.7001)]

    hourly = {
        r[:4]: r[4:]
        for r in _query(
            tmp_path,
            "SELECT station_id, day_type, hour, days_of_type, departures, arrivals, "
            "net_departures, avg_net_per_day FROM mart_station_hourly_flow "
            "WHERE month = '2025-11'",
        )
    }
    assert hourly[("6002.01", "weekday", 23, 20)] == (1, 0, 1, 0.05)  # C08 leaves Fri
    assert hourly[("6003.01", "weekend", 0, 10)] == (0, 1, -1, -0.1)  # C08 lands Sat
    assert hourly[("6001.01", "weekend", 1, 10)] == (1, 1, 0, 0.0)  # fall-back C09/C10
    assert hourly[("6002.01", "weekend", 1, 10)] == (1, 1, 0, 0.0)
    assert hourly[("6001.01", "weekday", 0, 20)] == (0, 1, -1, -0.05)  # C11 lands Mon 12-01
    assert hourly[("6001.01", "weekday", 8, 20)] == (3, 0, 3, 0.15)
    assert sum(v[0] for v in hourly.values()) == sum(v[1] for v in hourly.values()) == 11

    # P6 is reported for the legacy month but not gated: its ids predate short_names.
    shares = _query(tmp_path, "SELECT month, era, gbfs_matched_share FROM rpt_reconciliation")
    assert sorted(shares) == [("2019-11", "legacy", 0.0), ("2025-11", "current", 1.0)]

    marts = ("mart_station_hourly_flow", "mart_station_imbalance_monthly")
    first = {k: v for k, v in _checksums(tmp_path).items() if k in marts}
    assert len(first) == 2
    _stage(tmp_path, bucket)
    ok, _ = _build(project)
    assert ok
    assert {k: v for k, v in _checksums(tmp_path).items() if k in marts} == first
    dups = _query(
        tmp_path,
        "SELECT count(*) - count(DISTINCT (month, station_id)) FROM mart_station_imbalance_monthly",
    )
    assert dups == [(0,)]


def _dbt_test(project: Path, select: str) -> dict[str, str]:
    import os
    import subprocess

    res = subprocess.run(  # noqa: S603
        [DBT, "test", "--select", select, "--project-dir", str(project),
         "--profiles-dir", str(project)],
        env=os.environ.copy(), capture_output=True, text=True, timeout=300, check=False,
    )  # fmt: skip
    print(res.stdout[-3000:])
    results = json.loads((Path(os.environ["DBT_TARGET_PATH"]) / "run_results.json").read_text())
    return {r["unique_id"].split(".")[2]: r["status"] for r in results["results"]}


def test_conservation_fails_on_a_tampered_mart(project: Path, tmp_path: Path, bucket: Path) -> None:
    _stage(tmp_path, bucket)
    ok, _ = _build(project)
    assert ok
    assert _dbt_test(project, "assert_mart_conserves_trips") == {
        "assert_mart_conserves_trips": "pass"
    }
    con = duckdb.connect(str(tmp_path / "wh.duckdb"))
    con.execute(
        "UPDATE mart_station_hourly_flow SET departures = departures + 1 "
        "WHERE month = '2025-11' AND station_id = '6001.01' AND hour = 8"
    )
    con.close()
    assert _dbt_test(project, "assert_mart_conserves_trips") == {
        "assert_mart_conserves_trips": "fail"
    }


def test_station_match_share_gates_current_era_only(
    project: Path, tmp_path: Path, bucket: Path
) -> None:
    # Without the legacy marker the 2019 month (share 0.0) is gated, and fails P6.
    _stage(tmp_path, bucket, legacy=False)
    ok, status = _build(project)
    assert not ok
    failed = {k for k, v in status.items() if v == "fail"}
    assert failed == {"test.citibike_flow.assert_station_match_share"}, failed


def test_baseline_match_before_the_first_gbfs_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bucket: Path
) -> None:
    """Production path (P5): the window predates the first GBFS day, so both sides of
    the match use coordinates inferred from the trips (code review #3)."""
    project = _project(tmp_path, monkeypatch, "2026-12-01")
    _stage(tmp_path, bucket)
    ok, status = _build(project)
    assert ok, status
    assert _monthly(tmp_path, "2025-11", BASELINE_COLS) == EXPECTED_BASELINE
    names = _query(
        tmp_path,
        "SELECT DISTINCT start_attr_source FROM fct_trips WHERE NOT unknown_station",
    )
    assert names == [("trip_file_inferred",)]
