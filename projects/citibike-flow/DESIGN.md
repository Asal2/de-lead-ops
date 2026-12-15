# Project 2: citibike-flow (design v2)

v1 (2026-12-11 19:45 ET) was reviewed by two independent agents (reliability; complexity
and cost). Every point is recorded in [DECISIONS.md](DECISIONS.md) as P1–P29. This is
v2. The repo does not exist yet; it will be created after project 1 (nyc311-sla-watch)
meets criterion 6, and then this folder moves to `docs/`.

## Portfolio angle

| Skill | Project 1 (nyc311-sla-watch) | Project 2 (citibike-flow) |
|---|---|---|
| Ingestion | paginated REST API, row upserts | monthly zip/CSV **files**, listing diff, verified downloads |
| Storage | SQLite snapshot in release assets | **stateless rebuild** from a durable public source; only irreplaceable data kept (P1, P2) |
| Transform | hand-written SQL in Python | **dbt-core + dbt-duckdb** over **Parquet**, tests, contract, docs |
| History | soft deletes | **SCD type 2** station dimension, rebuilt from daily GBFS files + trip-file inference (P4, P5) |
| Schema | one stable schema | **drift**: legacy (≤ 2021-01) and current eras, header variants, yearly zip bundles (P9, P15, P21) |

## 1. Problem and users

*"Which Citi Bike stations empty out or fill up at which hours, and is it getting worse
than last year?"*

- **Riders and local reporters:** a monthly table of the most imbalanced stations (net
  departures by local hour, weekday vs weekend), compared with the same month in 2019.
- **Analysts:** documented per-month `fct_trips` Parquet, with each trip joined to the
  station version valid at `started_at` (start and end station), and
  `start_/end_attr_source` saying how that version is known (P64).

## 2. Sources (confirmed by the M0 probe before any code depends on them)

1. Trip files in the public bucket `https://s3.amazonaws.com/tripdata/` (paged XML
   listing). Monthly `YYYYMM-citibike-tripdata*.zip`, which may hold several chunk CSVs.
   Older months are bundled into yearly zips. The current schema dates from 2021-02
   (`ride_id, rideable_type, started_at, ended_at, start_station_name,
   start_station_id, …, member_casual`); the legacy schema is
   (`tripduration, starttime, …, usertype, birth year, gender`).
2. GBFS `station_information` (2.3): `station_id` (UUID), `short_name` (= trip station
   id), name, lat, lon, capacity, plus `last_updated`. This file may redirect to a Lyft host.

The probe (`probe.yml`, workflow_dispatch) prints the following to the job log: the
listing for the window, one month's zip entries, headers, row counts, `ride_id`
duplicates, the timestamp format, and the share of trip station ids that match GBFS
`short_name` (P6 threshold).

## 3. Architecture

```
gbfs.yml  (cron every 3 h, no-op once today's file exists, P85; partial-feed guard P86;
           keepalive for gbfs + trips; branch created only by dispatch, P88)
  fetch station_information → normalize (P8) → gbfs/dt=<NY date>.csv.gz → commit to `data` branch

trips.yml (daily cron; no-op unless listing, bounded GBFS day set or code changed, P78/P79;
           workflow_dispatch with first_run / release_holds / force; main only, P83)
  discover: paged S3 listing → diff vs data:manifest.json → new / unchanged / revised / vanished
            + GBFS days up to window end + 3 observed days (P78) + code version → reasons
  if changed: for each month in window (+ 2019 baseline month), one at a time:
      download → byte count vs listing, zip CRC, chunk CSVs (P10) → DuckDB read as VARCHAR,
      TRY_CAST with counted failures, era mapping (P15) → dedupe ride_id (P12)
      → staged/month=YYYY-MM.parquet → delete zip
  dbt build (DuckDB, memory_limit 4GB, threads 2; P14):
      stg_trips (views over staged Parquet), stg_gbfs (all dt= files from `data`)
      dim_station_scd2: trip-file inferred versions + GBFS gaps-and-islands (P4, P5, P7)
      fct_trips: range join on (short_name, started_at) (P63), 4 quality flags (P25)
      mart_station_hourly_flow, mart_station_imbalance_monthly (+ baseline compare)
      tests: generic + singular reconciliation (P12) + matched-share (P6); contract on mart
  publish: hold check (P80) → content-addressed assets (fct per month, marts, status, run;
      unchanged ones reused, P81) → release `outputs` → size + digest check
      → compare-and-swap commit of manifest.json (window, sources, rows, checksums, inputs,
      code + versions, assets) to `data` LAST (P3, P83)
  report: `citibike_flow.report` → status.json (dbt verdict for one full build, per-month
      reconciliation checks from rpt_reconciliation, top stations, content checksums,
      inputs fingerprint; written even on red runs, P72–P77) + run.json; index.html + CSV + dbt docs into the
      same release (Pages = COULD, P24)
```

- **Idempotency:** outputs are a pure function of (source bytes, GBFS files, code). A
  rerun on an unchanged listing is a no-op. A forced rebuild gives identical content
  checksums (P11).
- **Revisions:** a changed size or Last-Modified rebuilds. A drop of more than 5 % in a
  month's rows is held for manual dispatch (P16).
- **Time:** trip times are NY local. UTC is derived. DST hours are flagged. `dt` is the
  NY date (P13).
- **Concurrency:** each workflow has its own group with `cancel-in-progress: false` (P84).
  Pushes to `data` rebase and retry on a non-fast-forward. `data` is never force-pushed.
- **Secrets:** none beyond `GITHUB_TOKEN` (contents: write only in the publish job).
- **Logging:** JSON lines with `run_id`, `step`, rows, bytes, seconds. dbt
  `run_results.json` is published with the outputs (P26).
- **AI:** none (P29).

## 4. Stack

Python 3.13, stdlib `urllib` (P19), DuckDB (pinned), dbt-core + dbt-duckdb (minimal,
P18); pytest, ruff, mypy, shellcheck/actionlint; `requirements-dev.lock` with hashes;
Makefile `setup lint typecheck test-unit test-integration demo`; CI on push. All
local tests use small fixtures (thousands of rows), and the dev workspace never
downloads a real month.

## 5. Window

Acceptance runs on 3 complete months plus the 2019 baseline month. 12 months follows,
after the measured peak disk, RAM and runtime fit (P20, P21). The manifest stores
`window_start`, `window_end` and `as_of`.

## 6. Milestones (each 1–2 sessions)

- **M0** Repo skeleton, lock (dbt on 3.13 confirmed, lock size noted), CI green, `probe.yml` run and findings recorded.
- **M1** discover + manifest diff (fake listing), verified download, era mapping, dedupe, staged Parquet; integration tests for replay, revision, row-loss hold, corrupt zip.
- **M2a** dbt staging + `fct_trips` + flags + reconciliation tests on fixtures.
- **M2b** `dim_station_scd2` (inferred + GBFS, retire-after-3, gap window) + station join (range join, P63).
- **M2c** `mart_station_hourly_flow` + `mart_station_imbalance_monthly` (contract, scale-free 2019 compare via nearest station, P68–P71).
- **M2d** `status.json` + report data layer on fixtures (P72–P76).
- **M3c-prep** inputs fingerprint (stage refs + GBFS day digest) in status.json (P77).
- **M3b-1** publish (hold, content-addressed assets, verify, manifest last), rebuild triggers, `trips.yml` on fixtures (P78–P84).
- **M3a** `gbfs.yml` + `data` branch + keepalive, live.
- **M3b** `trips.yml` live on 3 months + baseline; M3b-2 asset pruning.
- **M3c** report + `status.json` + dbt docs; Pages behind the guard if enabled.
- **M4** README, diagram, offline `make demo`, fresh-checkout verification, 12-month window.

## 7. Completion criteria

1. Fresh clone: `make setup && make test` passes with no network.
2. Fixture month: exact rows. Re-ingesting it gives the same count and checksum. A
   revised file replaces the month without duplicates. A row-loss revision is held. A
   corrupt or truncated zip fails before any upload or manifest change.
3. Both schema eras and a multi-chunk month map to one contract (fixtures).
4. SCD2 fixtures: a capacity change gives two versions; a gap day widens
   `observed_after` without a version; absent → present → absent with a gap retires
   only after 3 observed days; a trip before the first GBFS day joins a
   `trip_file_inferred` version; a DST fall-back trip is flagged, not dropped.
5. Live: dbt tests + both reconciliation equations pass for the window. `status.json`
   carries per-month numbers, so this is checked by a machine.
6. Live: GBFS files for 3 consecutive NY dates. A scheduled trips run no-ops on an
   unchanged manifest, and a dispatched run with a forced rebuild yields identical
   checksums.
7. Restore test: a fresh runner rebuilds outputs from S3 + the `data` branch alone.
   CI is green and the README is verified from a fresh checkout.
