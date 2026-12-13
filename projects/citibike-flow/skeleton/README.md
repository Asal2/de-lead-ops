# citibike-flow

Station flow and imbalance marts for Citi Bike NYC, built from the public monthly trip
files and a daily GBFS station snapshot, with a slowly changing station dimension
(SCD2). Python 3.13, DuckDB, dbt-core + dbt-duckdb, GitHub Actions. Design and decision
record: `docs/DESIGN.md`, `docs/DECISIONS.md`.

**Status: M1b** (skeleton, lock, CI and probe staged; discover and stage built on fixtures). See `docs/STATUS.md`.

## Quick start

```bash
make setup          # pip install --require-hashes -r requirements-dev.lock, then the package
make check          # ruff, mypy --strict, unit + integration tests (fixtures, no network)
```

The integration tests run the real flow on fixtures: a multi-chunk month zip is
inspected (CRC, macOS junk skipped), a CSV is staged to Parquet and built with
`dbt build` (models and tests), the build is repeated and must give the same content
checksum, and a duplicate `ride_id` must fail the build.

## Probe the live sources

The dev workspace never downloads real data. `probe.yml` (Actions → probe → Run
workflow) prints the listing for a window, inspects one month's zip and reports the
share of trips whose station id matches a GBFS `short_name`.

## Discover (M1a)

`python -m citibike_flow.discover --latest 3 --baseline 2019-10 --manifest manifest.json
--out plan.json` lists the bucket, picks the window and diffs it against the manifest on
the `data` branch. `plan.json` says per month `new / unchanged / changed / held / vanished
/ dropped`, lists each zip to download once, and sets `rebuild=true|false` in
`$GITHUB_OUTPUT`. Exit 0 ok, 1 error, 3 blocked (a vanished or held month keeps its
outputs and needs a look). See DECISIONS P35–P44.

## Stage (M1b)

`python -m citibike_flow.stage --plan plan.json --out staged --report stage_report.json`
downloads each zip in the plan once and checks its byte count against the listing and its
CRC. It then reads each month's chunk CSVs by column name, casts them with counted
failures, and dedupes `ride_id`. The result is `staged/month=YYYY-MM/trips.parquet`.
`stage_report.json` reconciles every month (`file_rows = staged_rows + null_ride_id +
exact_duplicates + conflict_duplicates`) and carries a content checksum.

A failed run (short download, bad CRC, unknown header, unparseable timestamps) exits 1. It
leaves the previous `staged/` as it was and writes no report. For now, only the current
(2021-02 on) schema is mapped. See DECISIONS P45–P51.
