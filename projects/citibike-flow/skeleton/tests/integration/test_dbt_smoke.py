"""dbt-core + dbt-duckdb on Python 3.13: stage a fixture month, build, rebuild, compare.

Exercises the real flow M1/M2a will extend: CSV (all VARCHAR) -> staged Parquet ->
`dbt build` (models + tests) -> content checksum. A rebuild must give identical content
(P11), and a duplicate ride_id must fail the `unique` test.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from citibike_flow.checksum import content_checksum
from tests.conftest import CURRENT_HEADER, current_rows, write_csv

DBT_SRC = Path(__file__).resolve().parents[2] / "dbt"


def _stage(csv_path: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT * FROM read_csv('{csv_path}', all_varchar=true, header=true)) "
        f"TO '{out}' (FORMAT parquet)"
    )
    con.close()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    proj = tmp_path / "dbt"
    shutil.copytree(DBT_SRC, proj, ignore=shutil.ignore_patterns("target", "logs"))
    monkeypatch.setenv("CBF_DUCKDB_PATH", str(tmp_path / "wh.duckdb"))
    monkeypatch.setenv("CBF_STAGED_TRIPS", str(tmp_path / "staged/month=*/*.parquet"))
    monkeypatch.setenv("CBF_DBT_TARGET", str(tmp_path / "target"))
    monkeypatch.setenv("CBF_DBT_LOGS", str(tmp_path / "logs"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    return proj


DBT = str(Path(sys.executable).parent / "dbt")


def _build(proj: Path) -> bool:
    # A subprocess, like the pipeline: dbt-duckdb keeps its DuckDB handle open in-process.
    res = subprocess.run(  # noqa: S603
        [DBT, "build", "--project-dir", str(proj), "--profiles-dir", str(proj)],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    print(res.stdout[-3000:], res.stderr[-2000:])
    return res.returncode == 0


def _snapshot(tmp_path: Path) -> tuple[int, str]:
    con = duckdb.connect(str(tmp_path / "wh.duckdb"), read_only=True)
    try:
        return content_checksum(con, "stg_trips")
    finally:
        con.close()


def test_build_rebuild_identical_and_exact_values(project: Path, tmp_path: Path) -> None:
    src = write_csv(tmp_path / "m.csv", CURRENT_HEADER, current_rows(300))
    _stage(src, tmp_path / "staged/month=2025-09/part.parquet")
    assert _build(project)
    first = _snapshot(tmp_path)
    assert first[0] == 300

    con = duckdb.connect(str(tmp_path / "wh.duckdb"), read_only=True)
    row = con.execute(
        "SELECT started_at, start_station_id, member_casual FROM stg_trips "
        "WHERE ride_id = 'R000001'"
    ).fetchone()
    con.close()
    assert row is not None
    assert str(row[0]) == "2025-09-02 08:01:00"
    assert row[1:] == ("5001.01", "member")  # VARCHAR key keeps the trailing zero (P6)

    assert _build(project), "rebuild on unchanged input"
    assert _snapshot(tmp_path) == first


def test_duplicate_ride_id_fails_the_build(project: Path, tmp_path: Path) -> None:
    rows = current_rows(50)
    src = write_csv(tmp_path / "m.csv", CURRENT_HEADER, rows + [rows[0]])
    _stage(src, tmp_path / "staged/month=2025-09/part.parquet")
    assert _build(project) is False
