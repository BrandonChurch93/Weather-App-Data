#!/usr/bin/env bash
# The far field rides along with a publish: its newest baked files go into the bundle that
# is about to be deployed, so the far field makes no deployment of its own and holds no
# publish back. Called by job/publish.sh after the task's own files are merged.
#   job/far-ride.sh SITE
# It replaces SITE/far whole, under the same names, when a newer run is stored; else it
# leaves SITE/far as it is. If anything here fails, SITE/far is put back as it was and the
# caller goes on: the far files published last stay.
set -euo pipefail
SITE="${1:-site}"
PREFIX="${FAR_PREFIX:-task-far-}"
api() { gh api -H 'Accept: application/vnd.github+json' "$@"; }
run_of() { python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['run'])" "$1" 2>/dev/null || true; }

# The newest run by its name, and of two stores of one run the one made last (ids do not follow time).
LAST=$(gh api --paginate "repos/$GITHUB_REPOSITORY/actions/artifacts?per_page=100" --jq ".artifacts[]|select(.expired==false)|select(.name|startswith(\"$PREFIX\"))|[.name,.created_at,.id]|@tsv" | sort | tail -n 1)
if [ -z "$LAST" ]; then echo "far: no baked files are stored; what is published stays"; exit 0; fi
KEY=$(echo "$LAST" | cut -f1); KEY="${KEY#"$PREFIX"}"
ID=$(echo "$LAST" | cut -f3)
HAVE=$(run_of "$SITE/far/index.json")
if [ -n "$HAVE" ] && [[ ! "$KEY" > "$HAVE" ]]; then echo "far: run $HAVE is published and nothing newer is stored"; exit 0; fi

rm -rf far-new far-new.zip && mkdir far-new
api "repos/$GITHUB_REPOSITORY/actions/artifacts/$ID/zip" > far-new.zip
unzip -q far-new.zip -d far-new
python3 job/far.py check far-new/far
[ "$(run_of far-new/far/index.json)" = "$KEY" ] || { echo "far: the stored files are not run $KEY"; exit 1; }

rm -rf "$SITE/far.old"
if [ -d "$SITE/far" ]; then mv "$SITE/far" "$SITE/far.old"; fi
if cp -r far-new/far "$SITE/far" && python3 job/far.py check "$SITE/far"; then
  rm -rf "$SITE/far.old" far-new far-new.zip
  echo "MEASURE far published run=$KEY before=${HAVE:-none}"
else
  rm -rf "$SITE/far"
  if [ -d "$SITE/far.old" ]; then mv "$SITE/far.old" "$SITE/far"; fi
  rm -rf far-new far-new.zip
  echo "far: the new files could not be put in place; what was published stays"
  exit 1
fi
