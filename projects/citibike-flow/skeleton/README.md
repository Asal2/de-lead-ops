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
