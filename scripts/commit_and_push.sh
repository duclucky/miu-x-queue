#!/usr/bin/env bash
# Run scripts/inbox_to_queue.py, commit as github-actions[bot] and push to main.
# On a non-fast-forward push: fetch fresh main, DROP our commit and re-run the script on it
# (equivalent to a rebase, but cannot conflict). Up to 5 attempts.
set -euo pipefail
REMOTE="${REMOTE:-origin}"
BRANCH="${BRANCH:-main}"

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

for attempt in 1 2 3 4 5; do
  out="$(python3 scripts/inbox_to_queue.py)"   # exit 2 (abort) fails the run, nothing changed
  printf '%s\n' "$out"
  git add -A -- inbox state queue-content.json
  if git diff --cached --quiet; then
    echo "No changes; nothing to commit."
    exit 0
  fi
  ids="$(printf '%s\n' "$out" | sed -n 's/^APPENDED //p' | paste -sd, -)"
  if [ -n "$ids" ]; then msg="inbox: add job $ids"; else msg="inbox: reject invalid inbox file(s)"; fi
  git commit -q -m "$msg"
  if git push "$REMOTE" "HEAD:$BRANCH"; then
    echo "Pushed: $msg"
    exit 0
  fi
  echo "Push rejected (attempt $attempt); re-running on fresh $BRANCH"
  git fetch "$REMOTE" "$BRANCH"
  git reset -q --hard FETCH_HEAD
  sleep $((attempt * 2))
done
echo "Giving up after 5 attempts" >&2
exit 1
