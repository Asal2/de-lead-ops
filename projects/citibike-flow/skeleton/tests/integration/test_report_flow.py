"""M2d end to end: fixture zips -> `stage` -> `dbt build` -> `report` -> status.json.

Uses the hand-worked M2c fixture (2025-11 + its 2019 baseline), so every number in
status.json is known: 13 file rows in 2025-11 (11 clean; C12 short same-station and C13
dockless are flagged; C09/C10 fall in the fall-back hour), 4 in 2019-11. Then the ways
status.json could lie are each shown to fail loudly: a reconciliation break, a build that
skips the marts while the warehouse still holds the previous build's tables, a window
month that was never built, and run files that are not from a full `dbt build`.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import duckdb
import pytest

from citibike_flow import report
from tests.conftest import write_trip_zip
from tests.integration import test_mart_flow as mart
from tests.integration.test_dbt_flow import DBT, _build, _rewrite_report
from tests.integration.test_mart_flow import _stage

WINDOW = "2019-11,2025-11"


@pytest.fixture
def bucket(tmp_path: Path) -> Path:
    b = tmp_path / "bucket"
    b.mkdir()
    for month, rows in (("2025-11", mart.NOV_2025), ("2019-11", mart.NOV_2019)):
        key = mart.MONTHS[month]
        write_trip_zip(b / key, {key.replace(".zip", ".csv"): mart._csv(rows)})
    return b


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return mart._project(tmp_path, monkeypatch, "2025-01-01")


def _report(tmp_path: Path, window: str = WINDOW, out: str = "out") -> tuple[int, dict[str, Any]]:
    rc = report.main(
        [
            "--warehouse", str(tmp_path / "wh.duckdb"),
            "--target-dir", os.environ["DBT_TARGET_PATH"],
            "--out-dir", str(tmp_path / out),
            "--expected-months", window,
        ]
    )  # fmt: skip
    return rc, json.loads((tmp_path / out / "status.json").read_text())


def test_status_exact_and_rebuild_byte_identical(
    project: Path, tmp_path: Path, bucket: Path
) -> None:
    _stage(tmp_path, bucket)
    ok, _ = _build(project)
    assert ok
    rc, s = _report(tmp_path)
    assert rc == 0, s["problems"]
    assert s["ok"] and s["dbt"]["ok"] and s["problems"] == []
    assert s["dbt"]["failures"] == [] and s["dbt"]["warnings"] == []
    assert set(s["dbt"]["status_counts"]) == {"pass", "success"}
    assert s["window"] == ["2019-11", "2025-11"]
    assert s["thresholds"] == {"baseline_max_distance_m": 150.0, "min_station_match_share": 0.95}
    assert s["latest_gbfs_dt"] == "2025-01-01"

    base, nov = s["months"]
    all_true = {
        "rows_accounted": True,
        "dbt_reads_stage": True,
        "out_of_month_carried": True,
        "has_mart_rows": True,
    }
    assert (base["month"], base["era"], base["ok"], base["checks"]) == (
        "2019-11", "legacy", True, all_true,
    )  # fmt: skip
    assert (base["file_rows"], base["clean_rows"], base["start_inferred"]) == (4, 4, 4)
    assert base["gbfs_matched_share"] == 0.0  # integer ids: reported, not gated (P71)
    assert (nov["month"], nov["era"], nov["ok"], nov["checks"]) == (
        "2025-11", "current", True, all_true,
    )  # fmt: skip
    got = {k: nov[k] for k in ("file_rows", "staged_rows", "stg_rows", "fct_rows")}
    assert got == {"file_rows": 13, "staged_rows": 13, "stg_rows": 13, "fct_rows": 13}
    assert (nov["clean_rows"], nov["flagged_rows"]) == (11, 2)
    assert (nov["short_same_station"], nov["null_station"], nov["unknown_station"]) == (1, 1, 1)
    assert (nov["dst_ambiguous"], nov["unknown_station_share"]) == (2, 0.076923)
    assert nov["gbfs_matched_share"] == 1.0

    st = s["stations"]["2025-11"]
    assert st["is_baseline"] is False and st["station_count"] == 5
    assert st["match_status_counts"] == {"matched": 3, "none_in_range": 2}
    assert s["stations"]["2019-11"]["match_status_counts"] == {"is_baseline": 4}
    top = [(t["imbalance_rank"], t["station_id"]) for t in st["top"]]
    assert top == [(1, "6001.01"), (2, "6002.01"), (3, "6003.01"), (4, "6004.01"), (5, "6005.01")]
    first = st["top"][0]  # empties hardest at 8 h on weekdays, though its day nets 0
    assert (first["am_peak_net_per_weekday"], first["net_departures"]) == (0.15, 0)
    assert (first["baseline_station_id"], first["baseline_distance_m"]) == ("72", 11.1)
    assert first["am_peak_imbalance_ratio_change"] == 0.0
    assert {k: v["rows"] for k, v in s["checksums"].items()} == {
        "fct_trips": 17,
        "mart_station_hourly_flow": 24,
        "mart_station_imbalance_monthly": 9,
    }

    first_bytes = (tmp_path / "out/status.json").read_bytes()
    run1 = json.loads((tmp_path / "out/run.json").read_text())
    # A forced rebuild from scratch on the same inputs: byte-identical status.json; only
    # run.json (the invocation) differs (criterion 6).
    (tmp_path / "wh.duckdb").unlink()
    ok, _ = _build(project)
    assert ok
    rc, _ = _report(tmp_path, out="out2")
    assert rc == 0
    assert (tmp_path / "out2/status.json").read_bytes() == first_bytes
    run2 = json.loads((tmp_path / "out2/run.json").read_text())
    assert run1["dbt_invocation_id"] != run2["dbt_invocation_id"]
    assert run2["dbt_version"]


def test_reconciliation_break_is_written_and_named(
    project: Path, tmp_path: Path, bucket: Path
) -> None:
    _stage(tmp_path, bucket)

    def off_by_one(r: dict[str, Any]) -> None:  # stage and dbt disagree; file eq holds
        r["months"]["2025-11"]["staged_rows"] -= 1
        r["months"]["2025-11"]["exact_duplicates"] += 1

    _rewrite_report(tmp_path, off_by_one)
    ok, _ = _build(project)
    assert not ok
    rc, s = _report(tmp_path)
    assert rc == 1 and not s["ok"]
    nov = s["months"][1]
    assert nov["ok"] is False
    assert nov["checks"]["dbt_reads_stage"] is False
    assert nov["checks"]["rows_accounted"] is True
    assert s["months"][0]["ok"] is True
    failed = [f["unique_id"] for f in s["dbt"]["failures"]]
    assert failed == ["test.citibike_flow.assert_reconciliation"]
    assert s["dbt"]["failures"][0]["failures"] == 1
    assert "month 2025-11: dbt_reads_stage is false" in s["problems"]


def test_skipped_marts_never_report_stale_numbers(
    project: Path, tmp_path: Path, bucket: Path
) -> None:
    _stage(tmp_path, bucket)
    ok, _ = _build(project)
    assert ok
    assert _report(tmp_path)[0] == 0  # the warehouse now holds a good build's tables

    # Duplicate a ride: `unique` on stg_trips fails, dbt skips fct_trips and everything
    # after it, so the warehouse keeps the previous build's marts.
    part = tmp_path / "staged/month=2025-11/trips.parquet"
    con = duckdb.connect()
    con.read_parquet(str(part)).create_view("t")
    con.execute(
        f"COPY (SELECT * FROM t UNION ALL (SELECT * FROM t LIMIT 1)) TO '{part}.new' "
        "(FORMAT parquet)"
    )
    con.close()
    Path(f"{part}.new").replace(part)
    ok, _ = _build(project)
    assert not ok
    rc, s = _report(tmp_path)
    assert rc == 1 and not s["ok"]
    for key in ("months", "stations", "thresholds", "latest_gbfs_dt", "checksums"):
        assert s[key] == "unverified", key
    assert any(p.startswith("warehouse not verified") for p in s["problems"])
    assert any(
        f["unique_id"].startswith("test.citibike_flow.unique_stg_trips_")
        for f in s["dbt"]["failures"]
    )


def test_window_month_missing_on_both_sides_fails(
    project: Path, tmp_path: Path, bucket: Path
) -> None:
    _stage(tmp_path, bucket)
    ok, _ = _build(project)
    assert ok
    rc, s = _report(tmp_path, window="2019-11,2025-10,2025-11")
    assert rc == 1
    assert s["problems"] == ["month 2025-10 is in the window but was not built"]
    assert all(m["ok"] for m in s["months"])  # dbt alone would call this green
    rc, s = _report(tmp_path, window="2025-11")
    assert rc == 1
    assert s["problems"] == ["month 2019-11 was built but is not in the window"]


def test_run_files_must_come_from_a_full_build(project: Path, tmp_path: Path, bucket: Path) -> None:
    _stage(tmp_path, bucket)
    ok, _ = _build(project)
    assert ok
    target = Path(os.environ["DBT_TARGET_PATH"])
    saved = tmp_path / "build_target"
    shutil.copytree(target, saved)
    # `dbt docs generate` after the build overwrites run_results.json (P73).
    res = subprocess.run(  # noqa: S603
        [DBT, "docs", "generate", "--project-dir", str(project), "--profiles-dir", str(project)],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert res.returncode == 0, res.stdout[-2000:]
    rc, s = _report(tmp_path)
    assert rc == 1
    assert any("not `dbt build`" in p for p in s["problems"]), s["problems"]

    # The copy taken right after the build is still a valid verdict.
    rc = report.main(
        [
            "--warehouse", str(tmp_path / "wh.duckdb"), "--target-dir", str(saved),
            "--out-dir", str(tmp_path / "out3"), "--expected-months", WINDOW,
        ]
    )  # fmt: skip
    assert rc == 0

    # No run files at all: nothing to judge, nothing written.
    empty = tmp_path / "empty"
    empty.mkdir()
    rc = report.main(
        [
            "--warehouse", str(tmp_path / "wh.duckdb"), "--target-dir", str(empty),
            "--out-dir", str(tmp_path / "out4"), "--expected-months", WINDOW,
        ]
    )  # fmt: skip
    assert rc == 2
    assert not (tmp_path / "out4").exists()


def test_warehouse_from_another_build_is_not_reported(
    project: Path, tmp_path: Path, bucket: Path
) -> None:
    # Two green builds; the report gets the second build's run files but the first
    # build's warehouse (a reused or mixed-up file). Its numbers must not pass (P74).
    _stage(tmp_path, bucket)
    ok, _ = _build(project)
    assert ok
    shutil.copy(tmp_path / "wh.duckdb", tmp_path / "first.duckdb")
    ok, _ = _build(project)
    assert ok
    rc = report.main(
        [
            "--warehouse", str(tmp_path / "first.duckdb"),
            "--target-dir", os.environ["DBT_TARGET_PATH"],
            "--out-dir", str(tmp_path / "out"), "--expected-months", WINDOW,
        ]
    )  # fmt: skip
    s = json.loads((tmp_path / "out/status.json").read_text())
    assert rc == 1 and s["dbt"]["ok"] and not s["ok"]
    assert s["months"] == "unverified"
    assert s["problems"] == ["warehouse not verified: it was not written by this build"]
