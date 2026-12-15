"""stage CLI end to end on real zip bytes: a multi-chunk month and a yearly bundle are
downloaded once each, verified, mapped, deduped and written as Parquet; a rerun gives the
same checksum; a revision with lost rows is held; corrupt, short or unmapped input fails
with no staged output left behind."""

import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

import duckdb
import pytest

from citibike_flow import stage
from tests.conftest import CURRENT_HEADER, current_rows, write_trip_zip


def _csv(rows: list[list[str]]) -> str:
    return ",".join(CURRENT_HEADER) + "\n" + "\n".join(",".join(r) for r in rows) + "\n"


def _in_month(rows: list[list[str]], ym: str) -> list[list[str]]:
    return [[r[0], r[1], ym + r[2][7:], ym + r[3][7:], *r[4:]] for r in rows]


def _month_zip(path: Path, rows: list[list[str]]) -> Path:
    half = len(rows) // 2
    return write_trip_zip(
        path,
        {
            "202509-citibike-tripdata_1.csv": _csv(rows[:half]),
            "202509-citibike-tripdata_2.csv": _csv(rows[half:]),
        },
        extra={"__MACOSX/._202509-citibike-tripdata_1.csv": b"\x00junk"},
    )


def _sep_rows() -> list[list[str]]:
    rows = current_rows(1200)
    exact = list(rows[10])  # same ride twice, once per chunk
    conflict = list(rows[20])
    conflict[1] = "electric_bike" if conflict[1] == "classic_bike" else "classic_bike"
    null_id = ["", *rows[30][1:]]
    late = [*rows[40][:2], "2025-10-01 00:05:00.000", "2025-10-01 00:20:00.000", *rows[40][4:]]
    late[0] = "RLATE"
    blank_lat = [*rows[50][:8], "", *rows[50][9:]]
    blank_lat[0] = "RBLANK"
    return [*rows[:600], exact, null_id, late, *rows[600:], conflict, blank_lat]


def _yearly_zip(path: Path) -> Path:
    rows = _in_month(current_rows(300, start=5000), "2019-10")
    other = _in_month(current_rows(50, start=9000), "2019-01")
    d = "2019-citibike-tripdata/"
    return write_trip_zip(
        path,
        {
            d + "10_October/201910-citibike-tripdata_1.csv": _csv(rows[:150]),
            d + "10_October/201910-citibike-tripdata_2.csv": _csv(rows[150:]),
            d + "1_January/201901-citibike-tripdata_1.csv": _csv(other),
        },
    )


class Bucket:
    """Serves fixture zips by key, counting fetches (P41: each key once)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[str] = []

    def __call__(self, key: str, dest: Path) -> int:
        self.calls.append(key)
        shutil.copyfile(self.root / key, dest)
        return dest.stat().st_size


def _plan(bucket: Path, months: dict[str, str], yearly: set[str]) -> dict[str, Any]:
    entries, downloads = [], {}  # type: ignore[var-annotated]
    for month, key in sorted(months.items()):
        src = {
            "key": key,
            "size": (bucket / key).stat().st_size,
            "last_modified": "2025-10-02T10:00:00.000Z",
            "yearly": key in yearly,
        }
        entries.append({"month": month, "status": "new", "sources": [src], "previous": []})
        downloads.setdefault(key, []).append(month)
    return {"rebuild": True, "errors": [], "blocked": [], "downloads": downloads,
            "months": entries}  # fmt: skip


def _run(tmp: Path, plan: dict[str, Any], bucket: Bucket) -> tuple[int, Path, Path]:
    (tmp / "plan.json").write_text(json.dumps(plan))
    out, report = tmp / "staged", tmp / "stage_report.json"
    scratch = tmp / "scratch"
    scratch.mkdir(exist_ok=True)
    rc = stage.main(
        ["--plan", str(tmp / "plan.json"), "--out", str(out), "--report", str(report),
         "--scratch", str(scratch)],
        fetch=bucket,
    )  # fmt: skip
    return rc, out, report


@pytest.fixture
def bucket(tmp_path: Path) -> Path:
    b = tmp_path / "bucket"
    b.mkdir()
    _month_zip(b / "202509-citibike-tripdata.zip", _sep_rows())
    _yearly_zip(b / "2019-citibike-tripdata.zip")
    return b


MONTHS = {"2025-09": "202509-citibike-tripdata.zip", "2019-10": "2019-citibike-tripdata.zip"}
YEARLY = {"2019-citibike-tripdata.zip"}


def test_stage_reconciles_and_is_repeatable(tmp_path: Path, bucket: Path) -> None:
    fetch = Bucket(bucket)
    rc, out, report_path = _run(tmp_path, _plan(bucket, MONTHS, YEARLY), fetch)
    assert rc == 0
    assert sorted(fetch.calls) == sorted(MONTHS.values())
    report = json.loads(report_path.read_text())["months"]
    sep = report["2025-09"]
    # 1200 + exact + null id + late + conflict + blank lat = 1205 file rows.
    assert sep["file_rows"] == 1205
    assert (sep["null_ride_id"], sep["exact_duplicates"], sep["conflict_duplicates"]) == (1, 1, 1)
    assert sep["staged_rows"] == 1202  # 1200 + RLATE + RBLANK
    assert sep["outside_month"] == 1
    assert sep["cast_failures"] == {c: 0 for c in sep["cast_failures"]}  # blank ≠ failure
    assert sep["chunks"] == ["202509-citibike-tripdata_1.csv", "202509-citibike-tripdata_2.csv"]
    # P77: each month records the listing refs it was staged from (a yearly bundle too).
    plan = _plan(bucket, MONTHS, YEARLY)
    for entry in plan["months"]:
        assert report[entry["month"]]["inputs"] == entry["sources"]
    assert json.loads(report_path.read_text())["schema_version"] == 3
    oct19 = report["2019-10"]
    assert (oct19["file_rows"], oct19["staged_rows"], oct19["outside_month"]) == (300, 300, 0)

    con = duckdb.connect()
    con.read_parquet(str(out / "month=2025-09" / "trips.parquet")).create_view("t")
    assert con.execute("SELECT count(*) FROM t").fetchone() == (1202,)
    assert con.execute("SELECT count(*) - count(DISTINCT ride_id) FROM t").fetchone() == (0,)
    assert con.execute("SELECT count(*) FROM t WHERE dup_conflict").fetchone() == (1,)
    types = "SELECT typeof(started_at), typeof(start_lat) FROM t LIMIT 1"
    assert con.execute(types).fetchone() == (
        "TIMESTAMP", "DOUBLE",
    )  # fmt: skip
    assert con.execute(
        "SELECT outside_month, start_lat IS NULL FROM t WHERE ride_id = 'RLATE'"
    ).fetchone() == (True, False)
    assert sorted(p.name for p in out.iterdir()) == ["month=2019-10", "month=2025-09"]

    first = {m: v["checksum"] for m, v in report.items()}
    rc, _, report_path = _run(tmp_path, _plan(bucket, MONTHS, YEARLY), Bucket(bucket))
    assert rc == 0
    again = json.loads(report_path.read_text())["months"]
    assert {m: v["checksum"] for m, v in again.items()} == first
    assert not list((tmp_path / "scratch").iterdir())  # zips and CSVs cleaned up


def test_revision_with_lost_rows_is_held(tmp_path: Path, bucket: Path) -> None:
    rc, _, report_path = _run(tmp_path, _plan(bucket, MONTHS, YEARLY), Bucket(bucket))
    assert rc == 0
    before = json.loads(report_path.read_text())["months"]["2025-09"]
    _month_zip(bucket / "202509-citibike-tripdata.zip", current_rows(1000))  # 17 % fewer
    rc, _, report_path = _run(tmp_path, _plan(bucket, MONTHS, YEARLY), Bucket(bucket))
    assert rc == 0
    after = json.loads(report_path.read_text())["months"]["2025-09"]
    prev = (before["staged_rows"], before["checksum"])
    cur = (after["staged_rows"], after["checksum"])
    assert stage.hold_decision(prev, cur) == "hold"
    assert stage.hold_decision(prev, cur, released=True) == "publish"


def _assert_failed_clean(tmp_path: Path, plan: dict[str, Any], bucket: Path, good: bool) -> None:
    out = tmp_path / "staged"
    rc, out, report = _run(tmp_path, plan, Bucket(bucket))
    assert rc == 1
    assert not report.exists()
    assert not list(tmp_path.glob(".stage-*"))
    if good:  # a previous good stage is left exactly as it was
        assert sorted(p.name for p in out.iterdir()) == ["month=2019-10", "month=2025-09"]
    else:
        assert not out.exists()


def test_corrupt_zip_fails_before_any_output(tmp_path: Path, bucket: Path) -> None:
    z = bucket / "202509-citibike-tripdata.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("202509-citibike-tripdata_1.csv", _csv(current_rows(200)))
    data = bytearray(z.read_bytes())
    i = data.index(b"R000100")
    data[i] = ord("Q")
    z.write_bytes(bytes(data))
    _assert_failed_clean(tmp_path, _plan(bucket, MONTHS, YEARLY), bucket, good=False)


def test_short_download_fails_and_keeps_previous_stage(tmp_path: Path, bucket: Path) -> None:
    assert _run(tmp_path, _plan(bucket, MONTHS, YEARLY), Bucket(bucket))[0] == 0
    plan = _plan(bucket, MONTHS, YEARLY)
    plan["months"][1]["sources"][0]["size"] += 10  # the listing says more than arrived
    _assert_failed_clean(tmp_path, plan, bucket, good=True)


def test_unmapped_header_and_bad_timestamps_fail(tmp_path: Path, bucket: Path) -> None:
    legacy = "tripduration,starttime,stoptime,start station id,bikeid,usertype\n1,a,b,c,d,e\n"
    write_trip_zip(bucket / "202509-citibike-tripdata.zip", {"202509-x_1.csv": legacy})
    _assert_failed_clean(tmp_path, _plan(bucket, MONTHS, YEARLY), bucket, good=False)

    rows = current_rows(100)
    rows[5][2] = "09/01/2025 08:00"  # one bad value in 100 = 1 % > 0.1 %
    _month_zip(bucket / "202509-citibike-tripdata.zip", rows)
    _assert_failed_clean(tmp_path, _plan(bucket, MONTHS, YEARLY), bucket, good=False)


def test_plan_without_rebuild_is_refused(tmp_path: Path, bucket: Path) -> None:
    plan = _plan(bucket, MONTHS, YEARLY)
    plan["rebuild"] = False
    with pytest.raises(stage.StageError, match="does not ask for a rebuild"):
        stage.stage_plan(plan, tmp_path, tmp_path / "staged", Bucket(bucket))


def test_reordered_chunk_columns_bind_by_name(tmp_path: Path, bucket: Path) -> None:
    rows = current_rows(40)
    order = list(reversed(CURRENT_HEADER))
    flipped = ",".join(order) + "\n" + "\n".join(",".join(reversed(r)) for r in rows[20:]) + "\n"
    write_trip_zip(
        bucket / "202509-citibike-tripdata.zip",
        {"202509-citibike-tripdata_1.csv": _csv(rows[:20]),
         "202509-citibike-tripdata_2.csv": flipped},
    )  # fmt: skip
    rc, out, _ = _run(tmp_path, _plan(bucket, MONTHS, YEARLY), Bucket(bucket))
    assert rc == 0
    con = duckdb.connect()
    con.read_parquet(str(out / "month=2025-09" / "trips.parquet")).create_view("t")
    got = con.execute("SELECT ride_id, member_casual FROM t ORDER BY ride_id").fetchall()
    assert got == [(r[0], r[-1]) for r in rows]


def test_yearly_bundle_serving_two_months_is_fetched_once(tmp_path: Path, bucket: Path) -> None:
    rows = _in_month(current_rows(30, start=7000), "2019-11")
    d = "2019-citibike-tripdata/"
    write_trip_zip(
        bucket / "2019-citibike-tripdata.zip",
        {d + "10/201910-citibike-tripdata_1.csv": _csv(_in_month(current_rows(20), "2019-10")),
         d + "11/201911-citibike-tripdata_1.csv": _csv(rows)},
    )  # fmt: skip
    months = {"2019-10": "2019-citibike-tripdata.zip", "2019-11": "2019-citibike-tripdata.zip"}
    fetch = Bucket(bucket)
    rc, _, report = _run(tmp_path, _plan(bucket, months, YEARLY), fetch)
    assert rc == 0
    assert fetch.calls == ["2019-citibike-tripdata.zip"]
    got = json.loads(report.read_text())["months"]
    assert {m: v["staged_rows"] for m, v in got.items()} == {"2019-10": 20, "2019-11": 30}


def test_duplicate_member_names_fail(tmp_path: Path, bucket: Path) -> None:
    d = "2019-citibike-tripdata/"
    body = _csv(_in_month(current_rows(10), "2019-10"))
    write_trip_zip(
        bucket / "2019-citibike-tripdata.zip",
        {d + "a/201910-citibike-tripdata_1.csv": body,
         d + "b/201910-citibike-tripdata_1.csv": body},
    )  # fmt: skip
    _assert_failed_clean(tmp_path, _plan(bucket, MONTHS, YEARLY), bucket, good=False)


def test_blank_timestamps_fail(tmp_path: Path, bucket: Path) -> None:
    rows = current_rows(100)
    for r in rows:
        r[2] = ""  # a source that blanks the column must not stage a month of NULLs
    _month_zip(bucket / "202509-citibike-tripdata.zip", rows)
    _assert_failed_clean(tmp_path, _plan(bucket, MONTHS, YEARLY), bucket, good=False)


@pytest.mark.parametrize("defect", ["month", "key", "downloads", "yearly", "last_modified"])
def test_bad_plan_fails_before_any_fetch(tmp_path: Path, bucket: Path, defect: str) -> None:
    plan = _plan(bucket, MONTHS, YEARLY)
    if defect == "month":
        plan["months"][0]["month"] = "../../x"
    elif defect == "key":
        plan["months"][0]["sources"][0]["key"] = "../2019-citibike-tripdata.zip"
    elif defect == "yearly":  # bool("false") is True: must be rejected, not read (P77)
        plan["months"][0]["sources"][0]["yearly"] = "false"
    elif defect == "last_modified":
        plan["months"][0]["sources"][0]["last_modified"] = "2025-10-02T10:00:00"
    else:
        plan["downloads"].pop("2019-citibike-tripdata.zip")
    fetch = Bucket(bucket)
    rc, out, _ = _run(tmp_path, plan, fetch)
    assert rc == 1
    assert fetch.calls == []
    assert not out.exists()
