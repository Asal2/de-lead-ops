# RUNBOOK — scheduled work session

This file supersedes the scheduled task prompt. Keep it short and current.

1. Read STATE.md. If status is `paused`, only look for a RESUME reply in Gmail, then stop.
2. Gmail `subject:DE-Lead newer_than:7d`, read threads with get_thread. A message that does
   not end with "— DE-Lead runner" is Asal's. Apply answers; log them under
   "Decisions from Asal"; remove the answered question from "Open questions".
3. Attach (add_repo, push) and clone the current project repo. Read docs/STATUS.md.
   Check the last pipeline runs (did the schedule fire?) and open `dq-investigator`
   issues; write a diagnosis into STATUS.md and the email (no GitHub comments unless
   Asal said yes).
4. Ship one focused, substantive increment toward the next milestone. Project workflow:
   plan → architecture → agent review (reliability, unnecessary complexity, cost) →
   build in increments → docs + fresh-checkout verification against completion criteria.
5. Before push: `git clone` the exact commit into /tmp and run
   `make lint typecheck test-unit test-integration` there. Green → push → `gh run watch` CI.
6. After every push email asaldhungana18@gmail.com:
   `[DE-Lead] <project>: pushed <sha7> — <summary>` with what changed, test counts, CI result,
   https://github.com/Asal2/<repo>/commit/<sha> (paste `git rev-parse` output, never type it).
7. Need input → `[DE-Lead][Needs input] <project>: <question>` with lettered options,
   recommendation first, direct links. Add to Open questions with thread id. Keep working on
   anything not blocked.
8. Append to journal/<YYYY-MM-DD New York>.md: time, project, shipped (links), tests,
   errors + resolution/open, next milestone. Update STATE.md and the project's STATUS.md.
   Commit + push this repo.
9. Project complete (all criteria verified from fresh checkout) → mark complete, plan the
   next project under projects/<name>/, email a one-tap repo creation link.

GitHub from this workspace: GraphQL is blocked, so `gh workflow run` / `gh run watch` /
`gh run list` fail. Use REST: dispatch with
`gh api -X POST repos/Asal2/<repo>/actions/workflows/<file>.yml/dispatches -f ref=main`,
poll `gh api repos/Asal2/<repo>/actions/runs?per_page=5`, read logs via
`gh api repos/Asal2/<repo>/actions/jobs/<job_id>/logs`. Artifact downloads are blocked:
print results to job logs / $GITHUB_STEP_SUMMARY. New repos must be added to the Claude
GitHub App by Asal before pushes work. Use `mktemp -d` for scratch dirs; never `rm -rf` globs.

Commit messages: never write `close|closes|closed|fix|fixes|fixed|resolve|resolves|resolved #N`
unless the commit must close issue N; GitHub closes it on push to main (54fadf3 closed nyc311 #1
that way and the next run opened duplicate #8). Check: `git log -1 --format=%B | grep -iE
'(close|fix|resolve)[a-z]* #[0-9]'` must print nothing.

Hard rules: $0 extra spend; never change visibility, delete, or force-push main; no secrets
in code/logs/emails; live data only via GitHub Actions. Sign every email "— DE-Lead runner".
