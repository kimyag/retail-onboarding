#!/usr/bin/env bash
# Runs in claude-review.yml, from main, with a read-only token. Checks the review input that
# review-prepare.yml uploaded, then gathers the rest of the review context into _review/.
# Every byte of the input is untrusted data: it is checked, copied and read, never run.
#
# Environment: GH_TOKEN, REPO, INPUT_DIR (the downloaded input), RUN_HEAD_SHA (the head SHA that
#   GitHub reports for the review-prepare run), GITHUB_OUTPUT.
# Outputs: skip (true or false) and, when skip is false, pr_number, head_sha and round.
set -euo pipefail

skip() {
  echo "::notice::$1"
  echo "skip=true" >> "$GITHUB_OUTPUT"
  exit 0
}
fail() {
  echo "::error::$1"
  exit 1
}

# 1. Check the input: the PR number must be numeric and the SHA a 40-character hex string that
#    matches the run GitHub says produced it.
pr_number=$(head -c 32 "$INPUT_DIR/pr-number.txt" | tr -d '[:space:]')
head_sha=$(head -c 64 "$INPUT_DIR/head-sha.txt" | tr -d '[:space:]')
[[ "$pr_number" =~ ^[0-9]{1,10}$ ]] || fail "The PR number in the review input is not numeric."
[[ "$head_sha" =~ ^[0-9a-f]{40}$ ]] || fail "The head SHA in the review input is not a 40-character hex string."
[[ "$RUN_HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || fail "The run's head SHA is not a 40-character hex string."
[ "$head_sha" = "$RUN_HEAD_SHA" ] || fail "The head SHA in the review input does not match the run that made it."

# 2. The pull request as GitHub sees it now.
pr_json=$(gh api "repos/$REPO/pulls/$pr_number")
[ "$(jq -r '.head.repo.full_name' <<< "$pr_json")" = "$REPO" ] \
  || fail "Pull request #$pr_number does not come from this repository."
[ "$(jq -r '.state' <<< "$pr_json")" = open ] || skip "Pull request #$pr_number is closed."
[ "$(jq -r '.draft' <<< "$pr_json")" = false ] || skip "Pull request #$pr_number is a draft."
if jq -e '[.labels[].name] | index("needs-human")' <<< "$pr_json" > /dev/null; then
  skip "Pull request #$pr_number has needs-human: the loop has stopped."
fi
current=$(jq -r '.head.sha' <<< "$pr_json")
[ "$current" = "$head_sha" ] \
  || skip "Pull request #$pr_number moved from $head_sha to $current. A newer run is coming."

# 3. The round: earlier CHANGES_REQUESTED reviews by github-actions[bot], plus one.
#    The REST API is used on purpose: there the bot's login is "github-actions[bot]".
earlier=$(gh api --paginate "repos/$REPO/pulls/$pr_number/reviews" \
  --jq '.[] | select(.user.login == "github-actions[bot]" and .state == "CHANGES_REQUESTED") | .id' \
  | wc -l | tr -d ' ')
round=$((earlier + 1))
[ "$round" -le 3 ] || skip "This would be round $round. The loop already stopped after round 3."

# 4. The review context. Trusted parts come from the API; the rest is the input, copied as data.
out=_review
rm -rf "$out"
mkdir -p "$out"
echo "$round" > "$out/round.txt"
echo "$head_sha" > "$out/head-sha.txt"
jq -r '"# \(.title)\n\n\(.body // "")"' <<< "$pr_json" > "$out/pr.md"

gh api --paginate "repos/$REPO/pulls/$pr_number/files" \
  --jq '.[] | "\(.status)\t\(.filename)"' > "$out/changed-files.txt"
# Changes under .github/ are listed apart: any the issue did not ask for are blocking.
gh api --paginate "repos/$REPO/pulls/$pr_number/files" \
  --jq '.[] | .filename | select(startswith(".github/"))' > "$out/github-changes.txt"

# The linked issue, from "Closes #n" in the pull request body (Fixes and Resolves work too).
issue=$(jq -r '.body // ""' <<< "$pr_json" \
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
gh api --paginate "repos/$REPO/pulls/$pr_number/reviews" \
  --jq '.[] | select(.user.login == "github-actions[bot]")
        | "## \(.state) on \(.submitted_at), commit \(.commit_id)\n\n\(.body)\n"' \
  > "$out/earlier-reviews.md"
if [ ! -s "$out/earlier-reviews.md" ]; then
  echo "No earlier reviews." > "$out/earlier-reviews.md"
fi

# The input from the pull request run: diff, changed files and check results. Symlinks are dropped.
cp -R "$INPUT_DIR" "$out/input"
find "$out/input" -type l -delete

{
  echo "skip=false"
  echo "pr_number=$pr_number"
  echo "head_sha=$head_sha"
  echo "round=$round"
} >> "$GITHUB_OUTPUT"
echo "Review context for pull request #$pr_number at $head_sha, round $round:"
ls -l "$out"
