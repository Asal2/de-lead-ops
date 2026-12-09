# DE-Lead runner state

- **Status:** active (reply PAUSE to any [DE-Lead] email to pause)
- **Current project:** nyc311-sla-watch — https://github.com/Asal2/nyc311-sla-watch
- **Milestone:** M5a reconcile + retention done and live-verified 2026-12-09 ET (3cf1dd3, 5678f1f; run 48377982058: 90 days compared, 0 deletes). Source refresh resumed; issues #2/#3 closed by runner, #1 (DOB instant closes) open, watch a week. Deploy still fails (Pages not enabled). **Scheduled runs have never fired.**
- **Next action:** M5b (README with setup/run/diagram/example output/refusal runbook, then fresh-checkout verification of all criteria). Each run: check Gmail answers first (schedule question 1a25c2343dbfa964, Pages 1a25706f36d3da9b); check whether a `schedule` event run exists (`actions/runs?event=schedule`); if not, dispatch the pipeline yourself so data stays fresh; read open `dq-investigator` issues and diagnose in STATUS.md + email (no comments unless Asal replies C on 1a259ce709edce9d).

## Open questions
| Asked | Gmail thread | Question | Default if unanswered |
|---|---|---|---|
| 2026-12-09 | 1a25c2343dbfa964 | Schedule never fires: A Asal edits pipeline.yml once in the web UI (rec.) / B wait / C count runner dispatches as scheduled | Runner dispatches the pipeline each session; criterion 6 stays unmet |
| 2026-12-09 | 1a259ce709edce9d | Should the runner comment on investigator issues itself? Reply C = yes | Runner diagnoses only in STATUS.md and email |
| 2026-12-08 | 1a25706f36d3da9b | Enable GitHub Pages (Source: GitHub Actions)? A enable (rec.) / B no site. Optional SODA_APP_TOKEN secret | Keep building; deploy job fails daily until enabled |

## Decisions from Asal
- 2026-11-11 12:25 ET (thread 1a1cba2436b31078): chose **B** and made nyc311-sla-watch PUBLIC (verified). Publish the report via GitHub Pages in M3; unlimited free Actions minutes. de-lead-ops stays private. Never commit secrets or personal data to the public repo.
- 2026-11-11 12:11 ET: created both repos (private) and installed the Claude GitHub App → pushes work.
- 2026-11-11 10:06 UTC: replied ACK from asaldhungana18@gmail.com → email channel verified both ways (runner sends from asalsharma68@gmail.com).

## Resolved
- 2026-12-07: push access restored for the scheduled run (no reply from Asal on thread 1a1cbe78c54c8925; access simply worked). Stranded bundles applied and pushed; Asal told no action is needed.

## Projects
| # | Project | State |
|---|---|---|
| 1 | nyc311-sla-watch | in progress |

## Environment facts (verified 2026-11-11)
- New project repos must be added to the Claude GitHub App (github.com/settings/installations → Claude → Configure) before pushes work.
- GitHub GraphQL is blocked here: `gh workflow run`/`gh run watch` fail; use REST (`gh api repos/.../actions/...`). Downloading Actions artifacts is blocked (blob storage host); print results to job logs / step summary and read logs via REST.
- Runner workspace reaches GitHub only; pypi and public data APIs are blocked → live data via GitHub Actions.
- Runner cannot create repos (sessions bound to configured repos) or make repos public → ask Asal with https://github.com/new?name=<repo>&visibility=private
- 2026-12-07: when GitHub access is present, `gh repo clone` prints a GraphQL 403 but still clones via git; check `gh api repos/<repo> --jq .permissions` to confirm push.
- If push access is missing again: build locally, attach `git bundle` files to the Needs-input thread, one reminder/day (worked Nov 11–Dec 7).
- Local Python 3.13 has requests, pydantic, pytest, ruff, mypy, pandas; no duckdb; no package installs.
- 2026-12-08: action repos (actions/*) are outside the session's GitHub scope (403); Pages API path blocked by proxy. Workflow dispatch with inputs via REST works.
- 2026-12-08: SODA serves ≤ 14-day created_date windows in one keyset scan; 45/90 days time out (60s) with 503s. Fixed by 7-day slices (D48): a 90-day bootstrap takes ~9 min, an incremental ~1 min.
- 2026-12-08: pipeline runs now take ~10 min (bootstrap) or ~3 min (incremental); the state snapshot is ~159 MB gz, 5 kept.
- GitHub Models is retired (2026-07-30); no free LLM API from Actions → investigator is deterministic; the runner diagnoses open `dq-investigator` issues in STATUS/email (D57).
- 2026-12-09: pipeline.yml scheduled runs have NEVER fired (0 `schedule` events; 06:17 and 12:47 UTC both missed). Suspected cause: workflow only ever pushed via the Claude GitHub App. Pipeline runs also post issues (job `issues`).
- 2026-12-09: a single Bash call is capped at 2 min; poll Actions in separate calls (sleep ≤ 110).
- 2026-12-09: SODA accepts `date_trunc_ymd(created_date)` + `count(*)` grouped by day over the 90-day window (12 s). SODA_APP_TOKEN still unset (logged `present: false`).
