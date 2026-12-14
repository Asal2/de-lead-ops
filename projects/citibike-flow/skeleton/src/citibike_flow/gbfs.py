"""GBFS station_information → one normalized, gzipped CSV per New York date (P4, P8).

The daily files are the only input this project cannot re-fetch later (P2), so capture
never fails on content it can resolve:

- stations without a `short_name` (depots, test stations) are dropped and counted;
- a `short_name` listed twice keeps the row with the lowest `station_id` (then the
  lowest row, so feed order never matters) and is counted and logged (P59);
- an unusable lat/lon/capacity (text, NaN, inf, fractional or negative capacity) is
  written blank and counted, and a non-object entry is skipped and counted; GBFS 3.0
  localized names are read as their English text (P59).

Attributes are normalized before anything hashes them (P8): names trimmed with inner
whitespace collapsed, lat/lon rounded to 5 dp, capacity as int (blank when missing).

`dt` is the New York date of the fetch, not the feed's `last_updated`: a stale feed must
not rewrite yesterday's file (P60). The first capture of a date wins. Writing the same
bytes again is a no-op; different bytes for an existing date are kept out and logged,
so the same-day retry cron can tell "today exists".

Output: `<out-dir>/dt=YYYY-MM-DD.csv.gz` with a fixed header, rows sorted by
`short_name`, gzip mtime 0: the same input gives the same bytes (P11).
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import math
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from citibike_flow import log

_log = log.get(__name__)
NY = ZoneInfo("America/New_York")
HEADER = ("short_name", "station_id", "name", "lat", "lon", "capacity")
_WS = re.compile(r"\s+")
_DT = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class GbfsError(ValueError):
    """The payload is not a GBFS station_information document."""


@dataclass(frozen=True)
class Normalized:
    rows: list[tuple[str, str, str, str, str, str]]
    dropped_no_short_name: int
    duplicate_short_names: list[str]
    bad_fields: int = 0  # unusable lat/lon/capacity written blank, or non-object entries


def _text(v: Any) -> str:
    return _WS.sub(" ", str(v)).strip() if v is not None else ""


def _name(v: Any) -> str:
    # GBFS 3.0 localizes names as [{"text": ..., "language": ...}]: take English, else
    # the first entry, so a feed upgrade doesn't make every station a 'change'.
    if isinstance(v, list):
        texts = [x for x in v if isinstance(x, dict)]
        en = [x for x in texts if str(x.get("language", "")).lower().startswith("en")]
        pick = (en or texts or [{}])[0]
        return _text(pick.get("text"))
    return _text(v)


def _number(v: Any) -> float | None:
    """A finite float, or None for blank/garbage (NaN and inf included)."""
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def normalize(payload: bytes) -> Normalized:
    """Never fails on a single station: a bad field is written blank and counted."""
    try:
        doc = json.loads(payload)
        stations = doc["data"]["stations"]
    except (ValueError, KeyError, TypeError) as e:
        raise GbfsError(f"not a GBFS station_information document: {e}") from e
    if not isinstance(stations, list):
        raise GbfsError("data.stations is not a list")
    best: dict[str, tuple[str, str, str, str, str, str]] = {}
    dupes: set[str] = set()
    dropped = bad = 0
    for s in stations:
        if not isinstance(s, dict):
            bad += 1
            continue
        short = _text(s.get("short_name"))
        if not short:
            dropped += 1
            continue
        fields: list[str] = []
        for key in ("lat", "lon"):
            f = _number(s.get(key))
            bad += f is None and s.get(key) not in (None, "")
            fields.append("" if f is None else f"{round(f, 5):.5f}")
        cap = _number(s.get("capacity"))
        if cap is not None and (cap != int(cap) or cap < 0):
            cap = None
        bad += cap is None and s.get("capacity") not in (None, "")
        row = (
            short,
            _text(s.get("station_id")),
            _name(s.get("name")),
            fields[0],
            fields[1],
            "" if cap is None else str(int(cap)),
        )
        if short in best:
            dupes.add(short)
            if row >= best[short]:  # lowest station_id, then lowest row: order-free (P11)
                continue
        best[short] = row
    rows = [best[k] for k in sorted(best)]
    return Normalized(rows, dropped, sorted(dupes), bad)


def encode(rows: list[tuple[str, str, str, str, str, str]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(HEADER)
    w.writerows(rows)
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as gz:
        gz.write(buf.getvalue().encode("utf-8"))
    return out.getvalue()


def write_day(
    data: bytes, out_dir: Path, dt: date
) -> Literal["written", "unchanged", "kept_existing"]:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"dt={dt.isoformat()}.csv.gz"
    if path.exists():
        return "unchanged" if path.read_bytes() == data else "kept_existing"
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return "written"


def ny_date(now: datetime) -> date:
    return now.astimezone(NY).date()


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(prog="citibike-flow-gbfs")
    ap.add_argument("--input", type=Path, required=True, help="station_information.json")
    ap.add_argument("--out-dir", type=Path, required=True, help="gbfs/ directory")
    ap.add_argument("--dt", help="NY date of the fetch (default: now in New York)")
    args = ap.parse_args(argv)
    log.configure()
    log.bind(step="gbfs", run_id=os.environ.get("GITHUB_RUN_ID", "local"))
    if args.dt is not None and not _DT.match(args.dt):
        print(f"::error::--dt must be YYYY-MM-DD, got {args.dt!r}")
        return 1
    try:
        dt = date.fromisoformat(args.dt) if args.dt else ny_date(now or datetime.now(UTC))
        norm = normalize(args.input.read_bytes())
    except (GbfsError, ValueError, OSError) as e:
        print(f"::error::{e}")
        log.event(_log, "gbfs_failed", error=str(e))
        return 1
    if not norm.rows:
        print("::error::no station with a short_name in the feed")
        log.event(_log, "gbfs_failed", error="empty")
        return 1
    if norm.bad_fields:
        print(f"::warning::{norm.bad_fields} unusable station field(s) written blank")
    if norm.duplicate_short_names:
        print(
            f"::warning::duplicate short_name kept lowest station_id: {norm.duplicate_short_names}"
        )
    result = write_day(encode(norm.rows), args.out_dir, dt)
    if result == "kept_existing":
        print(f"::warning::dt={dt} already captured with different content; kept the first")
    log.event(
        _log,
        "gbfs_done",
        dt=dt.isoformat(),
        result=result,
        stations=len(norm.rows),
        dropped_no_short_name=norm.dropped_no_short_name,
        duplicate_short_names=norm.duplicate_short_names,
        bad_fields=norm.bad_fields,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
