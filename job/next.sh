#!/usr/bin/env bash
# The chain: each run of the job starts the next one, because GitHub's schedule started
# no run in this repo (measured Dec 5, 2026: 0 scheduled runs in the first 5.5 hours).
# This runs in the job "next" of job.yml, from the start of the run, beside the tasks,
# so a task that fails or runs long cannot stop it.
#   1. It waits until INTERVAL seconds after this run started.
#   2. If a younger run of the same workflow is waiting or running, that run carries the
#      chain and this one ends without starting anything. So two chains never run side by side.
#   3. Else it starts the next run, checks that it appeared, and tries again if it did not.
# The cron line stays in job.yml: if GitHub ever starts a run from it, that run is simply a
# younger run and takes the chain over.
set -uo pipefail
INTERVAL=${INTERVAL_SECONDS:-600}
LEAD=${LEAD_SECONDS:-2}          # measured Dec 5, 2026: the next run is created inside the second of the call
api() { gh api -H 'Accept: application/vnd.github+json' "$@"; }
younger() {
  api "repos/$GITHUB_REPOSITORY/actions/workflows/job.yml/runs?per_page=30" \
    --jq "[.workflow_runs[]|select(.run_number > $GITHUB_RUN_NUMBER)|select(.status != \"completed\")|.run_number]|join(\" \")"
}

STARTED=$(api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID" --jq .run_started_at 2>/dev/null) || STARTED=
[ -n "$STARTED" ] || STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
DUE=$(( $(date -u -d "$STARTED" +%s) + INTERVAL - LEAD ))
WAIT=$(( DUE - $(date -u +%s) )); [ "$WAIT" -gt 0 ] || WAIT=0
echo "MEASURE chain run=$GITHUB_RUN_NUMBER started=$STARTED waitSeconds=$WAIT"
sleep "$WAIT"

# Up to 160 tries, 30 seconds apart: 80 minutes of GitHub not answering are ridden out here,
# for as long as this runner itself lives.
for TRY in $(seq 1 160); do
  if Y=$(younger); then
    if [ -n "$Y" ]; then
      echo "MEASURE chain run=$GITHUB_RUN_NUMBER ends: younger run $Y carries the chain"
      exit 0
    fi
    if gh workflow run job.yml --repo "$GITHUB_REPOSITORY" --ref "$GITHUB_REF_NAME"; then
      echo "MEASURE chain run=$GITHUB_RUN_NUMBER asked for the next run at $(date -u +%Y-%m-%dT%H:%M:%SZ) try=$TRY"
      for LOOK in 1 2 3 4 5 6; do
        sleep 10
        if Y=$(younger) && [ -n "$Y" ]; then
          echo "MEASURE chain run=$GITHUB_RUN_NUMBER next run is $Y"
          exit 0
        fi
      done
      echo "the next run did not appear in 60 seconds; asking again"
      continue
    fi
  fi
  echo "GitHub did not answer (try $TRY); again in 30 seconds"
  sleep 30
done
echo "the chain is broken here: no next run could be started in 80 minutes. Start it by hand: gh workflow run job.yml"
exit 1
