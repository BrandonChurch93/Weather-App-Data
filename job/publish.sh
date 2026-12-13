#!/usr/bin/env bash
# Puts one task's files into the newest published bundle. Runs inside the publish job,
# which is the only place a publish may happen (one concurrency group, see job.yml).
#   job/publish.sh TASK ARTIFACT_NAME
# It fetches the task's files and the newest bundle with the run's own token, never from
# the public address, and leaves the merged bundle in ./site
set -euo pipefail
TASK="$1"; NAME="$2"
api() { gh api -H 'Accept: application/vnd.github+json' "$@"; }

rm -rf task site bundle && mkdir -p task site bundle
ID=$(api "repos/$GITHUB_REPOSITORY/actions/artifacts?name=$NAME&per_page=5" --jq '[.artifacts[]|select(.expired==false)][0].id // empty')
[ -n "$ID" ] || { echo "the task files $NAME are not there"; exit 1; }
api "repos/$GITHUB_REPOSITORY/actions/artifacts/$ID/zip" > task.zip
unzip -q task.zip -d task

# GitHub lists these by id, and ids do not follow time, so the newest is found by its creation time over every page.
LAST=$(gh api --paginate "repos/$GITHUB_REPOSITORY/actions/artifacts?per_page=100" --jq '.artifacts[]|select(.expired==false)|select(.name|startswith("github-pages"))|[.created_at,.id]|@tsv' | sort | tail -n 1)
BID=$(echo "$LAST" | cut -f2)
MADE=$(echo "$LAST" | cut -f1)
if [ -n "$BID" ]; then
  api "repos/$GITHUB_REPOSITORY/actions/artifacts/$BID/zip" > bundle.zip
  unzip -q bundle.zip -d bundle
  tar -xf bundle/artifact.tar -C site
  echo "started from bundle $BID"
else
  echo "no bundle yet: starting empty"
fi
python3 job/merge.py "$TASK" task site
rm -rf task task.zip bundle bundle.zip

# The far field (job/far.py) rides along. It may not fail or hold back this publish: when the
# step fails, the far files published last stay as they are and the run says so in a warning.
bash job/far-ride.sh site || echo "::warning::the far field was not refreshed in this publish; the far files published last stay"

# Pages lost two deployments that came as the 4th and 5th inside about 75 seconds, so two
# deployments are kept at least 60 seconds apart. A bundle is uploaded a few seconds before
# its deployment, so this one waits until the last bundle is 70 seconds old.
if [ -n "${MADE:-}" ]; then
  AGE=$(( $(date -u +%s) - $(date -u -d "$MADE" +%s) ))
  WAIT=$(( AGE < 70 ? 70 - AGE : 0 ))
  echo "MEASURE spacing lastBundleAgeSeconds=$AGE waitedSeconds=$WAIT"
  sleep "$WAIT"
fi
