# citibike-flow

Station flow and imbalance marts for Citi Bike NYC, built from the public monthly trip
files and a daily GBFS station snapshot, with a slowly changing station dimension
(SCD2). Python 3.13, DuckDB, dbt-core + dbt-duckdb, GitHub Actions. Design and decision
record: `docs/DESIGN.md`, `docs/DECISIONS.md`.

**Status: M3b-2** (built and tested on fixtures; the first live runs wait on the repo).
Discover, stage, the dbt models and marts, the SCD2 station dimension, `status.json`,
publish with a manifest committed last, the GBFS capture workflow and release-asset
pruning are in place. See `docs/STATUS.md`. **Running it, first-run order and what to do
when a run goes red: [`docs/OPERATIONS.md`](docs/OPERATIONS.md).**

## Quick start

```bash
make setup          # pip install --require-hashes -r requirements-dev.lock, then the package
make check          # ruff, mypy --strict, unit + integration tests (fixtures, no network)
```

The integration tests run the real flow on fixtures: a multi-chunk month zip is
inspected (CRC, macOS junk skipped), a CSV is staged to Parquet and built with
`dbt build` (models and tests), the build is repeated and must give the same content
checksum, and a duplicate `ride_id` or a stage report that disagrees with the staged
Parquet must fail the build.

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

## GBFS capture (M2b; scheduled in M3a)

`python -m citibike_flow.gbfs --input station_information.json --out-dir gbfs` writes
`gbfs/dt=<New York date of the fetch>.csv.gz`: normalized (names trimmed, lat/lon 5 dp,
capacity int), sorted, byte-reproducible. The first capture of a date wins. One bad
station never loses the day: bad fields are written blank and counted. See P59–P60.

`gbfs.yml` runs every 3 h and calls `.github/scripts/gbfs-capture.sh`: if the `data` branch
already has today's file it does nothing; otherwise it fetches the feed (https only),
refuses a partial feed (< 1000 stations or < 80 % of the newest day), commits the file on
the branch tip without a worktree and pushes fast-forward only, re-reading the branch on a
rejected push. A missing previous day turns the run red. The first run is a dispatch with
`create_branch=true`; a lower `min_ratio_pct` accepts a real drop. See P85–P88.

## Transform (M2a–M2c)

`DBT_TARGET_PATH=… CBF_STAGED_TRIPS='staged/month=*/trips.parquet'
CBF_STAGE_REPORT=stage_report.json CBF_GBFS='gbfs/dt=*.csv.gz' dbt build --project-dir dbt
--profiles-dir dbt` builds:

- `stg_gbfs` (view): one row per observed date and station. A date without a file is a
  gap, not an absence.
- `dim_station_scd2` (table): station versions rebuilt every run. From the first GBFS day:
  gaps-and-islands over observed days; a station missing 3 observed days is retired from
  the first of them; capacity/name/location changes open versions with an
  `observed_after` uncertainty window. Before it: `trip_file_inferred` versions per month
  from the trip files (capacity unknown). See P61–P62.

- `stg_trips` (view): staged trips with `started_at_utc`/`ended_at_utc` and DST flags
  (`dst_gap`, `dst_ambiguous`). Times in the files are New York local.
- `fct_trips` (table): every staged trip, with `duration_s`, the start/end station
  version valid at `started_at` (`*_station_key`, `*_attr_source`), four quality flags
  (`bad_duration`, `short_same_station`, `unknown_station` = no id or
  `unmatched_station`, `out_of_month`) and `is_clean`.
- `rpt_reconciliation` (table): one row per month, with one boolean column per check
  (`rows_accounted`: `file_rows = staged_rows + null_ride_id + exact_duplicates +
  conflict_duplicates`; `dbt_reads_stage`: dbt read and joined exactly the rows `stage`
  wrote; `out_of_month_carried`; `has_mart_rows`) and `month_ok`.
  `assert_reconciliation` fails the build on any month that is not `month_ok`. `assert_station_match_share`
  fails a month where less than `min_station_match_share` of trip station ids are GBFS
  short_names (P6/P65). Legacy-era months (the 2019 baseline) are reported, not gated (P71).
- `mart_station_hourly_flow` (table): clean departures, arrivals and net departures per
  month, station, weekday/weekend and local hour, plus `avg_net_per_day`.
- `mart_station_imbalance_monthly` (table, contract enforced): per month and station,
  net flow, `imbalance_ratio`, weekday 07–09 h / 16–18 h peak ratios, `imbalance_rank`,
  and the compare with the same month of 2019 through the nearest 2019 station within
  150 m (`baseline_*`, `*_change`, `baseline_match_status`). Positive = the station
  empties out. `assert_mart_conserves_trips` checks that both marts hold every clean trip
  once as a departure and once as an arrival.

See DECISIONS P52–P58, P59–P67, P68–P71.

## Status (M2d)

`python -m citibike_flow.report --warehouse warehouse.duckdb --target-dir "$DBT_TARGET_PATH"
--out-dir out --expected-months 2019-11,2025-09,2025-10,2025-11` writes:

- `status.json`: the machine-checked verdict of the build (criterion 5). It holds the dbt
  result (valid only for one full `dbt build` with the project's own vars), each month's
  counts and checks copied from `rpt_reconciliation`, per-month station match counts and
  the top 10 imbalanced stations, and content checksums of `fct_trips` and both marts.
  It has no timestamps, so a rebuild on the same inputs gives the same bytes
  (criterion 6). Warehouse sections read `"unverified"` unless this build wrote the
  warehouse (`rpt_build` holds the run's dbt invocation id). `inputs` holds each month's
  source refs (key, size, Last-Modified) and a digest of every GBFS day the build read,
  plus their SHA-256 `fingerprint`: with the same code, the same fingerprint must give
  the same checksums (P77).
- `run.json`: the dbt invocation id and version and the GitHub run id.

Exit codes: 0 means ok. 1 means the files were written but a check failed; each problem
is printed as an `::error::` line. 2 means nothing was written (dbt's run files are
missing, the window is empty, or the report hit an unexpected error). See P72–P77.

## Daily trips workflow and publish (M3b-1)

`.github/workflows/trips.yml` runs daily (and on dispatch, default branch only):

1. `discover` decides whether to rebuild and says why (`reasons`): the S3 listing changed,
   the GBFS days the build reads changed (every day up to the window end plus the next 3
   captured days, so the set stops growing; P78), the code version changed, or `force`.
   An unchanged run is a no-op.
2. `stage` → `dbt build` on a fresh warehouse → `report` (status.json, also on a red build).
3. `python -m citibike_flow.publish prepare` refuses an unverified build. A month whose
   staged rows dropped more than 5 % is held: the previous manifest is kept, the refused
   listing is recorded as `held`, nothing is uploaded and the run goes red until a dispatch
   with `release_holds`. Otherwise it exports one `fct_trips` Parquet per month, both
   marts as CSV, status.json and a run file under content-addressed names; outputs whose
   content is unchanged reuse the asset already published. A forced rebuild on the same
   inputs and code must reproduce every checksum (criterion 6).
4. The new assets go to the `outputs` release (never overwritten); `publish finalize`
   checks each listed asset's size and SHA-256 digest in the release; `publish check-base`
   makes the commit of `manifest.json` to the `data` branch a compare-and-swap, and it is
   the last step (P3). See P78–P84.

## Pruning and GBFS staleness (M3b-2)

After the manifest commit, `publish prune` deletes the `outputs` release assets that
neither the committed manifest nor the one it replaced lists (GitHub caps a release at
1000 assets). It deletes nothing unless the re-read `data:manifest.json` is exactly this
run's. A GBFS day file more than 2 New York days old turns the trips run red after
publishing, so a `gbfs.yml` that stopped running shows up. Each workflow's `keepalive`
job re-enables the other's cron. See P89–P90 and `docs/OPERATIONS.md`.
