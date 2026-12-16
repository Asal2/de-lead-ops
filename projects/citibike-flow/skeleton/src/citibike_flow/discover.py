"""M1 discover: S3 listing → per-month sources for the window → diff vs the manifest.

A trips run rebuilds only when this diff says something changed (P1, P17). Pure functions
plus a small CLI; the listing is fetched through `probe.list_bucket` so tests use fixtures.

Per month, the diff is one of (P35):
- `new`: in the window, not in the manifest (first run, or the window grew);
- `unchanged`: same source keys, sizes and Last-Modified (ETags are never compared, P9);
- `changed`: keys, size or Last-Modified differ (a re-upload, or a move into a yearly
  bundle). Publish applies one rule to it: hold if rows drop > 5 % (P16), else republish
  only if the content checksum changed (P9);
- `held`: the listing equals the sources a previous run held under P16 → the run is blocked
  until a manual dispatch with `--release-holds` (P36, P43);
- `vanished`: in the manifest, no source in the listing now → its outputs stay, and the
  whole run is blocked (exit 3), since a rebuild from source would have a hole (P37);
- `dropped`: in the manifest, no longer in the window → marts change, rebuild.

Errors (exit 1, never rebuild): a window month that never had a source, a month whose keys
mix naming families or skip chunk numbers (P38), a listing with no trip files while the
manifest has months (P37), and a missing manifest without `--first-run` (P39).

A rebuild also runs when the GBFS days the build reads changed (P67, bounded by the P78
cutoff), when the code version changed (P79), or on `--force` (criterion 6). `reasons` in
plan.json says which.

GBFS staleness (P90): when the newest captured day is more than `GBFS_STALE_DAYS` New York
days old, discover warns and sets the `gbfs_stale` output; trips.yml fails the run after
publishing, so a dead gbfs.yml shows up in the daily trips run. It never blocks a rebuild:
the P78 cutoff already bounds which days a build reads.

`--first-run`, `--release-holds` and `--force` are workflow_dispatch inputs only; the
scheduled run never passes them (P39, P43).

Publish must commit the manifest even when no outputs changed (a no-op `changed` month, or a
hold), or the next run rebuilds the same thing again (P36).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from citibike_flow import log, probe, s3list

_log = log.get(__name__)
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_CHUNK = re.compile(r"^(?P<family>.+?)(?:_(?P<n>\d+))?(?P<ext>(?:\.csv)?\.zip)$")
MANIFEST_VERSION = 1
GBFS_STALE_DAYS = 2  # normal is 0-1; gbfs.yml itself goes red on one lost day (P87)
NY = ZoneInfo("America/New_York")

Status = Literal["new", "unchanged", "changed", "held", "vanished", "dropped"]
_ORDER: tuple[Status, ...] = ("new", "unchanged", "changed", "held", "vanished", "dropped")
REBUILD: frozenset[str] = frozenset({"new", "changed", "dropped"})


def canonical_time(value: str) -> str:
    """Last-Modified as `YYYY-MM-DDTHH:MM:SS.mmmZ` (UTC), whatever ISO form it came in,
    so a format change never reads as a revision (P40). Raises ValueError otherwise."""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError) as e:
        raise ValueError(f"bad Last-Modified {value!r}") from e
    if dt.tzinfo is None:
        raise ValueError(f"Last-Modified without a timezone: {value!r}")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


@dataclass(frozen=True, order=True)
class SourceRef:
    key: str
    size: int
    last_modified: str
    yearly: bool

    @classmethod
    def from_json(cls, s: Any) -> SourceRef:
        if not isinstance(s, dict):
            raise ValueError(f"source entry is not an object: {s!r}")
        key, size, lm, yearly = s.get("key"), s.get("size"), s.get("last_modified"), s.get("yearly")
        if not isinstance(key, str) or not isinstance(lm, str) or not isinstance(yearly, bool):
            raise ValueError(f"bad source entry: {s!r}")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError(f"bad source size: {s!r}")
        return cls(key, size, canonical_time(lm), yearly)


@dataclass(frozen=True)
class MonthDiff:
    month: str
    status: Status
    sources: list[SourceRef]  # current listing (empty for vanished/dropped)
    previous: list[SourceRef]  # from the manifest (empty for new)


@dataclass(frozen=True)
class Plan:
    months: list[MonthDiff]
    errors: list[str]
    released: list[str] = field(default_factory=list)  # holds released by --release-holds
    # Why a rebuild runs: listing (a month new/changed/dropped), gbfs, code, force (P79).
    extra_reasons: list[str] = field(default_factory=list)
    gbfs: dict[str, Any] | None = None  # {cutoff, days, digest} of the days read (P78)
    code_version: str | None = None

    @property
    def reasons(self) -> list[str]:
        listing = ["listing"] if any(d.status in REBUILD for d in self.months) else []
        return listing + [r for r in self.extra_reasons if r != "listing"]

    @property
    def blocked(self) -> list[str]:
        """Months whose kept outputs can't be rebuilt from the bucket as it is now (the
        source is gone, or holds content P16 refused), so no rebuild may run (P37, P43)."""
        return [d.month for d in self.months if d.status in ("vanished", "held")]

    @property
    def rebuild(self) -> bool:
        return not self.errors and not self.blocked and bool(self.reasons)

    def downloads(self) -> dict[str, list[str]]:
        """Each source key once, with the months it serves, so a yearly bundle is fetched
        once per run, not once per month (P41)."""
        out: dict[str, list[str]] = defaultdict(list)
        for d in self.months:
            for s in d.sources:
                out[s.key].append(d.month)
        return {k: sorted(v) for k, v in sorted(out.items())}

    def to_json(self) -> dict[str, Any]:
        return {
            "rebuild": self.rebuild,
            "reasons": self.reasons,
            "gbfs": self.gbfs,
            "code_version": self.code_version,
            "errors": self.errors,
            "blocked": self.blocked,
            "released_holds": self.released,  # publish skips the P16 hold for these (P43)
            "counts": {s: sum(d.status == s for d in self.months) for s in _ORDER},
            "downloads": self.downloads(),
            "months": [
                {
                    "month": d.month,
                    "status": d.status,
                    "sources": [asdict(s) for s in d.sources],
                    "previous": [asdict(s) for s in d.previous],
                }
                for d in self.months
            ],
        }


@dataclass(frozen=True)
class Manifest:
    sources: dict[str, list[SourceRef]]
    held: dict[str, list[SourceRef]]  # month → the listing a run held under P16
    gbfs_digest: str | None = None  # inputs.gbfs.digest of the published build (P78)
    code_version: str | None = None  # code version of the published build (P79)


def parse_months(text: str) -> list[str]:
    """Comma list of YYYY-MM → sorted unique list. Raises ValueError on a bad entry."""
    months = sorted({m.strip() for m in text.split(",") if m.strip()})
    bad = [m for m in months if not _MONTH.match(m)]
    if bad or not months:
        raise ValueError(f"months must be YYYY-MM: {bad or 'none given'}")
    return months


def latest_months(files: list[s3list.TripFile], n: int) -> list[str]:
    """`n` consecutive calendar months ending at the newest month that has a monthly file,
    so the window never goes red while the next month is not out yet (P42). Older months
    resolve through `files_for_month`, which falls back to a yearly bundle."""
    monthly = [f.period for f in files if not f.yearly]
    if not monthly or n < 1:
        return []
    y, m = map(int, max(monthly).split("-"))
    out = []
    for _ in range(n):  # N consecutive calendar months; diff errors on any without a source
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return sorted(out)


def _family_errors(month: str, files: list[s3list.TripFile]) -> list[str]:
    """A month's monthly keys must be one naming family with chunks _1.._n (P38)."""
    if not files or files[0].yearly:
        return []
    families: dict[str, list[int]] = defaultdict(list)
    for f in files:
        m = _CHUNK.match(f.obj.key)
        if m is None:  # pragma: no cover - classify only passes matching keys
            return [f"{month}: unexpected key {f.obj.key}"]
        families[m["family"] + m["ext"]].append(int(m["n"]) if m["n"] else 0)
    if len(families) > 1:
        return [f"{month}: keys from {len(families)} naming families: {sorted(families)}"]
    (nums,) = families.values()
    if 0 in nums and len(nums) > 1:
        return [f"{month}: an unchunked key next to chunk keys"]
    if nums != [0] and sorted(nums) != list(range(1, len(nums) + 1)):
        return [f"{month}: chunk numbers {sorted(nums)} are not 1..{len(nums)}"]
    return []


def window_sources(
    files: list[s3list.TripFile], months: list[str]
) -> tuple[dict[str, list[SourceRef]], list[str]]:
    """Sources per window month (monthly files, else that year's bundle), sorted by key,
    plus naming-family errors."""
    out: dict[str, list[SourceRef]] = {}
    errors: list[str] = []
    for m in months:
        chosen = s3list.files_for_month(files, m)
        errors += _family_errors(m, chosen)
        out[m] = sorted(
            SourceRef(f.obj.key, f.obj.size, canonical_time(f.obj.last_modified), f.yearly)
            for f in chosen
        )
    return out, errors


def load_manifest(path: Path) -> Manifest | None:
    """What the last published run recorded; None if the file does not exist.

    Raises ValueError on anything this code can't read, so a format change never looks like
    an empty manifest (which would rebuild and republish everything)."""
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"manifest {path} is not JSON") from e
    if not isinstance(doc, dict) or doc.get("schema_version") != MANIFEST_VERSION:
        raise ValueError(f"unsupported manifest schema_version in {path}")
    months = doc.get("months")
    if not isinstance(months, dict):
        raise ValueError(f"manifest {path} has no months object")
    sources: dict[str, list[SourceRef]] = {}
    held: dict[str, list[SourceRef]] = {}
    for m, entry in months.items():
        if not _MONTH.match(m) or not isinstance(entry, dict):
            raise ValueError(f"manifest {path}: bad month entry {m!r}")
        for name, into in (("sources", sources), ("held", held)):
            raw = entry.get(name, [] if name == "held" else None)
            if not isinstance(raw, list):
                raise ValueError(f"manifest {path}: {m}.{name} is not a list")
            if raw or name == "sources":
                into[m] = sorted(SourceRef.from_json(s) for s in raw)
    gbfs_digest = ((doc.get("inputs") or {}).get("gbfs") or {}).get("digest")
    code_version = doc.get("code_version")
    for name, val in (("inputs.gbfs.digest", gbfs_digest), ("code_version", code_version)):
        if val is not None and not isinstance(val, str):
            raise ValueError(f"manifest {path}: {name} is not a string")
    return Manifest(sources, held, gbfs_digest, code_version)


def with_triggers(
    plan: Plan,
    previous: Manifest | None,
    gbfs: dict[str, Any],
    code_version: str,
    force: bool = False,
) -> Plan:
    """Add the non-listing rebuild reasons (P79): the GBFS day set read by the build
    changed (P67/P78), the code version changed, or a forced rebuild was asked for."""
    extra = []
    if previous is not None:
        if previous.gbfs_digest != gbfs["digest"]:
            extra.append("gbfs")
        if previous.code_version != code_version:
            extra.append("code")
    if force:
        extra.append("force")
    return Plan(plan.months, plan.errors, plan.released, extra, gbfs, code_version)


def select_gbfs(gbfs_dir: Path, months: list[str], baseline: list[str]) -> dict[str, Any]:
    """The GBFS days a build of this window reads (P78): {cutoff, days, digest}.
    Raises ValueError when there is no day file at all (gbfs.yml has not run yet)."""
    from citibike_flow import fingerprint  # fingerprint imports this module

    window = [m for m in months if m not in baseline] or months
    files = fingerprint.gbfs_day_files(gbfs_dir)
    cutoff = fingerprint.gbfs_cutoff(list(files), fingerprint.month_end(max(window)))
    if cutoff is None:
        raise ValueError(f"no GBFS day file in {gbfs_dir}; gbfs.yml must run first")
    chosen = sorted((d, p) for d, p in files.items() if d <= cutoff)
    return {
        "cutoff": cutoff.isoformat(),
        "files": [p.name for _, p in chosen],  # the workflow copies exactly these
        **fingerprint.gbfs_digest(chosen),
    }


def gbfs_staleness(gbfs_dir: Path, today: date) -> tuple[date, int] | None:
    """(newest captured day, its age in days on `today`), or None with no day file (that
    case, and a badly named file, are already discover errors via `select_gbfs`)."""
    from citibike_flow import fingerprint  # fingerprint imports this module

    try:
        days = fingerprint.gbfs_day_files(gbfs_dir)
    except ValueError:
        return None
    if not days:
        return None
    newest = max(days)
    return newest, (today - newest).days


def diff(
    previous: Manifest | None,
    current: dict[str, list[SourceRef]],
    *,
    release_holds: bool = False,
) -> Plan:
    prev = previous.sources if previous else {}
    held = {} if release_holds or previous is None else previous.held
    out: list[MonthDiff] = []
    errors: list[str] = []
    for m in sorted(set(prev) | set(current)):
        cur, old = current.get(m), prev.get(m, [])
        if cur is None:
            out.append(MonthDiff(m, "dropped", [], old))
        elif not cur:
            if old:
                out.append(MonthDiff(m, "vanished", [], old))
            else:
                errors.append(f"no source file for {m}")
        elif not old:
            out.append(MonthDiff(m, "new", cur, []))
        elif cur == held.get(m):
            # Before `unchanged`: a hold triggered by a code or GBFS rebuild records the
            # unchanged listing, and must block too, or every run would rebuild it again.
            out.append(MonthDiff(m, "held", cur, old))
        elif cur == old:
            out.append(MonthDiff(m, "unchanged", cur, old))
        else:
            out.append(MonthDiff(m, "changed", cur, old))
    if prev and current and all(not v for v in current.values()):
        errors.append("listing has no trip file for any window month; refusing to go stale")
    released = sorted(previous.held) if release_holds and previous else []
    return Plan(out, errors, released)


def manifest_months(
    plan: Plan, new_holds: frozenset[str] = frozenset()
) -> dict[str, dict[str, Any]]:
    """The `months` object publish commits for this plan (it adds rows and checksums, P3).

    Applied months get their current sources and no `held`. A month publish held under P16
    (`new_holds`) or one still held keeps its previous sources and records the refused
    listing as `held`. A vanished month keeps its previous sources. Dropped months go."""
    if plan.errors:
        raise ValueError(f"plan has errors: {plan.errors}")
    out: dict[str, dict[str, Any]] = {}
    for d in plan.months:
        if d.status == "dropped":
            continue
        if d.status == "held" or d.month in new_holds:
            out[d.month] = {
                "sources": [asdict(s) for s in d.previous],
                "held": [asdict(s) for s in d.sources],
            }
        elif d.status == "vanished":
            out[d.month] = {"sources": [asdict(s) for s in d.previous]}
        else:
            out[d.month] = {"sources": [asdict(s) for s in d.sources]}
    return out


def _annotate(level: str, text: str) -> None:
    """A GitHub annotation, so a warning shows on the run page, not only in JSON logs."""
    print(f"::{level}::{text}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="citibike-flow-discover")
    win = ap.add_mutually_exclusive_group(required=True)
    win.add_argument("--months", help="explicit comma list of YYYY-MM")
    win.add_argument("--latest", type=int, help="newest N months with a monthly file")
    ap.add_argument("--baseline", default="", help="extra comma list of YYYY-MM (2019 month)")
    ap.add_argument("--manifest", type=Path, required=True, help="manifest.json from `data`")
    ap.add_argument("--first-run", action="store_true", help="allow a missing manifest")
    ap.add_argument("--release-holds", action="store_true", help="rebuild held months (P16)")
    ap.add_argument("--force", action="store_true", help="rebuild even if nothing changed")
    ap.add_argument("--gbfs-dir", type=Path, required=True, help="gbfs/ day files from `data`")
    ap.add_argument("--code-version", required=True, help="hash of the code trees (P79)")
    ap.add_argument("--out", type=Path, required=True, help="where to write plan.json")
    ap.add_argument("--today", type=date.fromisoformat, help="NY date for the GBFS staleness "
                    "check (tests); default: today in New York")  # fmt: skip
    args = ap.parse_args(argv)
    log.configure()
    log.bind(step="discover", run_id=os.environ.get("GITHUB_RUN_ID", "local"))
    try:
        explicit = parse_months(args.months) if args.months else []
        baseline = parse_months(args.baseline) if args.baseline.strip() else []
    except ValueError as e:
        ap.error(str(e))
    if args.latest is not None and args.latest < 1:
        ap.error("--latest must be >= 1")

    # Fail on a bad or missing manifest before any fetch.
    previous = load_manifest(args.manifest)
    if previous is None and not args.first_run:
        raise SystemExit(
            f"error: {args.manifest} missing; pass --first-run if the data branch is new"
        )
    files = s3list.classify(probe.list_bucket())
    months = sorted({*(explicit or latest_months(files, args.latest)), *baseline})
    current, family_errors = window_sources(files, months)
    plan = diff(previous, current, release_holds=args.release_holds)
    errors = family_errors + plan.errors
    try:
        gbfs = select_gbfs(args.gbfs_dir, months, baseline)
    except ValueError as e:
        errors.append(str(e))
        gbfs = {"cutoff": None, "files": [], "days": 0, "digest": None}
    plan = with_triggers(
        Plan(plan.months, errors, plan.released), previous, gbfs, args.code_version, args.force
    )
    today = args.today or datetime.now(NY).date()
    staleness = gbfs_staleness(args.gbfs_dir, today)
    stale = staleness is not None and staleness[1] > GBFS_STALE_DAYS
    if staleness is not None and stale:
        _annotate(
            "warning",
            f"GBFS stale: newest captured day {staleness[0]} is {staleness[1]} days old "
            f"(> {GBFS_STALE_DAYS}); is gbfs.yml running? (P90)",
        )
        log.event(_log, "gbfs_stale", newest=staleness[0].isoformat(), age_days=staleness[1])

    doc = plan.to_json()
    args.out.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for d in plan.months:
        if d.status in ("vanished", "held"):
            _annotate(
                "warning", f"{d.month} {d.status}: outputs kept ({[s.key for s in d.previous]})"
            )
            log.event(_log, f"source_{d.status}", month=d.month, kept=[s.key for s in d.previous])
    for err in plan.errors:
        _annotate("error", err)
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"rebuild={'true' if plan.rebuild else 'false'}\n")
            fh.write(f"gbfs_stale={'true' if stale else 'false'}\n")
    log.event(_log, "discover_done", trip_files=len(files), months=months, rebuild=plan.rebuild,
              reasons=plan.reasons, gbfs_cutoff=gbfs["cutoff"], errors=len(plan.errors),
              **doc["counts"])  # fmt: skip
    # 1 = errors, 3 = blocked (vanished/held): both turn the scheduled run red, so the
    # runner's email reports stale outputs instead of a green run hiding them (P44).
    return 1 if plan.errors else 3 if plan.blocked else 0


if __name__ == "__main__":
    sys.exit(main())
