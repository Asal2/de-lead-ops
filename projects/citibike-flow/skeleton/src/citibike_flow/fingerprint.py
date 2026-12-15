"""Inputs fingerprint: what one build was made from, as one hash (P77).

A build's data inputs are (a) the bucket objects each month was staged from and (b) every
GBFS day the station dimension saw (P67: SCD2 depends on the whole day set, not only the
latest day). The fingerprint is a SHA-256 over a canonical JSON of both:

    {"v": 1, "gbfs": {"days": N, "digest": "<sha256>"},
     "months": {"YYYY-MM": [{"key", "last_modified", "size", "yearly"}, ...]}}

`stage` writes each month's refs into stage_report.json (the listing entries the download
was size-checked against); dbt's `rpt_build` keeps the stage report text it read and the
GBFS digest; `report` hashes them into status.json. With the same code (commit, dbt and
DuckDB versions, in run.json), the same fingerprint must give the same P11 content
checksums (criterion 6). Publish (M3b) records the hash with those versions.

Known gaps: the ETag is left out (multipart ETags are not content hashes, P9), and the
refs come from the listing, not the GET response, so an object replaced with the same
size between discover and stage keeps the old Last-Modified here. The content checksums
in status.json still show such a change.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from citibike_flow.discover import canonical_time

VERSION = 1
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
REF_KEYS = ("key", "last_modified", "size", "yearly")


def ref(raw: Any) -> dict[str, Any]:
    """One source ref, validated and normalized (Last-Modified canonical, P40).

    Raises ValueError on anything else, so a malformed report never hashes as a
    different-but-valid input set."""
    if not isinstance(raw, dict):
        raise ValueError(f"source ref is not an object: {raw!r}")
    key, size, lm, yearly = (raw.get(k) for k in ("key", "size", "last_modified", "yearly"))
    if not isinstance(key, str) or not key:
        raise ValueError(f"source ref without a key: {raw!r}")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError(f"source ref {key!r}: bad size {size!r}")
    if not isinstance(lm, str):
        raise ValueError(f"source ref {key!r}: bad last_modified {lm!r}")
    if not isinstance(yearly, bool):
        raise ValueError(f"source ref {key!r}: bad yearly {yearly!r}")
    return {"key": key, "last_modified": canonical_time(lm), "size": size, "yearly": yearly}


def refs(raw: list[Any]) -> list[dict[str, Any]]:
    """A month's refs: validated, sorted by key, no key twice."""
    out = sorted((ref(r) for r in raw), key=lambda r: str(r["key"]))
    keys = [r["key"] for r in out]
    if len(set(keys)) != len(keys):
        raise ValueError(f"source key listed twice: {keys}")
    if not out:
        raise ValueError("a month with no source refs")
    return out


def month_inputs(stage_report: Any) -> dict[str, list[dict[str, Any]]]:
    """`months -> inputs` from a stage report (schema_version 3); ValueError if absent."""
    if not isinstance(stage_report, dict) or stage_report.get("schema_version") != 3:
        version = stage_report.get("schema_version") if isinstance(stage_report, dict) else None
        raise ValueError(f"stage report schema_version {version!r}, expected 3")
    months = stage_report.get("months")
    if not isinstance(months, dict) or not months:
        raise ValueError("stage report has no months")
    out: dict[str, list[dict[str, Any]]] = {}
    for m, entry in sorted(months.items()):
        if not _MONTH.match(str(m)) or not isinstance(entry, dict):
            raise ValueError(f"stage report: bad month entry {m!r}")
        raw = entry.get("inputs")
        if not isinstance(raw, list):
            raise ValueError(f"stage report: {m} has no inputs list")
        out[m] = refs(raw)
    return out


def gbfs(days: Any, digest: Any) -> dict[str, Any]:
    """The GBFS part, validated: day count and the digest `rpt_build` computed."""
    if not isinstance(days, int) or isinstance(days, bool) or days < 1:
        raise ValueError(f"gbfs_days {days!r}: the build read no GBFS day")
    if not isinstance(digest, str) or not _SHA256.match(digest):
        raise ValueError(f"gbfs_digest {digest!r} is not a SHA-256 hex digest")
    return {"days": days, "digest": digest}


def fingerprint(months: dict[str, list[dict[str, Any]]], gbfs_part: dict[str, Any]) -> str:
    """SHA-256 hex of the canonical inputs document."""
    doc = {
        "v": VERSION,
        "gbfs": gbfs(gbfs_part.get("days"), gbfs_part.get("digest")),
        "months": {m: refs(r) for m, r in sorted(months.items())},
    }
    text = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


# --- GBFS day selection (P78) -----------------------------------------------------------

GBFS_DAYS_PAST_WINDOW = 3  # observed days read past the window end (P78)
_GBFS_FILE = re.compile(r"^dt=(\d{4}-\d{2}-\d{2})\.csv\.gz$")


def gbfs_day_files(gbfs_dir: Path) -> dict[date, Path]:
    """Day files `dt=YYYY-MM-DD.csv.gz` in `gbfs_dir`, by date. Other names are ignored;
    a name that matches but is not a real date is an error."""
    out: dict[date, Path] = {}
    for p in sorted(gbfs_dir.iterdir()) if gbfs_dir.is_dir() else []:
        m = _GBFS_FILE.match(p.name)
        if m:
            try:
                out[date.fromisoformat(m.group(1))] = p
            except ValueError as e:
                raise ValueError(f"GBFS file with a bad date: {p.name}") from e
    return out


def month_end(month: str) -> date:
    y, m = map(int, month.split("-"))
    nxt = date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)
    return nxt - timedelta(days=1)


def gbfs_cutoff(days: list[date], window_end: date, k: int = GBFS_DAYS_PAST_WINDOW) -> date | None:
    """The last GBFS day a trips build reads (P78): every day up to the window end, plus the
    next `k` observed days after max(window end, first day - 1). Later days cannot change
    which station version an in-window trip joins (a version that starts after the window
    only shortens the previous one past the window; a retirement needs its first missing
    observed day inside the window, which `k` observed days past the end settle), so the
    input set stops growing and a scheduled run can no-op (criterion 6). With fewer than
    `k` days past the anchor, every day is read and the set grows until it settles."""
    if not days:
        return None
    ordered = sorted(days)
    anchor = max(window_end, ordered[0] - timedelta(days=1))
    before = [d for d in ordered if d <= anchor]
    after = [d for d in ordered if d > anchor][:k]
    return max(before + after)


def gbfs_digest(files: list[tuple[date, Path]]) -> dict[str, Any]:
    """{days, digest} exactly as dbt's `rpt_build` computes it: SHA-256 hex over
    "YYYY-MM-DD:<sha256 of the file bytes>" lines joined by newlines, in date order."""
    lines = []
    for d, p in sorted(files):
        lines.append(f"{d.isoformat()}:{hashlib.sha256(p.read_bytes()).hexdigest()}")
    digest = hashlib.sha256("\n".join(lines).encode("ascii")).hexdigest()
    return gbfs(len(lines), digest)
