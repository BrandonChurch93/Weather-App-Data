#!/usr/bin/env bash
# The public address did not show a publish, after two deployments. Pages names every
# deployment by the commit of the run, and from Dec 8, 2026, 22:58 UTC, it answered
# "succeed" to 495 deployments under the commit 2423168 while the site kept the files of
# 22:49; the first deployment under a new commit went through at once (Dec 10, 03:09 UTC).
# So this makes one new commit, a date line in keepalive.txt, the only path the job commits:
# the next run then deploys under a new ID. Not more than one such commit an hour: when the
# newest commit is younger than that, the ID is new already and the fault lies elsewhere.
set -uo pipefail
git fetch -q origin "$GITHUB_REF_NAME" && git merge -q --ff-only FETCH_HEAD
AGE=$(( $(date -u +%s) - $(git log -1 --format=%ct) ))
if [ "$AGE" -lt 3600 ]; then
  echo "MEASURE newId made=no newestCommitAgeSeconds=$AGE"
  exit 0
fi
date -u +%Y-%m-%d >> keepalive.txt
git config user.name 'Brandon Church'
git config user.email '200545962+BrandonChurch93@users.noreply.github.com'
git add keepalive.txt
git commit -q -m 'A date line, so the next deployments carry a new ID'
# Under the test switch (job.yml, test_not_landed) the date line goes to a branch of its own
# and main is left as it is.
TO="HEAD:refs/heads/$GITHUB_REF_NAME"
[ "${TEST_NOT_LANDED:-}" != true ] || TO="HEAD:refs/heads/test-newid-$GITHUB_RUN_ID"
if git push -q origin "$TO"; then
  echo "MEASURE newId made=yes commit=$(git rev-parse --short HEAD) to=${TO#HEAD:refs/heads/} newestCommitAgeSeconds=$AGE"
else
  echo 'MEASURE newId made=no the date line was not pushed; the next failed publish tries again'
fi
exit 0
