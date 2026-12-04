#!/usr/bin/env bash
# Rebuild every generated output from the repo clones in $1. Run by refresh.yml, and again on top of the latest
# main if your edits or merges land mid-run, so the refresh never throws its work away.
set -euo pipefail
scan="$1"
# timed CMD...: run CMD and note how long it took (in the private run log, like everything this script prints)
timed() { local t0=$SECONDS; "$@"; local code=$?; echo "took $((SECONDS - t0))s: $*" >&2; return "$code"; }
# SITES_ONLY=1 (the "sites only" button): just the page tests and the two public sites, from tonight's clones and
# last night's grades (stats.yml); the grading and control center wait for the nightly run.
sites_only="${SITES_ONLY:-}"
if [ -z "$sites_only" ]; then
  timed python index.py refresh "$scan" | tee "$RUNNER_TEMP/refresh.log"
  if grep -q "NOT IN INDEX" "$RUNNER_TEMP/refresh.log"; then
    echo "::notice::$(grep -o 'NOT IN INDEX.*' "$RUNNER_TEMP/refresh.log") — add them to index.yml"
  fi
  timed python control.py "$scan"
fi
mkdir -p site_demo && timed python tools/build_demo.py site_demo/command_center_demo.html   # before UAT, which tests it
timed python uat.py "$scan" || echo "::warning::UAT run failed; keeping the last results"
[ -n "$sites_only" ] || timed python tools/build_artifact.py "$scan"
# the public sprint site: built here, published by its own step (never committed to this repo)
timed python tools/build_site.py "$scan" "$RUNNER_TEMP/site"
timed python tools/build_showcase.py "$scan" "$RUNNER_TEMP/showcase" "$RUNNER_TEMP/site"   # after the sprint site: lists its builds (from site_builds.json beside it)
