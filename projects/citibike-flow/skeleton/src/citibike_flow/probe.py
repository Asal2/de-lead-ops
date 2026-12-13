"""M0 source probe (DESIGN §2). Runs in GitHub Actions (`probe.yml`); prints findings.

It answers, before any pipeline code depends on them: which keys the listing holds for
the window, what one month's zip contains (chunk CSVs, headers, row counts, timestamp
format, duplicate ride_ids across all chunks), and what share of trips have start/end
station ids that match GBFS `short_name` (the P6 threshold), with the top unmatched ids.
Read-only: nothing is written outside a scratch dir. Exits 1 when the evidence is bad
(size mismatch, CRC failure, unknown header, no current-era chunk), so a green run can be
trusted as findings.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import duckdb

from citibike_flow import http, log, s3list

BUCKET_URL = "https://s3.amazonaws.com/tripdata/"
GBFS_STATION_INFO = "https://gbfs.citibikenyc.com/gbfs/en/station_information.json"
_log = log.get(__name__)
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

CURRENT_MARKERS = {"ride_id", "started_at", "member_casual"}
LEGACY_MARKERS = {"tripduration", "starttime", "usertype"}


def schema_era(header: list[str]) -> str:
    cols = {h.strip().strip('"').lower() for h in header}
    if cols >= CURRENT_MARKERS:
        return "current"
    if {c.replace(" ", "") for c in cols} >= LEGACY_MARKERS:
        return "legacy"
    return "unknown"


def csv_members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """Chunk CSVs in a trip zip, skipping macOS metadata (P10)."""
    return [
        i
        for i in zf.infolist()
        if not i.is_dir()
        and not i.filename.startswith("__MACOSX/")
        and not Path(i.filename).name.startswith("._")
        and i.filename.lower().endswith(".csv")
    ]


def inspect_zip(path: Path, scratch: Path, short_names: set[str] | None = None) -> dict[str, Any]:
    """Describe a trip zip: per-chunk header/era/rows, then month-level numbers over all
    current-era chunks (duplicates across chunks, NULL ids, station match shares)."""
    out: dict[str, Any] = {"zip": path.name, "bytes": path.stat().st_size, "chunks": []}
    current: list[Path] = []
    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            out["crc_ok"] = bad is None
            if bad is not None:
                out["crc_bad_member"] = bad
                return out
            members = csv_members(zf)
            out["skipped_members"] = sorted(set(zf.namelist()) - {i.filename for i in members})
            for info in members:
                p = Path(zf.extract(info, scratch))
                chunk = _inspect_chunk(p, info.filename)
                out["chunks"].append(chunk)
                if chunk["era"] == "current":
                    current.append(p)
                else:
                    p.unlink()
        if current:
            out["month"] = _month_numbers(current, short_names)
    finally:
        for p in current:
            p.unlink(missing_ok=True)
    return out


def _inspect_chunk(path: Path, name: str) -> dict[str, Any]:
    con = duckdb.connect()
    try:
        con.read_csv(str(path), header=True, all_varchar=True).create_view("c")
        header = [r[0] for r in con.execute("DESCRIBE c").fetchall()]
        rows = _scalar(con, "SELECT count(*) FROM c")
        return {"name": name, "header": header, "era": schema_era(header), "rows": rows}
    finally:
        con.close()


def _month_numbers(paths: list[Path], short_names: set[str] | None) -> dict[str, Any]:
    con = duckdb.connect()
    try:
        con.read_csv([str(p) for p in paths], header=True, all_varchar=True).create_view("t")
        n = _scalar(con, "SELECT count(*) FROM t")
        out: dict[str, Any] = {
            "rows": n,
            "ride_id_null": _scalar(con, "SELECT count(*) FROM t WHERE ride_id IS NULL"),
            # Non-NULL rows minus distinct ids = extra copies, across chunk boundaries too.
            "ride_id_duplicates": _scalar(
                con, "SELECT count(ride_id) - count(DISTINCT ride_id) FROM t"
            ),
            "started_at_samples": [
                r[0] for r in con.execute("SELECT started_at FROM t LIMIT 3").fetchall()
            ],
        }
        if short_names is not None:
            con.execute("CREATE TABLE gbfs (short_name VARCHAR)")
            if short_names:
                con.executemany("INSERT INTO gbfs VALUES (?)", [(s,) for s in short_names])
            for side in ("start", "end"):
                out[f"{side}_station"] = _match(con, f"{side}_station_id", n)
        return out
    finally:
        con.close()


def _match(con: duckdb.DuckDBPyConnection, col: str, n: int) -> dict[str, Any]:
    """Share of all trips whose `col` matches a GBFS short_name; NULL ids are their own
    share; the top 20 unmatched ids show whether a format difference is to blame."""
    ids = f"nullif(trim({col}), '')"  # col is one of two fixed names, never input
    nulls = _scalar(con, f"SELECT count(*) FROM t WHERE {ids} IS NULL")
    matched = _scalar(con, f"SELECT count(*) FROM t JOIN gbfs ON {ids} = gbfs.short_name")
    top = con.execute(
        f"""
        SELECT {ids} AS id, count(*) AS trips FROM t
        WHERE {ids} IS NOT NULL AND {ids} NOT IN (SELECT short_name FROM gbfs)
        GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 20
        """
    ).fetchall()
    return {
        "matched_share": round(matched / n, 4) if n else 0.0,
        "null_share": round(nulls / n, 4) if n else 0.0,
        "top_unmatched": [[r[0], int(r[1])] for r in top],
    }


def _scalar(con: duckdb.DuckDBPyConnection, sql: str) -> int:
    rows = con.execute(sql).fetchall()
    row = rows[0] if rows else None
    return int(row[0]) if row else 0


def gbfs_short_names(payload: bytes) -> set[str]:
    """`short_name` values from a GBFS 2.x station_information document, as strings."""
    doc = json.loads(payload)
    stations = doc["data"]["stations"]
    return {str(s["short_name"]).strip() for s in stations if s.get("short_name") is not None}


def list_bucket(
    fetch: Callable[[str], bytes] | None = None, max_pages: int = 50
) -> list[s3list.S3Object]:
    get = fetch or http.get
    objects: list[s3list.S3Object] = []
    token: str | None = None
    for _ in range(max_pages):
        url = BUCKET_URL + "?list-type=2"
        if token:
            url += "&continuation-token=" + quote(token, safe="")
        page = s3list.parse_list_page(get(url).decode())
        objects += page.objects
        token = page.next_token
        if token is None:
            return objects
    raise RuntimeError(f"listing exceeded {max_pages} pages")


def problems(result: dict[str, Any]) -> list[str]:
    """Reasons the probe's evidence can't be trusted; empty means exit 0."""
    out: list[str] = list(result.get("errors", []))
    if result.get("listing_size_matches") is False:
        out.append("downloaded size differs from the listing")
    ins = result.get("inspect")
    if ins is not None:
        if not ins.get("crc_ok"):
            out.append("zip CRC check failed")
        out += [f"unknown header in {c['name']}" for c in ins["chunks"] if c["era"] == "unknown"]
        if ins.get("crc_ok") and "month" not in ins:
            out.append("no current-era chunk to measure")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="citibike-flow-probe")
    ap.add_argument("--months", required=True, help="comma list of YYYY-MM for the window")
    ap.add_argument("--inspect", help="YYYY-MM to inspect (default: latest monthly file)")
    args = ap.parse_args(argv)
    log.configure()
    log.bind(step="probe", run_id=os.environ.get("GITHUB_RUN_ID", "local"))

    months = [m.strip() for m in args.months.split(",") if m.strip()]
    bad = [m for m in [*months, args.inspect or "2000-01"] if not _MONTH.match(m)]
    if bad or not months:
        ap.error(f"months must be YYYY-MM: {bad or 'none given'}")

    files = s3list.classify(list_bucket())
    window = {m: s3list.files_for_month(files, m) for m in months}
    result: dict[str, Any] = {
        "trip_files_total": len(files),
        "window": {
            m: [
                {
                    "key": f.obj.key,
                    "size": f.obj.size,
                    "last_modified": f.obj.last_modified,
                    "yearly": f.yearly,
                }
                for f in fs
            ]
            for m, fs in window.items()
        },
        "errors": [f"no file for {m}" for m, fs in window.items() if not fs],
    }
    # Inspect a monthly (current-era) file by default: a yearly legacy bundle can't give the
    # P6 match share and would download a whole year.
    target = args.inspect or max(
        (m for m, fs in window.items() if any(not f.yearly for f in fs)), default=None
    )
    chosen = s3list.files_for_month(files, target) if target else []
    if not chosen:
        result["errors"].append(f"nothing to inspect (target {target})")
    else:
        result["inspected_month"] = target
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            obj = chosen[0].obj
            zpath = scratch / Path(obj.key).name
            size = http.get_to_file(BUCKET_URL + quote(obj.key), zpath, timeout=600)
            result["listing_size_matches"] = size == obj.size
            names = gbfs_short_names(http.get(GBFS_STATION_INFO))
            result["gbfs_stations"] = len(names)
            result["inspect"] = inspect_zip(zpath, scratch / "x", names)

    issues = problems(result)
    result["problems"] = issues
    text = json.dumps(result, indent=2)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("## citibike-flow probe\n\n```json\n" + text + "\n```\n")
    log.event(_log, "probe_done", files=len(files), months=len(months), problems=len(issues))
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
