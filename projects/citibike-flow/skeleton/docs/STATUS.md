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
| M2b `dim_station_scd2` (trip-file inferred + GBFS gaps-and-islands, retire-after-3) + ASOF join; `unknown_station` extended to unmatched ids | next (fixtures only; GBFS fixture from `tests/fixtures/station_information.json`) |
