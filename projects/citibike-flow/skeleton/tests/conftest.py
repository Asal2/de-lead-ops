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
