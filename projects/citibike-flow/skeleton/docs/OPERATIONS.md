# Operations

How citibike-flow runs on GitHub Actions, how to start it the first time, and what to do
when a run goes red. Design reasons are in [DESIGN.md](DESIGN.md) and
[DECISIONS.md](DECISIONS.md) (the `P<n>` numbers below). Everything runs on free GitHub
Actions minutes in a public repo; there are no secrets.

## Where things live

| What | Where | Written by |
|---|---|---|
| Code | `main` | people (PRs) |
| GBFS day files `gbfs/dt=YYYY-MM-DD.csv.gz`: the only state that can't be re-fetched (P2) | `data` branch, append-only | `gbfs.yml` |
| `manifest.json`: which outputs are current, their sources, row counts, checksums and holds (P3) | `data` branch | `trips.yml`, last step of a publish |
| Output assets: per-month `fct_trips` Parquet, both marts as CSV, `status-*.json`, `run-*.json` | release `outputs` | `trips.yml` only |

Read outputs **only through `manifest.json`**: `outputs.assets` maps each asset name to
its size and checksum. Asset names are content-addressed and never reused with other
content (P81). The previous manifest's assets stay one generation longer (P89), so a
reader that gets a 404 re-reads `manifest.json`.

## Workflows

| Workflow | Trigger (UTC) | Does |
|---|---|---|
| `ci.yml` | push to `main`, every PR | ruff, mypy, unit + integration tests on fixtures, shellcheck, actionlint |
| `gbfs.yml` | cron `23 */3 * * *`, dispatch | captures today's (New York date) GBFS `station_information` once; later runs that day are ~15 s no-ops. Job `keepalive` re-enables `gbfs.yml` and `trips.yml` (P85). |
| `trips.yml` | cron `41 9 * * *`, dispatch | discover → (only if something changed) stage → dbt build → report → publish → manifest commit → prune. Job `keepalive` re-enables `gbfs.yml` (P90). |
| `probe.yml` | dispatch only | read-only look at the live sources: listing, one month's zip, GBFS match share. Results go to the job log and step summary. |

Scheduled runs on this account arrive up to ~17 h late, so `gbfs.yml` runs every 3 h and
`trips.yml` runs daily although the bucket updates monthly. Both run only on the default
branch; a dispatch from another branch does nothing (P83). They use separate concurrency
groups and push to disjoint paths of `data` (P84).

### Dispatch inputs

| Workflow | Input | Default | Use it when |
|---|---|---|---|
| `gbfs.yml` | `create_branch` | false | the very first run only: it creates `data` (P88). Never use it to recover a lost branch. |
| `gbfs.yml` | `min_ratio_pct` | 80 | a confirmed real drop in stations was refused (P86). Integer 1–79 for one dispatch. |
| `trips.yml` | `first_run` | false | the first trips run: allows a missing `manifest.json` (P39) |
| `trips.yml` | `release_holds` | false | the held months were reviewed and their smaller files are right. It releases **every** held month (P43). |
| `trips.yml` | `force` | false | rebuild with no change. It proves criterion 6 when it compares (see First run, step 6; P82). |
| `probe.yml` | `months` | required | comma list of `YYYY-MM`, e.g. `2025-09,2025-10,2025-11,2019-10` |
| `probe.yml` | `inspect` | newest month with a monthly file | the month whose first zip to download and inspect |

Dispatch from the Actions tab (Run workflow), or `gh workflow run trips.yml -f force=true`
(REST: `POST repos/<owner>/<repo>/actions/workflows/trips.yml/dispatches` with
`ref=main` and `inputs[force]=true`).

## First run

1. Push `main` and wait for `ci.yml` to go green.
2. Dispatch `probe.yml` with `months=2025-09,2025-10,2025-11,2019-10`. Record the findings
   in `docs/STATUS.md`. They set the P6 match-share threshold
   (`min_station_match_share` in `dbt/dbt_project.yml`, 0.95 until then).
3. Dispatch `gbfs.yml` with `create_branch=true`. Check that `data` now has
   `gbfs/dt=<today in New York>.csv.gz`. Trips needs at least one day file (discover
   exits 1 without one).
4. Recommended: add a ruleset on `data` (Settings → Rules → Rulesets, target branch
   `data`, block deletion and force pushes, no bypass). The workflows only push
   fast-forward, so nothing changes for them; it protects the GBFS history.
5. Dispatch `trips.yml` with `first_run=true`. It builds the window, uploads to the
   `outputs` release (created on first use) and commits `manifest.json` to `data`.
6. Dispatch `trips.yml` with `force=true` **on the same New York day, before the next GBFS
   day is captured**. The determinism check runs only when `reasons` is exactly
   `["force"]` and the inputs fingerprint, code version and tool versions all equal the
   manifest's. The step summary must show `identical=True`. `identical=None` means
   it did not compare; the `::notice::` says why.
7. The crons then run by themselves. The first ~3 trips runs rebuild with reason `gbfs`
   while the set of GBFS days the build reads settles (P78). After that, a day with no
   change in the listing, those GBFS days or the code is a no-op trips run.

## Reading a run

- **Step summary:** discover writes one JSON line (`rebuild`, `reasons` among `listing`,
  `gbfs`, `code`, `force`, per-month `counts`, `blocked`, `errors`, GBFS days). Report
  writes `{ok, checksums}`. A hold writes `{held_rows}`.
- **Logs:** Python steps log JSON lines on stderr (`step`, counts, durations). Many
  problems are also `::error::` / `::warning::` annotations. If a red step has none, read
  its log: some failures (bad manifest, listing errors) end in a traceback.
- **`status.json`** (in the release, named in the manifest): the build verdict: `ok`, the
  dbt result, per-month reconciliation checks, station match counts, the top 10
  imbalanced stations, content checksums and the inputs `fingerprint` (P72–P77).
- **A red trips run repeats daily.** Nothing new is committed, so each cron rebuilds the
  same plan (a few GB of downloads) and fails again until it is fixed. While any month is
  held or vanished, nothing is published at all: new months wait too.

## gbfs.yml went red

`gbfs-capture.sh` exits 0 when it captured (or today was already captured) and 4 when it
captured but yesterday is missing. Any other code is an error and nothing was pushed: 1
from its own checks, or the failing command's code (curl 6/22/28, git 128).

| Symptom | Meaning | Do |
|---|---|---|
| `feed has N stations (< MIN_STATIONS=1000)` | partial feed (P86) | nothing: the next cron (≤ 3 h) retries. A real network under 1000 stations needs a code change; the floor is not an input. |
| `feed has N stations, under 80% of …` | under `min_ratio_pct` of the newest captured day (P86) | wait for a retry. If it persists and the drop is real, dispatch with a lower `min_ratio_pct`. |
| curl or git error, or a push that kept failing | network or GitHub trouble | nothing; the next cron retries. Red for a whole New York day means that day is lost. |
| `branch data does not exist on origin; …` | `data` is gone | **Don't** dispatch `create_branch=true`: that starts a new, empty history (P88). Restore the branch from its last commit: the full SHA is in the last green gbfs log (`captured dt=… commit <sha>`); `gh api repos/<owner>/<repo>/git/refs -f ref=refs/heads/data -f sha=<sha>`. |
| exit 4, `dt=… is missing from data` | today was captured, yesterday never was (P87) | nothing to fix. The day can't be fetched again; that station interval stays open over the gap (P7, P61). Note it in `docs/STATUS.md`. |
| `keepalive` red | the enable call got a permanent 4xx (transient errors only warn) | a re-run won't help. Check the job's `actions: write` permission, the repo's Actions settings and the workflow file name; re-enable by hand with `gh workflow enable <file>`. |

## trips.yml went red

Look at the **first** red step: later steps can fail because of it (the report step runs
even after a failed stage and then exits 2).

| Red step / message | Meaning | Do |
|---|---|---|
| Data branch worktree | `data` is missing or unreachable | see the `branch data does not exist` row above; dispatch nothing here. |
| Discover exit 1 | an error, never a rebuild: listing or HTTP failure, `no source file for YYYY-MM`, mixed naming family or chunk gap (P38), empty listing (P37), `no GBFS day file …` (run gbfs first), a bad manifest, or no manifest without `first_run` (P39) | read the annotation or the log. A missing `manifest.json` after the first run means the branch was recreated or never got one: check `data`'s history before you dispatch `first_run=true`. |
| Fail a held run after its manifest commit (exit 3), `staged rows A -> B (…%, more than -5 %)` | a revised file lost more than 5 % of a month's staged rows (P16, P80). The previous manifest stays, with the refused listing as `held`. From the next day discover exits 3. | Compare `held_rows` (step summary) with what you expect. Before releasing, check that the month's listing still equals `months[m].held` in `manifest.json`: a re-upload after your review would be published with no 5 % check. Then dispatch `release_holds=true`. Otherwise leave it red until the source is fixed. `probe.yml` row counts are raw CSV rows of the first zip only, not staged rows. |
| Discover exit 3, `vanished` | a published month has no source in the listing (P37); its outputs stay | probe the month. A month that moved into a yearly bundle reads as `changed`, not `vanished`. The block lifts by itself once the month leaves the window (it then reads as `dropped`), so it lasts at most `WINDOW_MONTHS`. |
| Stage exit 1 | short download, bad CRC, nested zip, unknown or legacy header, blank or unparseable timestamps | short download / CRC: re-run. Header, nested zip or timestamps: the source changed shape. Probe the month; it needs a code change. |
| dbt build red, report exit 1 | a model or data test failed: reconciliation, match share under `min_station_match_share` (P6), trips not conserved in the marts, overlapping station versions | the annotations and `status.json` name the month and check; nothing was published. `assert_gbfs_day_complete` and `assert_no_cross_month_rides` only warn. |
| Publish prepare exit 1, determinism | a `force` run that compared gave other checksums (criterion 6) | a real bug; nothing was published. Compare the report step's `checksums` line with `outputs.checksums` in `manifest.json`. |
| Commit step: `main moved on` | `main` got a commit after this run started (P83) | don't re-run (same SHA, same refusal). A scheduled run needs nothing; re-dispatch a dispatch (its inputs aren't carried over). |
| Commit step: `data:manifest.json changed since prepare` or push failed 3 times | another writer moved the manifest | dispatch again (with the same inputs if it was a dispatch). |
| Prune red | the remote manifest wasn't this run's, the asset list failed, or a delete failed | outputs are already published. The next rebuild prunes again. More than 100 assets left warns; GitHub caps a release at 1000 (P89). |
| Last step exit 5, `GBFS capture stale` | the newest GBFS day is more than 2 New York days old (P90). It never blocks publishing. | check `gbfs.yml`: disabled, failing, or not starting at all? |
| `keepalive` red | as for gbfs.yml | as for gbfs.yml. |

A red run never replaces good outputs: `manifest.json` is committed last and only after
every asset it lists has been verified (P3, P81).

## Local commands

```bash
make setup          # hashed lock + the package (Python 3.13)
make check          # lint, typecheck, unit + integration tests on fixtures; no network
make lock           # regenerate requirements-dev.lock (needs uv)
```

The dev workspace never downloads real data; live data only flows through the workflows
above. Each module also runs on its own (`python -m citibike_flow.<module> --help`); see
`README.md`.
