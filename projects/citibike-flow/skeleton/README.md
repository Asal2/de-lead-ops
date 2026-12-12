# citibike-flow

Station flow and imbalance marts for Citi Bike NYC, built from the public monthly trip
files and a daily GBFS station snapshot, with a slowly changing station dimension
(SCD2). Python 3.13, DuckDB, dbt-core + dbt-duckdb, GitHub Actions. Design and decision
record: `docs/DESIGN.md`, `docs/DECISIONS.md`.

**Status: M0** (skeleton, hashed lock, CI, source probe). See `docs/STATUS.md`.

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
