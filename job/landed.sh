#!/usr/bin/env bash
# Did this publish reach the visitor? Reads index.json at the public address, the one the
# app reads, and compares its stamp with the stamp of the bundle in ./site.
#   job/landed.sh [TRIES]     10 seconds apart; exit 0 when the address shows it, 1 when not
#   TEST_NOT_LANDED=true      a test switch: one read, then exit 1 whatever it shows
# Pages' own "success" is not taken for it: from Dec 8, 2026, 22:58 UTC, it said success
# 495 times while the address kept the files of 22:49, and every run ended green.
set -uo pipefail
BASE='https://brandonchurch93.github.io/Weather-App-Data'
UA='Weather-App-Data (https://github.com/BrandonChurch93/Weather-App)'
TRIES=${1:-12}
stamp() { python3 -c "import json,sys; print(json.load(sys.stdin).get('generated',''))" 2>/dev/null; }
WANT=$(stamp < site/index.json)
[ -n "$WANT" ] || { echo 'site/index.json has no stamp'; exit 1; }
BEGAN=$(date -u +%s)
GOT=
# Test switch (job.yml, test_not_landed): the address is read once and the answer is "no"
# whatever it shows, so the steps after a failed publish can be run without a real failure.
if [ "${TEST_NOT_LANDED:-}" = true ]; then
  GOT=$(curl -fsS -m 20 -A "$UA" "$BASE/index.json?t=$(date -u +%s)" | stamp) || GOT=
  echo "MEASURE notLanded forced=true want=$WANT publicShows=${GOT:-nothing}"
  echo "the test switch reads this publish as not shown"
  exit 1
fi
for TRY in $(seq 1 "$TRIES"); do
  GOT=$(curl -fsS -m 20 -A "$UA" "$BASE/index.json?t=$(date -u +%s)" | stamp) || GOT=
  if [ -n "$GOT" ] && [[ ! "$GOT" < "$WANT" ]]; then
    echo "MEASURE landed stamp=$GOT try=$TRY afterSeconds=$(( $(date -u +%s) - BEGAN ))"
    exit 0
  fi
  [ "$TRY" -eq "$TRIES" ] || sleep 10
done
echo "MEASURE notLanded want=$WANT publicShows=${GOT:-nothing} tries=$TRIES afterSeconds=$(( $(date -u +%s) - BEGAN ))"
echo "the public address does not show this publish"
exit 1
