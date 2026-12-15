# Status

**Next action:** M0: push this skeleton, confirm CI green, dispatch `probe.yml` with
`months=2025-09,2025-10,2025-11,2019-10` and record the findings (listing keys, chunk
layout, headers, timestamp format, duplicate ride_ids, GBFS match share → P6 threshold).

| Milestone | State |
|---|---|
| M0 skeleton, lock, CI, probe | built and tested locally 2026-12-12 (staged in de-lead-ops until the repo exists) |
| M1a discover: listing → window → manifest diff → `plan.json` (P35–P44) | built, reviewed (2 rounds) and tested locally 2026-12-12; `tests/unit/test_discover.py`, `tests/integration/test_discover_flow.py` |
| M1b stage (current era): verified download, chunk load by name, counted casts, dedupe, staged Parquet, `hold_decision` (P45–P51) | built, reviewed (12 findings, 11 taken + 1 deferred to M2a) and tested locally 2026-12-13; `tests/unit/test_stage_rules.py`, `tests/integration/test_stage_flow.py` |
| M2a dbt `stg_trips` (UTC + DST flags), `stg_stage_report`, `fct_trips` (4 flags), `rpt_reconciliation` + tests (P52–P58) | built, reviewed (9 findings, all taken) and tested locally 2026-12-13; `tests/integration/test_dbt_flow.py` |
| M1c legacy-era mapping (2019 baseline) | waits on the probe's header/timestamp findings |
| M2b `gbfs.py` capture, `stg_gbfs`, `dim_station_scd2` (inferred + gaps-and-islands, retire-after-3, `observed_after`), range join in `fct_trips`, `unmatched_station`, P6 match-share test (P59–P67) | built, reviewed (plan: 10 findings; code: 9, 8 taken + 1 deferred) and tested locally 2026-12-13; criterion 4 on fixtures in `tests/integration/test_scd2_flow.py`, `tests/unit/test_gbfs.py` |
| M2c `mart_station_hourly_flow`, `mart_station_imbalance_monthly` (contract; scale-free 2019 compare via nearest station within 150 m; `era` in stage report v2 gates P6 to current-era months) (P68–P71) | built, reviewed (plan: 10 findings, all taken; code: 10, all taken, #9 as a documented cost) and tested locally 2026-12-14; `tests/integration/test_mart_flow.py` |
| M2d `citibike_flow.report` → `status.json` (full-build dbt verdict, per-month reconciliation checks defined once in `rpt_reconciliation`, station summaries, content checksums; `"unverified"` unless `rpt_build` holds this run's invocation id) + `run.json` (P72–P76) | built, reviewed (plan: 10 findings, all taken; code: 10, all taken) and tested locally 2026-12-14; `tests/unit/test_report.py`, `tests/integration/test_report_flow.py` |
| M3c-prep inputs fingerprint in status.json: stage report v3 per-month `inputs`, `rpt_build` keeps the stage report text + GBFS day digest, `fingerprint.py` (P77) | built, reviewed (7 findings: 6 taken, 1 documented) and tested locally 2026-12-14; `tests/unit/test_fingerprint.py`, `tests/integration/test_report_flow.py` |
| M3b-1 `publish.py` (prepare/finalize/check-base: P16 hold keeps the previous manifest, content-addressed assets reused when unchanged, size + digest verification, compare-and-swap manifest commit), rebuild reasons listing/gbfs/code/force with the bounded GBFS day set, `trips.yml` (P78–P84) | built, reviewed (plan: 10 findings; code: 9; all taken) and tested locally 2026-12-15; `tests/unit/test_publish_rules.py`, `tests/integration/test_publish_flow.py` |
| M3a `gbfs.yml` (cron every 3 h, no-op once captured), `.github/scripts/gbfs-capture.sh` (plumbing commit, fast-forward push with re-read on rejection, partial-feed guard, lost-day red, branch only via `create_branch`), keepalive for gbfs + trips, shellcheck in CI (P85–P88) | built, reviewed (plan: 8 findings, 7 taken + 1 recommended to the owner; code: 9, 8 taken + 1 deferred) and tested locally 2026-12-15 against a local bare remote; `tests/integration/test_gbfs_capture_script.py`, `tests/integration/test_keepalive_script.py`. Live run waits on the repo: first dispatch with `create_branch=true` |
| M3b-2 release-asset pruning (assets no manifest references; 1000-asset cap) + GBFS staleness warning in discover | next |
