# DE-Lead runner state

- **Status:** active (reply PAUSE to any [DE-Lead] email to pause)
- **Current project:** citibike-flow (project 2), blocked on repo creation and access (Gmail 1a26ce639692fb78). Project 1 nyc311-sla-watch is **complete** (2026-12-12) and in maintenance.
- **Milestone:** project 1: all 7 criteria met. Criterion 6 day 3 = 12-12 cron run 49032351970 (green, lag 0 h). Fresh clone verified; last pushes a2acd66 (D72) + b4c1d69, CI green. Open issues: #8 (bad_close_rate, ~23 pp, flat; #1 auto-closed 12-16) and #9 (new_complaint_types, DOT "Leaning Bar", rare known type outside D72's 84-day lookback; diagnosed 12-18 in 3808e78, close after the next passing new_complaint_types run). #7 closed after D72 was live-verified (run 49047684258). Project 2: M0 skeleton + M1a discover + M1b stage (current era) + M2a dbt stg/fct/reconciliation + M2b GBFS capture, dim_station_scd2 and station join (criterion 4 on fixtures) + M2c station flow marts (P68–P71, b582fa2) + M2d `status.json` report (P72–P76, dad1982) + M3c-prep inputs fingerprint (P77, 0362450) + M3b-1 publish/manifest-last/rebuild triggers/`trips.yml` (P78–P84, 08bdeee) + M3a `gbfs.yml` + `gbfs-capture.sh` + keepalive (P85–P88, be7d390) + M3b-2 release-asset pruning + GBFS staleness alarm (P89–P90, e06c274) + **M3c-docs** `docs/OPERATIONS.md` runbook, hold row counts, doc-sync test (P91, e8d027f, 2026-12-16) staged and reviewed in projects/citibike-flow/skeleton/ (199 unit + 92 integration from a fresh clone). nyc311 crons 49700308317 + 49732079786 + 49855963896 (12-16) green. bad_close_rate warning now tracked in **#8** (#1 was auto-closed by a closing keyword in the 54fadf3 commit body; next run opened #8); keep #8 open until ~2027-01-06 (650e27e).
- **Next action:** each run: check Gmail for a reply on 1a26ce639692fb78. Maintenance for nyc311: list `actions/runs?event=schedule`, check that the daily cron fired and that `keepalive` + `pipeline` are green, and record it in nyc311 STATUS.md only when something changes. Close #9 once a pipeline run's new_complaint_types passes (read the `check` lines in the pipeline job log). #8 (bad_close_rate, successor of #1): keep open until ~2027-01-06 (closing while it warns makes the next run open a duplicate). Until Asal answers (default C): staged work is done through M3c-docs (README + docs/OPERATIONS.md, e8d027f); nothing substantive is left without the repo, so runs are Gmail + nyc311 maintenance only (no busywork commits). First live steps follow OPERATIONS.md → First run. M3a gbfs.yml is done (P85–P88); its first live run is a dispatch with create_branch=true; suggest Asal adds a `data` ruleset (no delete / no force-push). trips.yml + publish.py are done (P78–P84); BASELINE stays empty until M1c. Probe/M1c must also measure inferred-vs-GBFS station coordinate offsets (P70). M1c legacy mapping waits on the probe. Once the repo exists **and** the task can reach it: copy skeleton/, move DESIGN.md/DECISIONS.md into docs/, verify from a fresh clone, push, CI, then dispatch probe.yml with months=2025-09,2025-10,2025-11,2019-10 and record the findings (they set the P6 threshold).

## Open questions
| Asked | Gmail thread | Question | Default if unanswered |
|---|---|---|---|
| 2026-12-12 | 1a26ce639692fb78 | citibike-flow: A create public repo + add to Claude App + new scheduled task with all 3 repos (rec.) / B private / C hold | C: keep building M1b staged in de-lead-ops |
| 2026-12-09 | 1a259ce709edce9d | Should the runner comment on investigator issues itself? Reply C = yes | Runner diagnoses only in STATUS.md and email |
| 2026-12-08 | 1a25706f36d3da9b | Enable GitHub Pages (Source: GitHub Actions)? A enable (rec.) / B no site. Optional SODA_APP_TOKEN secret | Keep building; deploy job fails daily until enabled |

## Decisions from Asal
- 2026-11-11 12:25 ET (thread 1a1cba2436b31078): chose **B** and made nyc311-sla-watch PUBLIC (verified). Publish the report via GitHub Pages in M3; unlimited free Actions minutes. de-lead-ops stays private. Never commit secrets or personal data to the public repo.
- 2026-11-11 12:11 ET: created both repos (private) and installed the Claude GitHub App → pushes work.
- 2026-11-11 10:06 UTC: replied ACK from asaldhungana18@gmail.com → email channel verified both ways (runner sends from asalsharma68@gmail.com).

## Resolved
- 2026-12-09: schedule question (1a25c2343dbfa964) resolved by itself: first `schedule` event run 48402836327 at 20:53 UTC (cron 06:17 delivered 14 h late). No reply from Asal needed.
- 2026-12-07: push access restored for the scheduled run (no reply from Asal on thread 1a1cbe78c54c8925; access simply worked). Stranded bundles applied and pushed; Asal told no action is needed.

## Projects
| # | Project | State |
|---|---|---|
| 1 | nyc311-sla-watch | **complete** 2026-12-12 (all 7 criteria, fresh clone verified); maintenance |
| 2 | citibike-flow | design v2 reviewed 2026-12-11; M0 skeleton + M1a discover staged + reviewed 2026-12-12; M1b stage + M2a dbt + M2b SCD2 2026-12-13; M2c marts + M2d status.json + M3c-prep fingerprint 2026-12-14; M3b-1 publish + trips.yml + M3a gbfs.yml + M3b-2 pruning/staleness 2026-12-15; M3c-docs runbook 2026-12-16; repo creation asked 2026-12-12 (1a26ce639692fb78) |

## Environment facts (verified 2026-11-11)
- 2026-12-12: pypi works from the workspace (pip, `uv` at /root/.local/bin/uv for hashed locks). dbt-core 1.12.8 + dbt-duckdb 1.11.1 + duckdb 2.0.1 run on Python 3.13. dbt-duckdb holds its DuckDB file open in-process: run `dbt` as a subprocess in tests. `CREATE VIEW ... read_csv(?)` can't take a prepared parameter; use `con.read_csv(...).create_view()`.
- New project repos must be added to the Claude GitHub App (github.com/settings/installations → Claude → Configure) before pushes work.
- GitHub GraphQL is blocked here: `gh workflow run`/`gh run watch` fail; use REST (`gh api repos/.../actions/...`). Downloading Actions artifacts is blocked (blob storage host); print results to job logs / step summary and read logs via REST.
- Runner workspace reaches GitHub only; pypi and public data APIs are blocked → live data via GitHub Actions.
- Runner cannot create repos (sessions bound to configured repos) or make repos public → ask Asal with https://github.com/new?name=<repo>&visibility=private
- 2026-12-07: when GitHub access is present, `gh repo clone` prints a GraphQL 403 but still clones via git; check `gh api repos/<repo> --jq .permissions` to confirm push.
- If push access is missing again: build locally, attach `git bundle` files to the Needs-input thread, one reminder/day (worked Nov 11–Dec 7).
- Local Python 3.13 has requests, pydantic, pytest, ruff, mypy, pandas; no duckdb. 2026-12-09: `make setup` (pip install of the lock) worked from the workspace. Playwright + mmdc available for screenshots/diagram checks.
- 2026-12-08: action repos (actions/*) are outside the session's GitHub scope (403); Pages API path blocked by proxy. Workflow dispatch with inputs via REST works.
- 2026-12-08: SODA serves ≤ 14-day created_date windows in one keyset scan; 45/90 days time out (60s) with 503s. Fixed by 7-day slices (D48): a 90-day bootstrap takes ~9 min, an incremental ~1 min.
- 2026-12-08: pipeline runs now take ~10 min (bootstrap) or ~3 min (incremental); the state snapshot is ~159 MB gz, 5 kept.
- GitHub Models is retired (2026-07-30); no free LLM API from Actions → investigator is deterministic; the runner diagnoses open `dq-investigator` issues in STATUS/email (D57).
- 2026-12-09: pipeline.yml schedules first fired at 20:53 UTC (06:17 cron, 14 h late) after two misses; expect GitHub delays. Pipeline runs also post issues (job `issues`).
- 2026-12-09: a single Bash call is capped at 2 min; poll Actions in separate calls (sleep ≤ 110).
- 2026-12-10: `probe.yml` (workflow_dispatch, input `queries` = JSON list of {$select,$where,$order,$group,$limit}) is the way to ask SODA questions from here. SODA can be inconsistent between page requests for about 1 h after the ~02:30 UTC refresh. The `:id` keyset needs real row ids.
- 2026-12-11: GitHub expressions compare mixed types as numbers: a skipped job's null output == '0' is true. Guard outputs with `!= ''`.
- 2026-12-11: `add_repo` may be missing from the session's tools; the repos are in scope anyway and clone fine. `pip install shellcheck-py actionlint-py` gives local shellcheck/actionlint.
- 2026-12-11: fresh `git clone` + `checkout <sha>` leaves a detached HEAD; push with `git push origin HEAD:main` after an ancestor check.
- 2026-12-10: `gh api` prints the error JSON body on stdout as well as `gh: HTTP <code>` on stderr; scripts must not capture stdout of failed calls. GitHub API 500s happen (issues job 22:42 UTC).
- 2026-12-10: crons arrive 14–15 h late (06:17 cron of 12-10 → 22:37 UTC, 16 h) (the 12:47 cron of 12-09 ran at 03:39 UTC on 12-10). The gate's `SCHEDULE:` env line in the job log tells which cron fired.
- 2026-12-18: probe.yml input values must all be JSON strings (`"$limit":"50"`), else `probe_bad_input`.
- 2026-12-09: SODA accepts `date_trunc_ymd(created_date)` + `count(*)` grouped by day over the 90-day window (12 s). SODA_APP_TOKEN still unset (logged `present: false`).
