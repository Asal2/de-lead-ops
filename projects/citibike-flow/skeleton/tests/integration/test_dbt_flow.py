"""M2a end to end: fixture zips -> `stage` CLI -> `dbt build` -> fct_trips + reconciliation.

Real data flow, no network: two months are staged by the real `stage.main` (download
check, CRC, dedupe), then `dbt build` runs the models and every test. The fixture holds
one row for each quality flag, both DST transitions and every dedupe case, so the
expected counts are exact. A rebuild must give identical content checksums (P11), and a
stage report that disagrees with the staged Parquet must fail the build (P12).
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import duckdb
import pytest

from citibike_flow.checksum import content_checksum
from tests.conftest import CURRENT_HEADER, current_rows, station, write_gbfs_day, write_trip_zip
from tests.integration.test_stage_flow import Bucket, _plan, _run

DBT_SRC = Path(__file__).resolve().parents[2] / "dbt"
DBT = str(Path(sys.executable).parent / "dbt")


def _csv(rows: list[list[str]]) -> str:
    return ",".join(CURRENT_HEADER) + "\n" + "\n".join(",".join(r) for r in rows) + "\n"


def _trip(
    rid: str, start: str, end: str, s_id: str = "5001.01", e_id: str = "5002.00"
) -> list[str]:
    return [
        rid, "classic_bike", start, end, "A St", s_id, "B St", e_id,
        "40.7", "-73.9", "40.71", "-73.91", "member",
    ]  # fmt: skip


def _nov_rows() -> list[list[str]]:
    base = [
        [r[0], r[1], "2025-11" + r[2][7:], "2025-11" + r[3][7:], *r[4:]] for r in current_rows(100)
    ]
    conflict = list(base[1])
    conflict[12] = "casual" if conflict[12] == "member" else "member"
    special = [
        _trip("RNEG", "2025-11-05 10:00:00", "2025-11-05 09:59:00"),  # bad_duration
        _trip("RLONG", "2025-11-05 10:00:00", "2025-11-06 11:00:00"),  # bad_duration (25 h)
        _trip("RSHORT", "2025-11-05 10:00:00", "2025-11-05 10:00:30", e_id="5001.01"),
        _trip("RQUICK", "2025-11-05 10:00:00", "2025-11-05 10:00:30"),  # clean: other station
        _trip("RNOEND", "2025-11-05 10:00:00", "2025-11-05 10:20:00", e_id=""),  # dockless
        _trip("RLATE", "2025-12-01 00:05:00", "2025-12-01 00:25:00"),  # out_of_month
        # Fall-back 2025-11-02: 01:50 EDT -> 01:10 EST is a real 20-minute ride that
        # reads as -40 min when both times take the later (EST) instant.
        _trip("RFB1", "2025-11-02 01:50:00", "2025-11-02 01:10:00"),
        _trip("RFB2", "2025-11-02 01:20:00", "2025-11-02 01:40:00"),  # ambiguous, 20 min
    ]
    null_id = ["", *base[2][1:]]
    return [*base[:50], base[0], null_id, *special, *base[50:], conflict]


def _mar_rows() -> list[list[str]]:
    base = [
        [r[0], r[1], "2025-03" + r[2][7:], "2025-03" + r[3][7:], *r[4:]]
        for r in current_rows(40, start=500)
    ]
    # Spring-forward 2025-03-09: 02:30 local never happened; flagged, kept.
    return [*base, _trip("RGAP", "2025-03-09 02:30:00", "2025-03-09 03:40:00")]


@pytest.fixture
def bucket(tmp_path: Path) -> Path:
    b = tmp_path / "bucket"
    b.mkdir()
    rows = _nov_rows()
    half = len(rows) // 2
    write_trip_zip(
        b / "202511-citibike-tripdata.zip",
        {
            "202511-citibike-tripdata_1.csv": _csv(rows[:half]),
            "202511-citibike-tripdata_2.csv": _csv(rows[half:]),
        },
    )
    write_trip_zip(
        b / "202503-citibike-tripdata.zip", {"202503-citibike-tripdata.csv": _csv(_mar_rows())}
    )
    return b


MONTHS = {"2025-03": "202503-citibike-tripdata.zip", "2025-11": "202511-citibike-tripdata.zip"}


def project_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the dbt project with every path pointed into tmp_path (no GBFS days)."""
    proj = tmp_path / "dbt"
    shutil.copytree(DBT_SRC, proj, ignore=shutil.ignore_patterns("target", "logs"))
    monkeypatch.setenv("CBF_DUCKDB_PATH", str(tmp_path / "wh.duckdb"))
    monkeypatch.setenv("CBF_STAGED_TRIPS", str(tmp_path / "staged/month=*/trips.parquet"))
    monkeypatch.setenv("CBF_STAGE_REPORT", str(tmp_path / "stage_report.json"))
    monkeypatch.setenv("CBF_GBFS", str(tmp_path / "gbfs/dt=*.csv.gz"))
    monkeypatch.setenv("CBF_DUCKDB_TEMP", str(tmp_path / "duck_tmp"))
    monkeypatch.setenv("DBT_TARGET_PATH", str(tmp_path / "target"))
    monkeypatch.setenv("DBT_LOG_PATH", str(tmp_path / "logs"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    # The runner is UTC; a developer laptop may not be. Results must not depend on it.
    monkeypatch.setenv("TZ", "Asia/Kathmandu")
    return proj


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    proj = project_env(tmp_path, monkeypatch)
    # One GBFS day before both months, listing every fixture station: every trip joins
    # a gbfs_observed version (the SCD2 cases live in test_scd2_flow.py).
    ids = [f"{5000 + i}.0{j}" for i in range(7) for j in range(2)]
    write_gbfs_day(tmp_path / "gbfs", "2025-01-01", [station(s) for s in ids])
    return proj


def _build(proj: Path) -> tuple[bool, dict[str, str]]:
    # A subprocess, like the pipeline: dbt-duckdb keeps its DuckDB handle open in-process.
    res = subprocess.run(  # noqa: S603
        [DBT, "build", "--project-dir", str(proj), "--profiles-dir", str(proj)],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    print(res.stdout[-4000:], res.stderr[-2000:])
    results = json.loads((Path(os.environ["DBT_TARGET_PATH"]) / "run_results.json").read_text())
    status = {r["unique_id"]: r["status"] for r in results["results"]}
    return res.returncode == 0, status


def _query(tmp_path: Path, sql: str) -> list[tuple[Any, ...]]:
    con = duckdb.connect(str(tmp_path / "wh.duckdb"), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _checksums(tmp_path: Path) -> dict[str, tuple[int, str]]:
    con = duckdb.connect(str(tmp_path / "wh.duckdb"), read_only=True)
    try:
        return {
            r: content_checksum(con, r)
            for r in (
                "fct_trips",
                "rpt_reconciliation",
                "dim_station_scd2",
                "mart_station_hourly_flow",
                "mart_station_imbalance_monthly",
            )  # fmt: skip
        }
    finally:
        con.close()


def _stage(tmp_path: Path, bucket: Path) -> None:
    rc, _, _ = _run(tmp_path, _plan(bucket, MONTHS, set()), Bucket(bucket))
    assert rc == 0


def test_build_flags_reconciles_and_rebuilds_identically(
    project: Path, tmp_path: Path, bucket: Path
) -> None:
    _stage(tmp_path, bucket)
    ok, status = _build(project)
    assert ok
    assert not [k for k, v in status.items() if v not in ("success", "pass")], status

    recon = {
        r[0]: r[1:]
        for r in _query(
            tmp_path,
            "SELECT month, file_rows, null_ride_id, exact_duplicates, conflict_duplicates, "
            "stg_rows, clean_rows, flagged_rows, bad_duration, short_same_station, "
            "unknown_station, out_of_month, dst_ambiguous, dst_gap, duration_dst_adjusted "
            "FROM rpt_reconciliation",
        )
    }
    # Nov: 100 base + 1 exact dup + 1 null id + 8 special + 1 conflict = 111 file rows;
    # 108 staged. Flagged: RNEG, RLONG (duration), RSHORT, RNOEND, RLATE = 5.
    assert recon["2025-11"] == (111, 1, 1, 1, 108, 103, 5, 2, 1, 1, 1, 2, 0, 1)
    # Mar: 40 base + RGAP. RGAP reads 03:30 -> 03:40 EDT = 10 min: kept, flagged dst_gap.
    assert recon["2025-03"] == (41, 0, 0, 0, 41, 41, 0, 0, 0, 0, 0, 0, 1, 0)

    trips = {
        r[0]: r[1:]
        for r in _query(
            tmp_path,
            "SELECT ride_id, duration_s, duration_dst_adjusted, dst_ambiguous, dst_gap, "
            "is_clean, strftime(started_at_utc, '%H:%M'), dt::VARCHAR, start_hour "
            "FROM fct_trips WHERE ride_id IN ('RFB1', 'RFB2', 'RGAP', 'R000001')",
        )
    }
    assert trips["RFB1"] == (1200, True, True, False, True, "06:50", "2025-11-02", 1)
    assert trips["RFB2"] == (1200, False, True, False, True, "06:20", "2025-11-02", 1)
    assert trips["RGAP"] == (600, False, False, True, True, "07:30", "2025-03-09", 2)
    # A plain EST trip: 2025-11-02 08:01 local = 13:01 UTC, one hour long.
    assert trips["R000001"][:2] == (3600, False)
    assert trips["R000001"][5:7] == ("13:01", "2025-11-02")

    stations = _query(
        tmp_path,
        "SELECT count(*), count_if(unmatched_station), "
        "count_if(start_attr_source = 'gbfs_observed'), count(end_station_key) FROM fct_trips",
    )
    # 149 trips, none unmatched; RNOEND has no end id, so 148 end keys.
    assert stations == [(149, 0, 149, 148)]
    shares = _query(tmp_path, "SELECT month, gbfs_matched_share, fct_rows FROM rpt_reconciliation")
    assert sorted(shares) == [("2025-03", 1.0, 41), ("2025-11", 1.0, 108)]

    first = _checksums(tmp_path)
    assert first["fct_trips"][0] == 149

    # Re-run the whole batch on the same input: same rows, same content, no duplicates.
    _stage(tmp_path, bucket)
    ok, _ = _build(project)
    assert ok
    assert _checksums(tmp_path) == first
    dups = _query(tmp_path, "SELECT count(*) - count(DISTINCT (month, ride_id)) FROM fct_trips")
    assert dups == [(0,)]


def _rewrite_report(tmp_path: Path, change: Any) -> None:
    path = tmp_path / "stage_report.json"
    report = json.loads(path.read_text())
    change(report)
    path.write_text(json.dumps(report))


def _fails(project: Path, test_id: str) -> None:
    """The build fails, and the named test (dbt may append a hash to the id) is a fail."""
    ok, status = _build(project)
    assert not ok
    hits = {k: v for k, v in status.items() if k == test_id or k.startswith(test_id + ".")}
    assert list(hits.values()) == ["fail"], status


RECON = "test.citibike_flow.assert_reconciliation"


def test_report_that_disagrees_with_staged_parquet_fails(
    project: Path, tmp_path: Path, bucket: Path
) -> None:
    _stage(tmp_path, bucket)

    def off_by_one(r: dict[str, Any]) -> None:  # stage and dbt disagree; file eq holds
        r["months"]["2025-11"]["staged_rows"] -= 1
        r["months"]["2025-11"]["exact_duplicates"] += 1

    _rewrite_report(tmp_path, off_by_one)
    _fails(project, RECON)

    _stage(tmp_path, bucket)  # a missing count must fail, not compare as NULL
    _rewrite_report(tmp_path, lambda r: r["months"]["2025-11"].pop("staged_rows"))
    _fails(project, "test.citibike_flow.not_null_stg_stage_report_staged_rows")

    _stage(tmp_path, bucket)  # a staged month the report does not know
    _rewrite_report(tmp_path, lambda r: r["months"].pop("2025-11"))
    _fails(project, RECON)

    _stage(tmp_path, bucket)  # a new report format fails by name
    _rewrite_report(tmp_path, lambda r: r.update(schema_version=4))
    ok, status = _build(project)
    assert not ok
    failed = {k for k, v in status.items() if v == "fail"}
    assert any("accepted_values_stg_stage_report_schema_version" in k for k in failed), failed


def test_duplicate_ride_in_a_month_fails_the_build(
    project: Path, tmp_path: Path, bucket: Path
) -> None:
    _stage(tmp_path, bucket)
    part = tmp_path / "staged/month=2025-03/trips.parquet"
    con = duckdb.connect()
    con.read_parquet(str(part)).create_view("t")
    con.execute(
        f"COPY (SELECT * FROM t UNION ALL (SELECT * FROM t LIMIT 1)) TO '{part}.new' "
        "(FORMAT parquet)"
    )
    con.close()
    Path(f"{part}.new").replace(part)
    ok, status = _build(project)
    assert not ok
    failed = {k for k, v in status.items() if v in ("fail", "error")}
    assert any(k.startswith("test.citibike_flow.unique_stg_trips_") for k in failed), failed
    # dbt build skips everything downstream of a failed test: no mart is (re)built.
    assert status["model.citibike_flow.fct_trips"] == "skipped"
