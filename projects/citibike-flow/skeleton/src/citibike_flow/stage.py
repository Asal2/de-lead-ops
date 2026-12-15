"""M1b stage: plan.json → verified downloads → per-month staged Parquet + stage_report.json.

For each source key in `plan.downloads` (each fetched once, P41):
1. stream it into a scratch dir and check the byte count against the listing (P10);
2. `zipfile.testzip()` CRC check; skip `__MACOSX/`, `._*` and non-CSV members (P10);
3. pick the chunk CSVs for each month it serves: every CSV of a monthly zip, or the
   members whose file name carries `YYYYMM` in a yearly bundle. A nested zip or a month
   with no member is an error (the M0 probe settles the bundle layout);
4. delete the zip once its months are extracted.

Each month's chunks are read as VARCHAR (P15). The header must be one known era for every
chunk; only the current era (2021-02 on) is mapped here, and a legacy or unknown header
fails the run until the probe-backed legacy mapping lands (M1c). Typed columns come from
TRY_CAST, with failures counted per column; more than `MAX_CAST_FAIL_SHARE` of a
timestamp column failing is an error, so a format change can't stage a month of NULLs.

Dedupe on `ride_id` (P12): NULL ids are dropped and counted, exact copies collapse to one,
and conflicting copies (same id, different content) keep one deterministic row flagged
`dup_conflict`. Rows outside their file's month are kept and flagged `outside_month`
(P13). The report reconciles every month:

    file_rows = staged_rows + null_ride_id + exact_duplicates + conflict_duplicates

All months are staged into a temp dir next to `--out` and moved into place only when every
month succeeded, so a failed run (corrupt zip, short download, bad header) leaves no
staged output and never reaches publish.

`hold_decision` is the P16/P35 rule publish applies per month.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import duckdb

from citibike_flow import fingerprint, http, log, probe
from citibike_flow.checksum import content_checksum

_log = log.get(__name__)
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
MAX_CAST_FAIL_SHARE = 0.001
DUP_WARN_SHARE = 0.01
MEMORY_LIMIT = "4GB"
HOLD_DROP_SHARE = 0.05
# 2: per-month `era` (M2c, P6 gates current-era months only)
# 3: per-month `inputs` = the listing refs each month was built from (M3c-prep, P77)
REPORT_VERSION = 3

CURRENT_COLUMNS = (
    "ride_id", "rideable_type", "started_at", "ended_at", "start_station_name",
    "start_station_id", "end_station_name", "end_station_id", "start_lat", "start_lng",
    "end_lat", "end_lng", "member_casual",
)  # fmt: skip
_TIMESTAMPS = ("started_at", "ended_at")
_DOUBLES = ("start_lat", "start_lng", "end_lat", "end_lng")

Fetch = Callable[[str, Path], int]  # (key, dest) -> bytes written


class StageError(RuntimeError):
    pass


@dataclass(frozen=True)
class MonthStats:
    month: str
    sources: list[str]
    chunks: list[str]
    file_rows: int
    staged_rows: int
    null_ride_id: int
    exact_duplicates: int
    conflict_duplicates: int
    outside_month: int
    cast_failures: dict[str, int]
    checksum: str
    era: str  # schema era of the month's headers (P15); P6 is gated on 'current'

    @property
    def reconciles(self) -> bool:
        removed = self.null_ride_id + self.exact_duplicates + self.conflict_duplicates
        return self.file_rows == self.staged_rows + removed


def fetch_from_bucket(key: str, dest: Path) -> int:
    return http.get_to_file(probe.BUCKET_URL + quote(key), dest)


def verify_zip(path: Path, expected_size: int) -> None:
    """Byte count vs listing, then the CRC of every member (P10)."""
    size = path.stat().st_size
    if size != expected_size:
        raise StageError(f"{path.name}: {size} bytes, listing says {expected_size}")
    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
    except zipfile.BadZipFile as e:
        raise StageError(f"{path.name}: not a readable zip ({e})") from e
    if bad is not None:
        raise StageError(f"{path.name}: CRC check failed on {bad}")


def month_members(zf: zipfile.ZipFile, month: str, yearly: bool) -> list[zipfile.ZipInfo]:
    """Chunk CSVs for `month`. A yearly bundle is matched on `YYYYMM` in the file name."""
    nested = [i.filename for i in zf.infolist() if i.filename.lower().endswith(".zip")]
    if nested:
        raise StageError(f"{zf.filename}: nested zips are not supported yet: {nested[:3]}")
    members = probe.csv_members(zf)
    if yearly:
        tag = re.compile(rf"(?<!\d){month.replace('-', '')}(?!\d)")
        members = [i for i in members if tag.search(Path(i.filename).name)]
    if not members:
        raise StageError(f"{zf.filename}: no CSV member for {month}")
    return sorted(members, key=lambda i: i.filename)


def _header(con: duckdb.DuckDBPyConnection, path: Path) -> list[str]:
    return list(con.read_csv(str(path), header=True, all_varchar=True).columns)


def _settings(con: duckdb.DuckDBPyConnection, spill: Path) -> None:
    """P14: bounded memory, spill to the scratch disk, no ordering guarantee needed."""
    spill.mkdir(parents=True, exist_ok=True)
    con.execute("SET threads = 2")
    con.execute(f"SET memory_limit = '{MEMORY_LIMIT}'")
    con.execute("SET preserve_insertion_order = false")
    quoted = str(spill).replace("'", "''")  # SET takes no parameters; the path is ours
    con.execute(f"SET temp_directory = '{quoted}'")


def stage_month(
    month: str, chunks: list[Path], out_dir: Path, sources: list[str], spill: Path
) -> MonthStats:
    """Map, cast, dedupe and write `out_dir/month=YYYY-MM/trips.parquet`.

    SQL is built from the fixed column names above plus `month`, which is checked here,
    so no plan or file content reaches the SQL text; paths go in as parameters or via
    `read_csv`/`to_parquet`."""
    if not _MONTH.match(month):
        raise StageError(f"bad month {month!r}")
    con = duckdb.connect()
    try:
        _settings(con, spill)
        for p in chunks:
            header = _header(con, p)
            era = probe.schema_era(header)
            if era != "current":
                raise StageError(f"{month}/{p.name}: {era} header {header[:6]}… not mapped yet")
            missing = sorted(set(CURRENT_COLUMNS) - set(header))
            if missing:
                raise StageError(f"{month}/{p.name}: missing columns {missing}")
        # union_by_name: chunks are bound by column name, never by position, so a chunk
        # with reordered columns can't shift values into the wrong column.
        raw = con.read_csv(
            [str(p) for p in chunks], header=True, all_varchar=True, union_by_name=True
        )
        raw.create_view("raw")
        casts = {c: f"TRY_CAST(nullif(trim({c}), '') AS TIMESTAMP)" for c in _TIMESTAMPS}
        casts |= {c: f"TRY_CAST(nullif(trim({c}), '') AS DOUBLE)" for c in _DOUBLES}
        # One scan for the row count, cast failures (a value that didn't cast) and NULL
        # timestamps (blank or failed), instead of one scan per number.
        fail_sql = [
            f"count_if(nullif(trim({c}), '') IS NOT NULL AND {e} IS NULL)" for c, e in casts.items()
        ]
        null_sql = [f"count_if({casts[c]} IS NULL)" for c in _TIMESTAMPS]
        row = con.execute(f"SELECT count(*), {', '.join(fail_sql + null_sql)} FROM raw").fetchall()[
            0
        ]
        file_rows = int(row[0])
        failures = {c: int(v) for c, v in zip(casts, row[1 : 1 + len(casts)], strict=True)}
        unusable = dict(zip(_TIMESTAMPS, map(int, row[1 + len(casts) :]), strict=True))
        for c in _TIMESTAMPS:
            if file_rows and unusable[c] / file_rows > MAX_CAST_FAIL_SHARE:
                raise StageError(
                    f"{month}: {unusable[c]} of {file_rows} {c} values are blank or not "
                    f"timestamps ({failures[c]} failed to parse)"
                )
        text = [c for c in CURRENT_COLUMNS if c not in casts]
        select = ", ".join(
            [f"nullif(trim({c}), '') AS {c}" for c in text]
            + [f"{expr} AS {c}" for c, expr in casts.items()]
        )
        con.execute(f"CREATE TABLE typed AS SELECT {select} FROM raw")
        null_ids = _scalar(con, "SELECT count(*) FROM typed WHERE ride_id IS NULL")
        con.execute("CREATE TABLE uniq AS SELECT DISTINCT * FROM typed WHERE ride_id IS NOT NULL")
        con.execute("DROP TABLE typed")
        distinct_rows = _scalar(con, "SELECT count(*) FROM uniq")
        exact = file_rows - null_ids - distinct_rows
        # Conflicting copies (same ride_id, different content): the first row in a full
        # column order wins, so reruns pick the same one; distinct rows can't tie.
        y, m = map(int, month.split("-"))
        nxt = f"{y + (m == 12):04d}-{m % 12 + 1:02d}-01"
        order = ", ".join(CURRENT_COLUMNS)
        con.execute(
            f"""
            CREATE TABLE staged AS
            SELECT * EXCLUDE (rn, n), n > 1 AS dup_conflict,
                   coalesce(started_at < DATE '{month}-01'
                            OR started_at >= DATE '{nxt}', false) AS outside_month
            FROM (
                SELECT *, row_number() OVER (PARTITION BY ride_id ORDER BY {order}) AS rn,
                       count(*) OVER (PARTITION BY ride_id) AS n
                FROM uniq
            ) WHERE rn = 1
            """
        )
        con.execute("DROP TABLE uniq")
        staged = _scalar(con, "SELECT count(*) FROM staged")
        conflict = distinct_rows - staged
        outside = _scalar(con, "SELECT count(*) FROM staged WHERE outside_month")
        _, checksum = content_checksum(con, "staged")
        dest = out_dir / f"month={month}"
        dest.mkdir(parents=True)
        con.sql("SELECT * FROM staged ORDER BY ride_id").to_parquet(
            str(dest / "trips.parquet"), compression="zstd"
        )
    finally:
        con.close()
    stats = MonthStats(
        month, sources, [p.name for p in chunks], file_rows, staged, null_ids, exact,
        conflict, outside, failures, checksum, "current",  # only era mapped until M1c
    )  # fmt: skip
    if not stats.reconciles:  # pragma: no cover - guards the SQL above
        raise StageError(f"{month}: rows do not reconcile: {asdict(stats)}")
    if file_rows and exact / file_rows > DUP_WARN_SHARE:
        # e.g. a bundle holding both a combined CSV and its chunks: rows reconcile, but
        # someone should look (review M1b #12).
        print(f"::warning::{month}: {exact} of {file_rows} rows are exact duplicates")
    return stats


HoldAction = Literal["publish", "unchanged", "hold"]


def hold_decision(
    previous: tuple[int, str] | None, current: tuple[int, str], released: bool = False
) -> HoldAction:
    """P16/P35 for one rebuilt month, given (staged_rows, checksum) before and now.

    No previous rows → publish. Same checksum → unchanged (nothing to upload, but publish
    still commits the manifest, P36). Rows down by more than 5 % → hold, unless this run
    released the hold (P43). Otherwise publish."""
    if previous is None:
        return "publish"
    prev_rows, prev_sum = previous
    rows, checksum = current
    if checksum == prev_sum and rows == prev_rows:
        return "unchanged"
    if not released and prev_rows and (prev_rows - rows) / prev_rows > HOLD_DROP_SHARE:
        return "hold"
    return "publish"


def _check_plan(plan: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    """Validate plan.json before anything is fetched or written; return (source by key,
    keys by month). Months are checked here because they become paths and SQL."""
    if not plan.get("rebuild"):
        raise StageError("plan.json does not ask for a rebuild; nothing to stage")
    if plan.get("errors") or plan.get("blocked"):
        raise StageError(f"plan has errors/blocked months: {plan.get('errors')}")
    refs: dict[str, dict[str, Any]] = {}
    keys: dict[str, list[str]] = {}
    for m in plan["months"]:
        if not _MONTH.match(str(m["month"])):
            raise StageError(f"plan.json: bad month {m['month']!r}")
        for raw in m["sources"]:
            try:  # typed + normalized here, so `"yearly": "false"` never reads as true
                s = fingerprint.ref(raw)
            except ValueError as e:
                raise StageError(f"plan.json: {e}") from e
            if Path(s["key"]).name != s["key"] or not s["key"].endswith(".zip"):
                raise StageError(f"plan.json: unexpected key {s['key']!r}")
            if refs.setdefault(s["key"], s) != s:
                raise StageError(f"plan.json: {s['key']!r} listed with different refs")
            keys.setdefault(m["month"], []).append(s["key"])
    served: dict[str, list[str]] = {}
    for key, months in plan["downloads"].items():
        for month in months:
            served.setdefault(month, []).append(key)
    if {m: sorted(k) for m, k in served.items()} != {m: sorted(k) for m, k in keys.items()}:
        raise StageError("plan.json: downloads don't match the months' sources")
    return refs, {m: sorted(k) for m, k in keys.items()}


def stage_plan(plan: dict[str, Any], scratch: Path, out: Path, fetch: Fetch) -> dict[str, Any]:
    """Stage every month that has sources in a rebuild plan; return the report document.

    Disk stays near one month (P14): months go one at a time; a zip is fetched when the
    first month needing it starts, kept while later months still need it (a yearly
    bundle), and deleted after its last month; each month's CSVs go once it is staged."""
    refs, keys = _check_plan(plan)
    last_use = {k: max(m for m, ks in keys.items() if k in ks) for k in refs}
    zips: dict[str, Path] = {}
    tmp = Path(tempfile.mkdtemp(prefix=".stage-", dir=out.parent))
    try:
        stats = []
        for month in sorted(keys):
            csv_dir = scratch / "csv" / month
            chunks: list[Path] = []
            for key in keys[month]:
                if key not in zips:
                    zpath = scratch / key
                    n = fetch(key, zpath)
                    log.event(_log, "downloaded", key=key, bytes=n)
                    verify_zip(zpath, int(refs[key]["size"]))
                    zips[key] = zpath
                chunks += _extract(zips[key], month, bool(refs[key]["yearly"]), csv_dir / key)
            names = [p.name for p in chunks]
            if len(set(names)) != len(names):
                raise StageError(f"{month}: two chunk CSVs share a file name: {sorted(names)}")
            s = stage_month(month, sorted(chunks), tmp, keys[month], scratch / "duck")
            log.event(_log, "month_staged", **asdict(s))
            stats.append(s)
            shutil.rmtree(csv_dir)
            for key in keys[month]:
                if last_use[key] == month:
                    zips.pop(key).unlink()
        old = out.with_name(out.name + ".old")
        if old.exists():
            shutil.rmtree(old)
        if out.exists():
            out.rename(old)
        tmp.rename(out)  # a crash between the two renames leaves `.old` intact
        shutil.rmtree(old, ignore_errors=True)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return {
        "schema_version": REPORT_VERSION,
        "months": {
            s.month: {k: v for k, v in asdict(s).items() if k != "month"}
            | {"inputs": [refs[k] for k in keys[s.month]]}  # keys are sorted
            for s in stats
        },
    }


def _extract(zpath: Path, month: str, yearly: bool, dest: Path) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    out = []
    with zipfile.ZipFile(zpath) as zf:
        for info in month_members(zf, month, yearly):
            target = dest / Path(info.filename).name
            if target.exists():
                raise StageError(f"{zpath.name}: two members named {target.name}")
            with zf.open(info) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1 << 20)
            out.append(target)
    return out


def main(argv: list[str] | None = None, fetch: Fetch = fetch_from_bucket) -> int:
    ap = argparse.ArgumentParser(prog="citibike-flow-stage")
    ap.add_argument("--plan", type=Path, required=True, help="plan.json from discover")
    ap.add_argument("--out", type=Path, required=True, help="staged/ dir (replaced on success)")
    ap.add_argument("--report", type=Path, required=True, help="where to write the report")
    ap.add_argument("--scratch", type=Path, help="download dir (default: a temp dir)")
    args = ap.parse_args(argv)
    log.configure()
    log.bind(step="stage", run_id=os.environ.get("GITHUB_RUN_ID", "local"))
    # A report left by an earlier run must never sit next to a failed one: publish reads
    # the report, so it is removed first and written only after every month staged.
    args.report.unlink(missing_ok=True)
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.scratch) as scratch:
        try:
            report = stage_plan(plan, Path(scratch), args.out, fetch)
        except (StageError, http.FetchError, duckdb.Error, zipfile.BadZipFile) as e:
            print(f"::error::{e}")
            log.event(_log, "stage_failed", error=str(e))
            return 1
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    log.event(_log, "stage_done", months=sorted(report["months"]))
    return 0


def _scalar(con: duckdb.DuckDBPyConnection, sql: str) -> int:
    rows = con.execute(sql).fetchall()
    row = rows[0] if rows else None
    return int(row[0]) if row and row[0] is not None else 0


if __name__ == "__main__":
    sys.exit(main())
