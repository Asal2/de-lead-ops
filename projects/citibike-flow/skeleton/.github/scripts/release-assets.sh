#!/usr/bin/env bash
# Prints every asset of release $1 as {"assets": [...]}, paging the REST asset list (the
# release object embeds a limited list). Transient errors (5xx, 429, network) are retried;
# anything else, or retries running out, fails (exit 1) without printing a partial list.
# Needs GH_TOKEN and REPO. Used by the upload and prune steps of trips.yml (P81, P89).
set -euo pipefail
id=${1:?release id}
repo=${REPO:?REPO is not set}
attempts=${GH_ATTEMPTS:-4}
backoff_s=${GH_BACKOFF_S:-5}
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT

get_page() { # $1 = page; prints the page's JSON array
  local i err out errf
  errf=$(mktemp)
  for ((i = 1; ; i++)); do
    if out=$(gh api "repos/$repo/releases/$id/assets?per_page=100&page=$1" 2>"$errf"); then
      rm -f "$errf"
      printf '%s\n' "$out"
      return 0
    fi
    err=$(tr '\n' ' ' <"$errf")
    if [[ $err =~ HTTP\ 4[0-9][0-9] && $err != *"HTTP 429"* ]] || ((i >= attempts)); then
      rm -f "$errf"
      echo "::error::listing assets of release $id failed: $err" >&2
      return 1
    fi
    sleep $((i * backoff_s))
  done
}

page=1
while :; do
  out=$(get_page "$page")
  jq -e 'type == "array"' <<<"$out" >/dev/null
  printf '%s\n' "$out" >>"$tmp"
  [ "$(jq length <<<"$out")" -eq 100 ] || break
  page=$((page + 1))
done
jq -s '{assets: add}' "$tmp"
