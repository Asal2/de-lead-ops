# DE-Lead runner state

- **Status:** active (reply PAUSE to any [DE-Lead] email to pause)
- **Current project:** nyc311-sla-watch — https://github.com/Asal2/nyc311-sla-watch
- **Milestone:** M1 done locally (commit 185d463, tested); push pending repo creation
- **Next action:** push 185d463, confirm CI green, run `live-smoke` workflow, start M2

## Open questions
| Asked | Gmail thread | Question | Default if unanswered |
|---|---|---|---|
| 2026-11-11 | 1a1c9f297829407c | Create repos nyc311-sla-watch + de-lead-ops; A=private / B=public | A (private; report committed instead of Pages) |

## Decisions from Asal
- 2026-11-11 10:06 UTC: replied ACK from asaldhungana18@gmail.com → email channel verified both ways (runner sends from asalsharma68@gmail.com).

## Projects
| # | Project | State |
|---|---|---|
| 1 | nyc311-sla-watch | in progress |

## Environment facts (verified 2026-11-11)
- Runner workspace reaches GitHub only; pypi and public data APIs are blocked → live data via GitHub Actions.
- Runner cannot create repos (sessions bound to configured repos) or make repos public → ask Asal with https://github.com/new?name=<repo>&visibility=private
- Local Python 3.13 has requests, pydantic, pytest, ruff, mypy, pandas; no duckdb; no package installs.
- GitHub Models is retired (2026-07-30); no free LLM API from Actions → investigator is deterministic, Claude runner adds triage comments.
