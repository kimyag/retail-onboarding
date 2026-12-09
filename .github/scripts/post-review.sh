#!/usr/bin/env bash
# Runs in the post job of claude-review.yml, from main. Submits Claude's review with commit_id set to
# the reviewed commit. If it requests changes: in rounds 1 and 2 it asks Codex to fix them when the
# switch CODEX_AUTOFIX is "true", or posts a notice that the automatic fix is off; in round 3 it adds
# needs-human.
#
# Environment: GH_TOKEN (the job's GITHUB_TOKEN, so the reviewer is github-actions[bot]), AGENT_PAT
#   (only for the comment to Codex), CODEX_AUTOFIX (the repository variable; only "true" turns the
#   comment to Codex on), REPO, PR_NUMBER, HEAD_SHA and ROUND (checked by gather-review-context.sh,
#   and checked again here).
set -euo pipefail

fail() {
  echo "::error::$1 Nothing is posted."
  exit 1
}

[[ "$PR_NUMBER" =~ ^[0-9]{1,10}$ ]] || fail "PR_NUMBER is not numeric."
[[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || fail "HEAD_SHA is not a 40-character hex string."
[[ "$ROUND" =~ ^[1-3]$ ]] || fail "ROUND is not 1, 2 or 3."

review=_review/review.md
verdict_file=_review/verdict.txt
[ -s "$review" ] || fail "Claude did not write $review."
[ -f "$verdict_file" ] || fail "Claude did not write $verdict_file."
verdict=$(tr -d '[:space:]' < "$verdict_file")
case "$verdict" in
  APPROVE | REQUEST_CHANGES) ;;
  *) fail "$verdict_file must hold APPROVE or REQUEST_CHANGES, not '$verdict'." ;;
esac

# Submit the review on the commit that was reviewed, even if the pull request has moved on since.
jq -n --arg commit_id "$HEAD_SHA" --arg event "$verdict" --rawfile body "$review" \
  '{commit_id: $commit_id, event: $event, body: $body}' \
  | gh api --method POST "repos/$REPO/pulls/$PR_NUMBER/reviews" --input - > /dev/null
echo "Posted $verdict on $HEAD_SHA, round $ROUND."

[ "$verdict" = REQUEST_CHANGES ] || exit 0

# Before any follow-up, check again that the head has not moved. If it has, a newer review is coming
# and nothing more is posted.
current=$(gh api "repos/$REPO/pulls/$PR_NUMBER" --jq '.head.sha')
if [ "$current" != "$HEAD_SHA" ]; then
  echo "::notice::The pull request moved from $HEAD_SHA to $current. Nothing more is posted; a newer review is coming."
  exit 0
fi

if [ "$ROUND" -lt 3 ]; then
  if [ "${CODEX_AUTOFIX:-}" = true ]; then
    # AGENT_PAT, so the comment comes from the owner's account: Codex may ignore mentions from bots.
    GH_TOKEN="$AGENT_PAT" gh pr comment "$PR_NUMBER" --repo "$REPO" \
      --body "@codex fix every item under Blocking in the latest review. Follow AGENTS.md."
    echo "Asked Codex to fix the blocking items."
  else
    # The job's GITHUB_TOKEN, so the notice comes from github-actions[bot].
    gh pr comment "$PR_NUMBER" --repo "$REPO" \
      --body "Automatic Codex fix is off. Fix by hand or with Codex desktop."
    echo "::notice::CODEX_AUTOFIX is not \"true\", so Codex was not asked. Posted the notice instead."
  fi
else
  gh api --method POST "repos/$REPO/issues/$PR_NUMBER/labels" -f 'labels[]=needs-human' > /dev/null
  echo "::notice::Round 3 still requests changes. Added needs-human; the loop stops here."
fi
