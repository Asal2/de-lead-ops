"""M2b end to end: GBFS day files + staged trips -> `dbt build` -> dim_station_scd2 + ASOF join.

Completion criterion 4 on fixtures, through the real flow (gbfs file writer, `stage` CLI,
dbt subprocess). Observed GBFS days (D1..D6) with two calendar gap days:

    date   12-01 12-02 [12-03] 12-04 12-05 12-06 [12-07] 12-08
    day    D1    D2    gap     D3    D4    D5    gap     D6
    A      20    20            25    25    25            20     capacity A -> B -> A
    B      20    20            20    20    20            20     never changes
    C      20    20            -     -     30            30     2 missing days, bridged
    E      20    20            -     -     -             -      retired on D3 (12-04)
    F      -     20            -     -     -             20     retired on D3, reappears
    G      20    20            -     -     20            20     bridged, same attributes

Trips in Nov 2025 (before the first GBFS day) join trip_file_inferred versions,
including a DST fall-back ride that is flagged and kept.
"""

from pathlib import Path

import pytest

from tests.conftest import CURRENT_HEADER, station, write_gbfs_day, write_trip_zip
from tests.integration.test_dbt_flow import _build, _checksums, _query, project_env
from tests.integration.test_stage_flow import Bucket, _plan, _run

A, B, C, E, F, G, H = "6000.00", "6001.00", "6002.00", "6004.00", "6005.00", "6006.00", "9999.00"

DAYS: dict[str, dict[str, int]] = {
    "2025-12-01": {A: 20, B: 20, C: 20, E: 20, G: 20},
    "2025-12-02": {A: 20, B: 20, C: 20, E: 20, F: 20, G: 20},
    "2025-12-04": {A: 25, B: 20},
    "2025-12-05": {A: 25, B: 20},
    "2025-12-06": {A: 25, B: 20, C: 30, G: 20},
    "2025-12-08": {A: 20, B: 20, C: 30, F: 20, G: 20},
}


def _trip(rid: str, start: str, end: str, s_id: str, e_id: str, lat: str = "40.7") -> str:
    return ",".join(
        [rid, "classic_bike", start, end, f"Old {s_id}", s_id, f"Old {e_id}", e_id,
         lat, "-73.9", "40.71", "-73.91", "member"]
    )  # fmt: skip


NOV = [
    # Fall-back 2025-11-02: 01:50 EDT -> 01:10 EST, a real 20-minute ride.
    _trip("TDST", "2025-11-02 01:50:00", "2025-11-02 01:10:00", A, E),
    _trip("TNOV", "2025-11-10 08:00:00", "2025-11-10 08:10:00", E, A, lat="40.8"),
    _trip("TNOV2", "2025-11-11 08:00:00", "2025-11-11 08:10:00", E, A, lat="40.9"),
]
DEC = [
    _trip("TA2", "2025-12-04 10:00:00", "2025-12-04 10:10:00", A, B),  # A version 2
    _trip("TF_GAP", "2025-12-03 10:00:00", "2025-12-03 10:10:00", F, B),  # gap day: F v1
    _trip("TF_GONE", "2025-12-05 10:00:00", "2025-12-05 10:10:00", F, B),  # F retired
    _trip("TC", "2025-12-05 10:00:00", "2025-12-05 10:10:00", C, B),  # bridged: C v1
    _trip("TH", "2025-12-05 10:00:00", "2025-12-05 10:10:00", H, B),  # never in GBFS
]
MONTHS = {"2025-11": "202511-citibike-tripdata.zip", "2025-12": "202512-citibike-tripdata.zip"}


def _csv(lines: list[str]) -> str:
    return ",".join(CURRENT_HEADER) + "\n" + "\n".join(lines) + "\n"


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    proj = project_env(tmp_path, monkeypatch)
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    write_trip_zip(bucket / MONTHS["2025-11"], {"202511-citibike-tripdata.csv": _csv(NOV)})
    write_trip_zip(bucket / MONTHS["2025-12"], {"202512-citibike-tripdata.csv": _csv(DEC)})
    rc, _, _ = _run(tmp_path, _plan(bucket, MONTHS, set()), Bucket(bucket))
    assert rc == 0
    return proj


def _write_days(tmp_path: Path, upto: str) -> None:
    for dt, caps in DAYS.items():
        if dt <= upto:
            write_gbfs_day(tmp_path / "gbfs", dt, [station(s, c) for s, c in caps.items()])


def _gbfs_versions(tmp_path: Path) -> dict[str, list[tuple[str, str | None, str | None, int]]]:
    rows = _query(
        tmp_path,
        "SELECT short_name, strftime(valid_from, '%m-%d'), strftime(valid_to, '%m-%d'), "
        "strftime(observed_after, '%m-%d'), capacity FROM dim_station_scd2 "
        "WHERE attr_source = 'gbfs_observed' ORDER BY short_name, valid_from",
    )
    out: dict[str, list[tuple[str, str | None, str | None, int]]] = {}
    for short, *rest in rows:
        out.setdefault(short, []).append(tuple(rest))  # type: ignore[arg-type]
    return out


def _trips(tmp_path: Path) -> dict[str, tuple[object, ...]]:
    rows = _query(
        tmp_path,
        "SELECT t.ride_id, t.start_attr_source, strftime(d.valid_from, '%m-%d'), d.capacity, "
        "t.unmatched_station, t.unknown_station, t.dst_ambiguous, t.duration_s "
        "FROM fct_trips t LEFT JOIN dim_station_scd2 d "
        "ON d.station_version_key = t.start_station_key",
    )
    return {r[0]: r[1:] for r in rows}


def test_scd2_versions_retirement_and_asof_join(staged: Path, tmp_path: Path) -> None:
    # Through D4 only: F has been missing 2 observed days (12-04, 12-05; 12-03 had no
    # file and does not count), so it is not retired yet.
    _write_days(tmp_path, "2025-12-05")
    ok, status = _build(staged)
    failed = {k for k, v in status.items() if v in ("fail", "error")}
    # The only failure is P6: TH's id 9999.00 is not a GBFS short_name.
    assert not ok
    assert [k.split(".")[2] for k in failed] == ["assert_station_match_share"], failed
    v = _gbfs_versions(tmp_path)
    assert v[F] == [("12-02", None, "12-01", 20)]
    assert v[E] == [("12-01", None, None, 20)]  # missing 2 observed days: still open

    # All six observed days.
    _write_days(tmp_path, "2025-12-08")
    ok, status = _build(staged)
    failed = {k for k, v in status.items() if v in ("fail", "error")}
    assert [k.split(".")[2] for k in failed] == ["assert_station_match_share"], failed
    v = _gbfs_versions(tmp_path)
    # Capacity A -> B -> A: three versions. The first change happened in (12-02, 12-04]:
    # the gap day 12-03 widens observed_after and makes no version.
    assert v[A] == [
        ("12-01", "12-04", None, 20),
        ("12-04", "12-08", "12-02", 25),
        ("12-08", None, "12-06", 20),
    ]
    assert v[B] == [("12-01", None, None, 20)]
    # C missed 2 observed days (bridged) and came back with a new capacity: the change
    # happened after C's own last sighting (12-02), not after the feed's previous day.
    assert v[C] == [("12-01", "12-06", None, 20), ("12-06", None, "12-02", 30)]
    # F: present -> absent for 3 observed days across a gap -> retired from the first
    # missing observed day (12-04, not the gap day 12-03); reappears as a new version.
    assert v[F] == [("12-02", "12-04", "12-01", 20), ("12-08", None, "12-06", 20)]
    assert v[G] == [("12-01", None, None, 20)]
    assert v[E] == [("12-01", "12-04", None, 20)]

    inferred = _query(
        tmp_path,
        "SELECT short_name, strftime(valid_from, '%Y-%m-%d'), strftime(valid_to, '%Y-%m-%d'), "
        "name, lat, capacity FROM dim_station_scd2 WHERE attr_source = 'trip_file_inferred' "
        "ORDER BY short_name",
    )
    assert inferred == [
        # A: start side of TDST (40.7) and end side of TNOV/TNOV2 (40.71).
        (A, "2025-11-01", "2025-12-01", "Old 6000.00", 40.71, None),
        # E: start side of TNOV/TNOV2 (40.8, 40.9) and end side of TDST (40.71).
        (E, "2025-11-01", "2025-12-01", "Old 6004.00", 40.8, None),
    ]

    t = _trips(tmp_path)
    # A trip before the first GBFS day joins a trip_file_inferred version; the DST
    # fall-back ride is flagged and kept (20 minutes after the repair).
    assert t["TDST"] == ("trip_file_inferred", "11-01", None, False, False, True, 1200)
    assert t["TNOV"][:5] == ("trip_file_inferred", "11-01", None, False, False)
    assert t["TA2"][:5] == ("gbfs_observed", "12-04", 25, False, False)
    assert t["TF_GAP"][:5] == ("gbfs_observed", "12-02", 20, False, False)
    assert t["TC"][:5] == ("gbfs_observed", "12-01", 20, False, False)
    # Retired and never-seen stations: the row is kept, the key is NULL, flagged.
    assert t["TF_GONE"][:5] == (None, None, None, True, True)
    assert t["TH"][:5] == (None, None, None, True, True)

    recon = _query(
        tmp_path,
        "SELECT month, stg_rows, fct_rows, unmatched_station, gbfs_matched_share "
        "FROM rpt_reconciliation ORDER BY month",
    )
    # Dec: 10 non-NULL ids, one (9999.00) never in GBFS -> 0.9 < 0.95 (P6 test fails).
    assert recon == [("2025-11", 3, 3, 0, 1.0), ("2025-12", 5, 5, 2, 0.9)]

    # Rebuild on the same inputs: identical content (P11).
    first = _checksums(tmp_path)
    _build(staged)
    assert _checksums(tmp_path) == first
