"""status.json: the machine-checked verdict of one `dbt build` (criterion 5, P72-P76).

Reads dbt's `run_results.json` + `manifest.json` from the build's target dir and the
warehouse it built (read-only), and writes two files to the out dir:

- `status.json`: deterministic (no wall clock, no run ids), so a forced rebuild on the
  same inputs gives byte-identical bytes (criterion 6). Holds the dbt verdict, per-month
  reconciliation numbers with the check booleans copied from `rpt_reconciliation` (the
  only definition of the equations), per-month station summaries (match-status counts,
  top imbalanced stations) and P11 content checksums of the outputs.
- `run.json`: what ties the file to a run (dbt invocation id and version, GitHub run id).

status.json also carries `inputs` (P77): each month's source refs from the stage report
text and the GBFS day digest that `rpt_build` kept (what this dbt build read, guarded by
the same invocation-id check), and their SHA-256 `fingerprint`. With the same code, two
runs with one fingerprint must have identical `checksums` (criterion 6).

Warehouse sections are read only when this build ran every model they come from with
`success` *and* `rpt_build` carries this build's invocation id; otherwise they
are written as "unverified", so an earlier build's tables never pass as this build's
numbers. Exit codes: 0 ok; 1 written but not ok (one `::error::` line per problem);
2 nothing written (dbt's run files missing or unreadable, an empty window, or an
unexpected error).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import duckdb

from citibike_flow import fingerprint, log
from citibike_flow.checksum import content_checksum

SCHEMA_VERSION = 2  # 2: `inputs` (P77)
TOP_N = 10
PROJECT = "citibike_flow"
# Every model a warehouse section reads; all must be `success` in this invocation.
SOURCE_MODELS = (
    "model.citibike_flow.fct_trips",
    "model.citibike_flow.mart_station_hourly_flow",
    "model.citibike_flow.mart_station_imbalance_monthly",
    "model.citibike_flow.rpt_reconciliation",
    "model.citibike_flow.rpt_build",
)
CHECKSUM_RELATIONS = ("fct_trips", "mart_station_hourly_flow", "mart_station_imbalance_monthly")
CHECKED_TYPES = {"model", "test", "seed", "snapshot"}
# Allowlist: any other node status (error, fail, skipped, runtime error, ...) is a problem.
GOOD = {"success", "pass", "warn"}
# Flags that make a build partial or change its thresholds (P73).
PARTIAL_ARGS = ("select", "exclude", "selector", "empty", "defer", "vars")
UNVERIFIED = "unverified"
WAREHOUSE_KEYS = ("months", "stations", "thresholds", "latest_gbfs_dt", "checksums", "inputs")
THRESHOLD_COLS = ("min_station_match_share", "baseline_max_distance_m")
# rpt_reconciliation columns that are neither per-month counts nor checks.
NOT_COUNTS = {"month", "era", "month_ok", *THRESHOLD_COLS, "latest_gbfs_dt"}
_MSG_MAX = 500

logger = log.get("citibike_flow.report")


class InputError(Exception):
    """There is nothing to judge: no status.json is written."""


# --- dbt verdict -----------------------------------------------------------------------


def load_dbt_run(target_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    out = []
    for name in ("run_results.json", "manifest.json"):
        try:
            doc = json.loads((target_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InputError(f"{name}: {exc}") from exc
        if not isinstance(doc, dict):
            raise InputError(f"{name}: not a JSON object")
        out.append(doc)
    return out[0], out[1]


def summarize_dbt(
    run_results: dict[str, Any], manifest: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(status section, run section). The verdict holds only for a full `dbt build` with
    the project's own vars, whose manifest (same invocation) lists no node without a
    result (P73)."""
    problems: list[str] = []
    meta = run_results.get("metadata") or {}
    args = run_results.get("args") or {}
    if args.get("which") != "build":
        problems.append(f"run_results is from `dbt {args.get('which')}`, not `dbt build`")
    for key in PARTIAL_ARGS:
        if args.get(key):
            value = json.dumps(args[key], sort_keys=True, default=str)
            problems.append(f"run_results is from a partial or overridden build ({key}={value})")
    run_id = meta.get("invocation_id")
    if run_id != (manifest.get("metadata") or {}).get("invocation_id"):
        problems.append("run_results and manifest are from different dbt invocations")

    results = {
        str(r.get("unique_id")): r for r in run_results.get("results") or [] if isinstance(r, dict)
    }
    expected = {
        uid
        for uid, node in (manifest.get("nodes") or {}).items()
        if isinstance(node, dict)
        and node.get("resource_type") in CHECKED_TYPES
        and node.get("package_name") == PROJECT
        # ephemeral models are compiled into others and never get a result
        and (node.get("config") or {}).get("materialized") != "ephemeral"
    }
    if not expected:
        problems.append("manifest lists no models or tests")
    missing = sorted(expected - results.keys())
    if missing:
        problems.append(f"{len(missing)} nodes have no result: {', '.join(missing[:5])}")

    def entry(uid: str) -> dict[str, Any]:
        r = results[uid]
        msg = r.get("message")
        return {
            "unique_id": uid,
            "status": r.get("status"),
            "failures": r.get("failures"),
            # first line only: later lines can carry machine-specific paths
            "message": msg.splitlines()[0][:_MSG_MAX] if isinstance(msg, str) and msg else None,
        }

    failures = [entry(u) for u in sorted(results) if results[u].get("status") not in GOOD]
    warnings = [entry(u) for u in sorted(results) if results[u].get("status") == "warn"]
    problems += [f"dbt {f['status']}: {f['unique_id']}" for f in failures]
    section = {
        "ok": not problems,
        "status_counts": dict(
            sorted(Counter(str(r.get("status")) for r in results.values()).items())
        ),
        "failures": failures,
        "warnings": warnings,
        "problems": problems,
    }
    run = {
        "dbt_invocation_id": run_id,
        "dbt_version": meta.get("dbt_version"),
        "dbt_generated_at": meta.get("generated_at"),
    }
    return section, run


def unverified_models(run_results: dict[str, Any]) -> list[str]:
    status = {
        r.get("unique_id"): r.get("status")
        for r in run_results.get("results") or []
        if isinstance(r, dict)
    }
    return [m for m in SOURCE_MODELS if status.get(m) != "success"]


# --- warehouse sections ----------------------------------------------------------------


def _clean(value: Any) -> Any:
    if isinstance(value, float):
        if not math.isfinite(value):
            return None  # NaN/inf (e.g. a 'nan' coordinate) is not JSON; it is "unknown"
        return 0.0 if value == 0 else value  # -0.0 would serialize differently
    if isinstance(value, date):
        return value.isoformat()
    return value


def _query(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[list[dict[str, Any]], set[str]]:
    """Rows as dicts, and the names of the BOOLEAN columns."""
    cur = con.execute(sql)
    desc = cur.description or []
    cols = [d[0] for d in desc]
    rows = [dict(zip(cols, map(_clean, row), strict=True)) for row in cur.fetchall()]
    return rows, {d[0] for d in desc if str(d[1]) == "BOOLEAN"}


def month_checks(
    recon: list[dict[str, Any]], bool_cols: set[str], expected_months: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Per-month entries: `checks` = every BOOLEAN column of rpt_reconciliation except
    `month_ok` (the SQL is the only definition, P72), verdict = `month_ok`; plus the
    window problems (a month missing on both sides, P75)."""
    problems: list[str] = []
    seen = {r["month"] for r in recon}
    for m in sorted(set(expected_months) - seen):
        problems.append(f"month {m} is in the window but was not built")
    for m in sorted(seen - set(expected_months)):
        problems.append(f"month {m} was built but is not in the window")
    check_cols = sorted(bool_cols - NOT_COUNTS)
    months = []
    for r in sorted(recon, key=lambda x: str(x["month"])):
        checks = {k: r.get(k) is True for k in check_cols}
        counts = {k: v for k, v in r.items() if k not in NOT_COUNTS and k not in bool_cols}
        ok = r.get("month_ok") is True
        months.append(
            {"month": r["month"], "era": r.get("era"), "ok": ok, "checks": checks, **counts}
        )
        failed = [k for k, v in checks.items() if not v]
        problems += [f"month {r['month']}: {k} is false" for k in failed]
        if not ok and not failed:
            problems.append(f"month {r['month']}: month_ok is false")
    return months, problems


TOP_COLS = (
    "imbalance_rank, station_id, station_name, lat, lon, net_departures, imbalance_ratio, "
    "am_peak_net_per_weekday, pm_peak_net_per_weekday, am_peak_imbalance_ratio, "
    "pm_peak_imbalance_ratio, am_peak_imbalance_ratio_change, pm_peak_imbalance_ratio_change, "
    "baseline_station_id, baseline_distance_m, baseline_match_status"
)


def station_summary(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    out: dict[str, Any] = {}
    counts, _ = _query(
        con,
        "SELECT month, any_value(is_baseline) AS is_baseline, baseline_match_status AS s, "
        "count(*) AS n FROM mart_station_imbalance_monthly GROUP BY month, s ORDER BY month, s",
    )
    for c in counts:
        m = out.setdefault(
            c["month"],
            {"is_baseline": c["is_baseline"], "station_count": 0, "match_status_counts": {}},
        )
        m["match_status_counts"][c["s"]] = c["n"]
        m["station_count"] += c["n"]
    top, _ = _query(
        con,
        f"SELECT month, {TOP_COLS} FROM mart_station_imbalance_monthly "  # noqa: S608 constants
        f"WHERE imbalance_rank <= {TOP_N} ORDER BY month, imbalance_rank",
    )
    for t in top:
        out[t.pop("month")].setdefault("top", []).append(t)
    return out


def inputs_section(build: dict[str, Any]) -> tuple[dict[str, Any] | str, list[str]]:
    """The `inputs` section (P77) from the verified `rpt_build` row, or "unverified" with
    the reason as a problem. No window check: rpt_reconciliation reads the same stage
    report, so a missing month is already a P75 problem."""
    try:
        months = fingerprint.month_inputs(json.loads(str(build.get("stage_report"))))
        gbfs = fingerprint.gbfs(build.get("gbfs_days"), build.get("gbfs_digest"))
        fp = fingerprint.fingerprint(months, gbfs)
    except ValueError as exc:  # JSONDecodeError is a ValueError
        return UNVERIFIED, [f"inputs not verified: {str(exc).splitlines()[0][:_MSG_MAX]}"]
    return {"fingerprint": fp, "gbfs": gbfs, "months": months}, []


def warehouse_sections(
    warehouse: Path, expected_months: list[str], invocation_id: str | None
) -> tuple[dict[str, Any] | None, list[str]]:
    """The warehouse sections, or None when the warehouse was not written by this build
    (P74)."""
    con = duckdb.connect(str(warehouse), read_only=True)
    try:
        built_by, _ = _query(con, "SELECT * FROM rpt_build")
        if [r["dbt_invocation_id"] for r in built_by] != [invocation_id]:
            return None, ["warehouse not verified: it was not written by this build"]
        recon, bool_cols = _query(con, "SELECT * FROM rpt_reconciliation")
        if not recon:
            return None, ["warehouse not verified: rpt_reconciliation is empty"]
        months, problems = month_checks(recon, bool_cols, expected_months)
        first = recon[0]
        inputs, input_problems = inputs_section(built_by[0])
        problems += input_problems
        sections: dict[str, Any] = {
            "months": months,
            "stations": station_summary(con),
            "thresholds": {k: first.get(k) for k in THRESHOLD_COLS},
            "latest_gbfs_dt": first.get("latest_gbfs_dt"),
            "checksums": {
                rel: dict(zip(("rows", "checksum"), content_checksum(con, rel), strict=True))
                for rel in CHECKSUM_RELATIONS
            },
            "inputs": inputs,
        }
    finally:
        con.close()
    return sections, problems


# --- assemble + write ------------------------------------------------------------------


def build_status(
    warehouse: Path, target_dir: Path, expected_months: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    run_results, manifest = load_dbt_run(target_dir)
    dbt_section, run = summarize_dbt(run_results, manifest)
    problems = list(dbt_section["problems"])
    status: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "window": sorted(expected_months),
        "dbt": dbt_section,
    }
    sections: dict[str, Any] | None = None
    blocked = unverified_models(run_results)
    if blocked:
        problems.append(f"warehouse not verified: not built in this run: {', '.join(blocked)}")
    else:
        try:
            sections, wh_problems = warehouse_sections(
                warehouse, expected_months, run["dbt_invocation_id"]
            )
        except duckdb.Error as exc:
            problems.append(f"warehouse unreadable: {type(exc).__name__}")
            logger.error("warehouse unreadable", extra={"fields": {"error": str(exc)}})
        else:
            problems += wh_problems
    status.update(sections or dict.fromkeys(WAREHOUSE_KEYS, UNVERIFIED))
    status["problems"] = problems
    status["ok"] = not problems
    run["github_run_id"] = os.environ.get("GITHUB_RUN_ID")
    return status, run


def dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Write status.json for one dbt build.")
    p.add_argument("--warehouse", type=Path, required=True)
    p.add_argument("--target-dir", type=Path, required=True, help="dbt build's target dir")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument(
        "--expected-months",
        required=True,
        help="comma-separated YYYY-MM: the window plus the baseline month (from plan.json)",
    )
    a = p.parse_args(argv)
    log.configure()
    log.bind(step="report")
    months = [m.strip() for m in a.expected_months.split(",") if m.strip()]
    try:
        if not months:
            raise InputError("--expected-months is empty: there is no window to verify")
        status, run = build_status(a.warehouse, a.target_dir, months)
        status_text, run_text = dumps(status), dumps(run)
    except InputError as exc:
        print(f"::error::report: {exc}")
        return 2
    except Exception as exc:  # exit 1 means "written"; anything unexpected wrote nothing
        logger.exception("report failed")
        print(f"::error::report: {type(exc).__name__}: nothing written")
        return 2
    write_atomic(a.out_dir / "status.json", status_text)
    write_atomic(a.out_dir / "run.json", run_text)
    log.event(
        logger,
        "status written",
        ok=status["ok"],
        problems=len(status["problems"]),
        months=len(months),
    )
    for prob in status["problems"]:
        print(f"::error::report: {prob}")
    return 0 if status["ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
