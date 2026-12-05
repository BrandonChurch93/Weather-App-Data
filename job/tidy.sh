#!/usr/bin/env bash
# After a good publish: remove every older bundle and the used rain files, so the list of
# stored files stays short. The newest bundle is kept: the next publish starts from it.
set -uo pipefail
LIST=$(gh api --paginate "repos/$GITHUB_REPOSITORY/actions/artifacts?per_page=100" --jq '.artifacts[]|select(.expired==false)|[.created_at,.id,.name]|@tsv' | sort)
NEWEST=$(echo "$LIST" | awk -F'\t' '$3 ~ /^github-pages/ {id=$2} END {print id}')
CUT=$(date -u -d '-90 minutes' +%Y-%m-%dT%H:%M:%SZ)
echo "$LIST" | while IFS=$'\t' read -r MADE ID NAME; do
  case "$NAME" in
    github-pages*) [ "$ID" != "$NEWEST" ] || continue ;;
    task-rain-*) [[ "$MADE" < "$CUT" ]] || continue ;;
    *) continue ;;
  esac
  gh api -X DELETE "repos/$GITHUB_REPOSITORY/actions/artifacts/$ID" >/dev/null 2>&1 && echo "removed $NAME"
done
exit 0
