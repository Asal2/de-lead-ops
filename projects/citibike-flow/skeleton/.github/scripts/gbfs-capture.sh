#!/usr/bin/env bash
# Daily GBFS capture to the append-only `data` branch (M3a; P2, P17, P60, P85–P88).
#
# 1. dt = today's New York date. If `data` already has gbfs/dt=<dt>.csv.gz → no-op
#    (every later cron of the day lands here without fetching the feed).
# 2. Fetch station_information (https only, also after the Lyft redirect), normalize it
#    with `citibike_flow.gbfs` (deterministic bytes, P11).
# 3. Refuse a partial feed: fewer stations than MIN_STATIONS, or under MIN_RATIO of the
#    newest captured day → exit 1 without committing, so the next cron retries (P86).
# 4. Commit with plumbing (no worktree; the main checkout is untouched) on the fetched
#    tip and push fast-forward only. A rejected push re-reads the remote: another run may
#    have captured the day (done) or moved the branch (rebuild on the new tip). Never
#    --force (P2).
# 5. After the push, fail red if yesterday is missing (a lost day must not look like a
#    green week, P87).
#
# A missing branch is created only with CREATE_BRANCH=true (workflow_dispatch input):
# a deleted `data` branch must not silently restart history (P88).
#
# MIN_RATIO_PCT can be lowered for one dispatch (input min_ratio_pct) when a drop is real.
#
# Exit codes: 0 captured or already captured; 4 captured, but the previous NY day is
# missing; anything else is an error and nothing was pushed (1 from the checks here, or
# the failing command's own code under `set -e`: curl 6/22/28, git 128).
set -euo pipefail

GBFS_URL=${GBFS_URL:-https://gbfs.citibikenyc.com/gbfs/en/station_information.json}
REMOTE=${REMOTE:-origin}
BRANCH=${BRANCH:-data}
PY=${PY:-python3}
CREATE_BRANCH=${CREATE_BRANCH:-false}
PUSH_ATTEMPTS=${PUSH_ATTEMPTS:-3}
PUSH_BACKOFF_S=${PUSH_BACKOFF_S:-10}
MIN_STATIONS=${MIN_STATIONS:-1000}
MIN_RATIO_PCT=${MIN_RATIO_PCT:-80}
CURL_PROTO=${CURL_PROTO:-=https}
SUMMARY=${GITHUB_STEP_SUMMARY:-/dev/null}
BOT_NAME=${BOT_NAME:-github-actions[bot]}
BOT_EMAIL=${BOT_EMAIL:-41898282+github-actions[bot]@users.noreply.github.com}

dt=${DT:-$(TZ=America/New_York date +%F)}
if [[ ! $dt =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
  echo "::error::DT must be YYYY-MM-DD, got '$dt'"
  exit 1
fi
for v in MIN_STATIONS MIN_RATIO_PCT PUSH_ATTEMPTS PUSH_BACKOFF_S; do
  if [[ ! ${!v} =~ ^[0-9]+$ ]]; then
    echo "::error::$v must be a non-negative integer, got '${!v}'"
    exit 1
  fi
done
path="gbfs/dt=$dt.csv.gz"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Sets `base` to the remote branch tip (a SHA) or "" when the branch does not exist.
# A failed lookup is an error, never "absent".
read_remote() {
  local rc=0
  git ls-remote --exit-code --heads "$REMOTE" "refs/heads/$BRANCH" >/dev/null || rc=$?
  if [ "$rc" -eq 2 ]; then
    base=""
    return 0
  fi
  if [ "$rc" -ne 0 ]; then
    echo "::error::could not read $REMOTE/$BRANCH (git ls-remote exit $rc)"
    exit 1
  fi
  git fetch -q --no-tags --depth 1 "$REMOTE" "refs/heads/$BRANCH"
  base=$(git rev-parse --verify -q 'FETCH_HEAD^{commit}')
}

# P88: never start a new history unless asked (also after a rejected push).
require_branch() {
  if [ -z "$base" ] && [ "$CREATE_BRANCH" != "true" ]; then
    echo "::error::branch $BRANCH does not exist on $REMOTE; create_branch=true is for the very first run only; if the branch was lost, restore it from its last commit (docs/OPERATIONS.md) (P88)"
    exit 1
  fi
}

# Day files in a commit, sorted. `sed -n` reads all input: `head` would SIGPIPE `sort`
# under pipefail once the list passes ~4 KiB (about 160 days).
day_files() {
  local listing
  listing=$(git ls-tree --name-only "$1" gbfs/) # its own line: a failure is fatal
  grep -E '^gbfs/dt=[0-9]{4}-[0-9]{2}-[0-9]{2}\.csv\.gz$' <<<"$listing" | sort || true
}

captured() { [ -n "$base" ] && git cat-file -e "$base:$path" 2>/dev/null; }

rows() { gzip -dc | tail -n +2 | wc -l | tr -d ' '; }

read_remote
require_branch
if captured; then
  echo "dt=$dt already captured on $BRANCH (${base:0:7}); nothing to do"
  echo "gbfs: dt=$dt already captured" >>"$SUMMARY"
  exit 0
fi

curl -fsSL --proto "$CURL_PROTO" --proto-redir =https --max-redirs 5 \
  --retry 3 --retry-all-errors --connect-timeout 20 --max-time 60 \
  --max-filesize 20000000 -o "$tmp/feed.json" "$GBFS_URL"

mkdir "$tmp/out"
"$PY" -m citibike_flow.gbfs --input "$tmp/feed.json" --out-dir "$tmp/out" --dt "$dt"
file="$tmp/out/dt=$dt.csv.gz"
stations=$(rows <"$file")

# Feed age: P60 accepts a stale feed (dt is the fetch date), but say so.
updated=$(jq -r '.last_updated // empty | numbers' "$tmp/feed.json" 2>/dev/null || true)
age_h="?"
if [ -n "$updated" ]; then
  age_h=$(( ($(date +%s) - ${updated%.*}) / 3600 ))
  if [ "$age_h" -gt 24 ]; then
    echo "::warning::feed last_updated is ${age_h} h old; captured as dt=$dt anyway (P60)"
  fi
fi

for ((attempt = 1; ; attempt++)); do
  # P86: compare with the newest day already captured (in the shallow tip).
  if [ "$stations" -lt "$MIN_STATIONS" ]; then
    echo "::error::feed has $stations stations (< MIN_STATIONS=$MIN_STATIONS); not captured, the next cron retries"
    exit 1
  fi
  if [ -n "$base" ]; then
    newest=$(day_files "$base" | sed -n '$p')
    if [ -n "$newest" ]; then
      prev=$(git show "$base:$newest" | rows)
      if [ $((stations * 100)) -lt $((prev * MIN_RATIO_PCT)) ]; then
        echo "::error::feed has $stations stations, under ${MIN_RATIO_PCT}% of $prev in $newest; not captured, the next cron retries"
        exit 1
      fi
    fi
  fi

  export GIT_INDEX_FILE="$tmp/index"
  rm -f "$GIT_INDEX_FILE"
  if [ -n "$base" ]; then git read-tree "$base"; else git read-tree --empty; fi
  blob=$(git hash-object -w "$file")
  git update-index --add --cacheinfo "100644,$blob,$path"
  tree=$(git write-tree)
  unset GIT_INDEX_FILE
  msg="gbfs: dt=$dt ($stations stations, feed age ${age_h} h, run ${GITHUB_RUN_ID:-local})"
  parent=()
  [ -n "$base" ] && parent=(-p "$base")
  commit=$(git -c user.name="$BOT_NAME" -c user.email="$BOT_EMAIL" \
    commit-tree "$tree" "${parent[@]}" -m "$msg")

  if git push -q "$REMOTE" "$commit:refs/heads/$BRANCH"; then
    echo "captured dt=$dt: $stations stations, commit $commit"
    echo "gbfs: captured dt=$dt, $stations stations, feed age ${age_h} h, commit ${commit:0:7}" >>"$SUMMARY"
    break
  fi
  if [ "$attempt" -ge "$PUSH_ATTEMPTS" ]; then
    echo "::error::push to $BRANCH rejected $attempt times; dt=$dt not captured, the next cron retries"
    exit 1
  fi
  echo "push rejected (attempt $attempt/$PUSH_ATTEMPTS); re-reading $BRANCH" >&2
  sleep "$((PUSH_BACKOFF_S * attempt))"
  read_remote
  require_branch
  if captured; then
    if [ "$(git rev-parse "$base:$path")" = "$blob" ]; then
      # Same bytes: our push landed although the client saw an error, or another run
      # captured identical content. Either way the day is ours: go on to the gap check.
      echo "dt=$dt is on $BRANCH with identical bytes (${base:0:7})"
      commit=$base
      break
    fi
    echo "dt=$dt was captured by another run (${base:0:7}); kept the first capture"
    exit 0
  fi
done

# P87: a lost day shows up as a red run on the next day's capture.
prev_dt=$(date -u -d "$dt -1 day" +%F)
oldest=$(day_files "$commit" | sed -n 1p)
oldest_dt=${oldest#gbfs/dt=}
oldest_dt=${oldest_dt%.csv.gz}
if [[ ! $prev_dt < $oldest_dt ]] &&
  ! git cat-file -e "$commit:gbfs/dt=$prev_dt.csv.gz" 2>/dev/null; then
  echo "::error::dt=$prev_dt is missing from $BRANCH: that NY day was never captured (its SCD2 interval widens, P7, P61)"
  exit 4
fi
