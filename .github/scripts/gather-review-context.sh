#!/usr/bin/env bash
# Writes everything Claude needs for one review into _review/.
#
# Environment: GH_TOKEN, REPO, PR_NUMBER, PR_TITLE, PR_BODY, BASE_REF, HEAD_SHA, GITHUB_OUTPUT.
# Titles and bodies arrive only through environment variables and are written to files, never run.
# Outputs: round (1, 2, 3, ...) and skip (true once the loop has already stopped after round 3).
set -euo pipefail

out=_review
rm -rf "$out"
mkdir -p "$out"

# Round = earlier CHANGES_REQUESTED reviews by github-actions[bot], plus one.
# The REST API is used on purpose: there the bot's login is "github-actions[bot]".
earlier=$(gh api --paginate "repos/$REPO/pulls/$PR_NUMBER/reviews" \
  --jq '.[] | select(.user.login == "github-actions[bot]" and .state == "CHANGES_REQUESTED") | .id' \
  | wc -l | tr -d ' ')
round=$((earlier + 1))
echo "round=$round" >> "$GITHUB_OUTPUT"
echo "$round" > "$out/round.txt"

if [ "$round" -gt 3 ]; then
  echo "::notice::This would be round $round. The loop already stopped after round 3, so there is no review."
  echo "skip=true" >> "$GITHUB_OUTPUT"
  exit 0
fi
echo "skip=false" >> "$GITHUB_OUTPUT"

# The pull request title and body.
{
  printf '# %s\n\n' "$PR_TITLE"
  printf '%s\n' "${PR_BODY:-}"
} > "$out/pr.md"
echo "$HEAD_SHA" > "$out/head_sha.txt"

# The full diff against the base branch, from the merge base. The checkout has full history.
base="origin/$BASE_REF"
git diff "$base...$HEAD_SHA" > "$out/diff.patch"
git diff --name-status "$base...$HEAD_SHA" > "$out/changed-files.txt"
# Changes under .github/ are listed apart: any the issue did not ask for are blocking.
git diff --name-only "$base...$HEAD_SHA" -- .github > "$out/github-changes.txt"

# The linked issue, from "Closes #n" in the pull request body (Fixes and Resolves work too).
issue=$(printf '%s\n' "${PR_BODY:-}" \
  | grep -oiE '(close[sd]?|fix(e[sd])?|resolve[sd]?):? +#[0-9]+' \
  | head -n 1 | grep -oE '[0-9]+' || true)
if [ -n "$issue" ]; then
  if ! gh issue view "$issue" --repo "$REPO" --json number,title,body \
    --jq '"# Issue #\(.number): \(.title)\n\n\(.body)"' > "$out/issue.md"; then
    echo "Could not read issue #$issue." > "$out/issue.md"
  fi
else
  echo 'No linked issue: the pull request body has no "Closes #n".' > "$out/issue.md"
fi

# Earlier reviews by github-actions[bot], oldest first.
gh api --paginate "repos/$REPO/pulls/$PR_NUMBER/reviews" \
  --jq '.[] | select(.user.login == "github-actions[bot]")
        | "## \(.state) on \(.submitted_at), commit \(.commit_id)\n\n\(.body)\n"' \
  > "$out/earlier-reviews.md"
if [ ! -s "$out/earlier-reviews.md" ]; then
  echo "No earlier reviews." > "$out/earlier-reviews.md"
fi

echo "Review context for pull request #$PR_NUMBER, round $round:"
ls -l "$out"
