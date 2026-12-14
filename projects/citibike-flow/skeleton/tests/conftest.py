from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path

CURRENT_HEADER = [
    "ride_id", "rideable_type", "started_at", "ended_at", "start_station_name",
    "start_station_id", "end_station_name", "end_station_id", "start_lat", "start_lng",
    "end_lat", "end_lng", "member_casual",
]  # fmt: skip


def current_rows(n: int, start: int = 0) -> list[list[str]]:
    rows = []
    for i in range(start, start + n):
        rows.append([
            f"R{i:06d}", "classic_bike" if i % 3 else "electric_bike",
            f"2025-09-{1 + i % 28:02d} 08:{i % 60:02d}:00.000",
            f"2025-09-{1 + i % 28:02d} 09:{i % 60:02d}:00.000",
            f"Station {i % 7}", f"{5000 + i % 7}.0{i % 2}",
            f"Station {(i + 1) % 7}", f"{5000 + (i + 1) % 7}.0{(i + 1) % 2}",
            "40.7", "-73.9", "40.71", "-73.91", "member" if i % 2 else "casual",
        ])  # fmt: skip
    return rows


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")
    return path


def write_trip_zip(
    path: Path, chunks: dict[str, str], extra: dict[str, bytes] | None = None
) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in chunks.items():
            zf.writestr(name, text)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return path


def gbfs_payload(stations: list[dict[str, object]], last_updated: int = 1765500000) -> bytes:
    """A GBFS 2.3 station_information document."""
    import json

    return json.dumps(
        {"last_updated": last_updated, "ttl": 5, "version": "2.3", "data": {"stations": stations}}
    ).encode()


def station(
    short: str, capacity: int = 20, name: str | None = None, **kw: object
) -> dict[str, object]:
    return {
        "station_id": f"uuid-{short}",
        "short_name": short,
        "name": name or f"Station {short}",
        "lat": 40.7,
        "lon": -73.9,
        "capacity": capacity,
        **kw,
    }


def write_gbfs_day(out_dir: Path, dt: str, stations: list[dict[str, object]]) -> Path:
    """One daily file exactly as `citibike_flow.gbfs` writes it."""
    from datetime import date

    from citibike_flow import gbfs

    norm = gbfs.normalize(gbfs_payload(stations))
    gbfs.write_day(gbfs.encode(norm.rows), out_dir, date.fromisoformat(dt))
    return out_dir / f"dt={dt}.csv.gz"
