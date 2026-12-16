#!/usr/bin/env bash
# Deletes the release assets prune.json lists (P89). 404 = already gone (a retried step);
# 5xx, 429 and network errors are retried; other 4xx are permanent. Any asset left over
# fails the step (publishing already happened; the next rebuild prunes again).
# Needs GH_TOKEN and REPO.
set -uo pipefail
plan=${1:?prune.json}
repo=${REPO:?REPO is not set}
attempts=${GH_ATTEMPTS:-3}
backoff_s=${GH_BACKOFF_S:-5}
if ! rows=$(jq -er '.delete | map([(.id | tostring), .name] | @tsv) | .[]' "$plan" 2>&1) \
  && ! jq -e '.delete == []' "$plan" >/dev/null 2>&1; then
  echo "::error::unreadable prune plan $plan: ${rows//$'\n'/ }"
  exit 1
fi
failed=0
while IFS=$'\t' read -r aid name; do
  [ -n "$aid" ] || continue
  for ((i = 1; ; i++)); do
    # gh prints the error JSON body on stdout; keep only stderr.
    if err=$(gh api -X DELETE "repos/$repo/releases/assets/$aid" --silent 2>&1 >/dev/null); then
      echo "deleted $name"
      break
    fi
    err=${err//$'\n'/ }
    if [[ $err == *"HTTP 404"* ]]; then
      echo "already gone: $name"
      break
    fi
    if [[ $err =~ HTTP\ 4[0-9][0-9] && $err != *"HTTP 429"* ]] || ((i >= attempts)); then
      echo "::error::could not delete release asset $name: $err"
      failed=1
      break
    fi
    sleep $((i * backoff_s))
  done
done <<<"$rows"
exit "$failed"
