# DE-Lead runner state

- **Status:** active (reply PAUSE to any [DE-Lead] email to pause)
- **Current project:** nyc311-sla-watch — https://github.com/Asal2/nyc311-sla-watch
- **Milestone:** M1 done and live-verified (ad2d964); M2a (92bce12) + M2b (f16e8d2) built locally, NOT pushed (no push access since Nov 11); latest bundle in Gmail thread 1a1cbe78c54c8925 (2026-11-20 19:37 ET run)
- **Next action:** once push works: apply the newest nyc311-sla-watch bundle from thread 1a1cbe78c54c8925 (head f16e8d2), verify from a fresh clone, push, watch CI; then M2c DQ suite (`check`). Until then: keep building locally on top of the newest bundle

## Open questions
| Asked | Gmail thread | Question | Default if unanswered |
|---|---|---|---|
| 2026-11-11 | 1a1cbe78c54c8925 | Give the scheduled tasks push access to both repos (new chat on claude.ai) | keep building locally, bundle by email, 1 reminder/day |

## Decisions from Asal
- 2026-11-11 12:25 ET (thread 1a1cba2436b31078): chose **B** and made nyc311-sla-watch PUBLIC (verified). Publish the report via GitHub Pages in M3; unlimited free Actions minutes. de-lead-ops stays private. Never commit secrets or personal data to the public repo.
- 2026-11-11 12:11 ET: created both repos (private) and installed the Claude GitHub App → pushes work.
- 2026-11-11 10:06 UTC: replied ACK from asaldhungana18@gmail.com → email channel verified both ways (runner sends from asalsharma68@gmail.com).

## Projects
| # | Project | State |
|---|---|---|
| 1 | nyc311-sla-watch | in progress |

## Environment facts (verified 2026-11-11)
- New project repos must be added to the Claude GitHub App (github.com/settings/installations → Claude → Configure) before pushes work.
- GitHub GraphQL is blocked here: `gh workflow run`/`gh run watch` fail; use REST (`gh api repos/.../actions/...`). Downloading Actions artifacts is blocked (blob storage host); print results to job logs / step summary and read logs via REST.
- Runner workspace reaches GitHub only; pypi and public data APIs are blocked → live data via GitHub Actions.
- Runner cannot create repos (sessions bound to configured repos) or make repos public → ask Asal with https://github.com/new?name=<repo>&visibility=private
- Local Python 3.13 has requests, pydantic, pytest, ruff, mypy, pandas; no duckdb; no package installs.
- GitHub Models is retired (2026-07-30); no free LLM API from Actions → investigator is deterministic, Claude runner adds triage comments.
