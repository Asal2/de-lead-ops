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
