# Status

**Next action:** M0: push this skeleton, confirm CI green, dispatch `probe.yml` with
`months=2025-09,2025-10,2025-11,2019-10` and record the findings (listing keys, chunk
layout, headers, timestamp format, duplicate ride_ids, GBFS match share → P6 threshold).

| Milestone | State |
|---|---|
| M0 skeleton, lock, CI, probe | built and tested locally 2026-12-12 (staged in de-lead-ops until the repo exists) |
| M1a discover: listing → window → manifest diff → `plan.json` (P35–P44) | built, reviewed (2 rounds) and tested locally 2026-12-12; `tests/unit/test_discover.py`, `tests/integration/test_discover_flow.py` |
| M1b verified download, era mapping, dedupe, staged Parquet, P16 hold | next; era mapping waits on the probe's header/timestamp findings |
