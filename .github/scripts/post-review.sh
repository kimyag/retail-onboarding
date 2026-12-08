#!/usr/bin/env bash
# Posts Claude's review on the pull request with gh pr review, as github-actions[bot].
#
# Environment: GH_TOKEN (the workflow's GITHUB_TOKEN), REPO, PR_NUMBER, HEAD_SHA, ROUND, GITHUB_OUTPUT.
# Outputs: verdict (APPROVE, REQUEST_CHANGES or STALE) and ask_codex (true or false).
set -euo pipefail

review=_review/review.md
verdict_file=_review/verdict.txt

if [ ! -s "$review" ]; then
  echo "::error::Claude did not write $review. Nothing is posted."
  exit 1
fi
if [ ! -f "$verdict_file" ]; then
  echo "::error::Claude did not write $verdict_file. Nothing is posted."
  exit 1
fi
verdict=$(tr -d '[:space:]' < "$verdict_file")
case "$verdict" in
  APPROVE) flag=--approve ;;
  REQUEST_CHANGES) flag=--request-changes ;;
  *)
    echo "::error::$verdict_file must hold APPROVE or REQUEST_CHANGES, not '$verdict'. Nothing is posted."
    exit 1
    ;;
esac

# gh pr review attaches to the current head. If commits arrived during the review, this verdict
# is about older code: post nothing, because the queued run reviews the new head.
current=$(gh api "repos/$REPO/pulls/$PR_NUMBER" --jq '.head.sha')
if [ "$current" != "$HEAD_SHA" ]; then
  echo "::notice::The pull request moved from $HEAD_SHA to $current during the review. Nothing is posted; the next run reviews the new commit."
  echo "verdict=STALE" >> "$GITHUB_OUTPUT"
  echo "ask_codex=false" >> "$GITHUB_OUTPUT"
  exit 0
fi

gh pr review "$PR_NUMBER" --repo "$REPO" "$flag" --body-file "$review"
echo "verdict=$verdict" >> "$GITHUB_OUTPUT"

ask_codex=false
if [ "$verdict" = REQUEST_CHANGES ]; then
  if [ "$ROUND" -lt 3 ]; then
    ask_codex=true
  else
    gh api --method POST "repos/$REPO/issues/$PR_NUMBER/labels" -f 'labels[]=needs-human' > /dev/null
    echo "::notice::Round $ROUND still requests changes. Added needs-human; the loop stops here."
  fi
fi
echo "ask_codex=$ask_codex" >> "$GITHUB_OUTPUT"
