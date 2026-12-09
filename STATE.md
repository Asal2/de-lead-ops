# DE-Lead runner state

- **Status:** active (reply PAUSE to any [DE-Lead] email to pause)
- **Current project:** nyc311-sla-watch — https://github.com/Asal2/nyc311-sla-watch
- **Milestone:** M3c done and live-verified 2026-12-08 ET (a13f56b, 8e8aaf8): 90-day bootstrap 987,750 rows in 13 slices; incremental green. Only the Pages deploy fails (not enabled).
- **Next action:** M4 investigator (plan → review → build). First real case: the live bad_close_rate warn (31.15). Also fix the dq_check log `level` field. Check the Pages answer first; once enabled, the next scheduled run (06:17 UTC) deploys.

## Open questions
| Asked | Gmail thread | Question | Default if unanswered |
|---|---|---|---|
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
- GitHub Models is retired (2026-07-30); no free LLM API from Actions → investigator is deterministic, Claude runner adds triage comments.
