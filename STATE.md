# DE-Lead runner state

- **Status:** active (reply PAUSE to any [DE-Lead] email to pause)
- **Current project:** nyc311-sla-watch — https://github.com/Asal2/nyc311-sla-watch
- **Milestone:** M5g done 2026-12-11 14:20 ET (16723ea, D71: job `keepalive` re-enables pipeline.yml every run so the cron survives 60 days without commits; live-verified in run 48850354409; CI green). Criteria 1–5 and 7 met. **Criterion 6: day 2 of 3** (day 1 = 12-10 cron run 48664293316; day 2 = 12-11 dispatch run 48850354409, green, lag 0 h). The 12-11 source refresh landed (watermark 2026-12-11T02:32:47Z) → #5/#6 closed. Open issues: #1 only (28.31 pp).
- **Next action:** each run: check Gmail (Pages 1a25706f36d3da9b). List `actions/runs?event=schedule`; record each run's pipeline/deploy/keepalive/issues result and `pipeline_lag_hours` in STATUS.md. Day 3 = 2026-12-12 (06:17 cron, ~22:30 UTC): needs a green `pipeline` job with lag < 26 h; if none has finished by ~2026-12-13 06:00 UTC, dispatch one. A red `keepalive` job (4xx) is a must-fix. Re-check #1 and close it as the new normal after ~2026-12-16 if flat. When criterion 6 is met: mark complete, plan project 2 under projects/<name>/, email a repo creation link.

## Open questions
| Asked | Gmail thread | Question | Default if unanswered |
|---|---|---|---|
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
| 1 | nyc311-sla-watch | in progress |

## Environment facts (verified 2026-11-11)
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
- 2026-12-09: SODA accepts `date_trunc_ymd(created_date)` + `count(*)` grouped by day over the 90-day window (12 s). SODA_APP_TOKEN still unset (logged `present: false`).
