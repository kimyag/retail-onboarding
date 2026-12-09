#!/usr/bin/env bash
# Runs in review-prepare.yml on the pull request's own code, with a read-only token and no secrets.
# Writes the review input to $RUNNER_TEMP/review-input/: the PR number, the head SHA, the full diff
# against the base, the full text of every changed file, and the results of uv sync, ruff and pytest.
# It lives outside the checkout, so pytest and ruff never see the copied files.
#
# Environment: PR_NUMBER, HEAD_SHA, BASE_SHA, RUNNER_TEMP (set by the runner).
# The checks never fail this script: their exit codes and output are recorded instead.
set -euo pipefail

out="${RUNNER_TEMP:?RUNNER_TEMP must be set}/review-input"
rm -rf "$out"
mkdir -p "$out/files" "$out/checks"

echo "$PR_NUMBER" > "$out/pr-number.txt"
echo "$HEAD_SHA" > "$out/head-sha.txt"

# The diff and the files are written before any pull request code runs.
git diff "$BASE_SHA...$HEAD_SHA" > "$out/diff.patch"
git diff --name-status "$BASE_SHA...$HEAD_SHA" > "$out/changed-files.txt"

# The full text of every changed file that still exists. Symlinks and files over 1 MB are only listed.
: > "$out/skipped-files.txt"
while IFS= read -r -d '' path; do
  if [ -L "$path" ] || [ ! -f "$path" ]; then
    echo "$path: not a regular file" >> "$out/skipped-files.txt"
  elif [ "$(wc -c < "$path")" -gt 1048576 ]; then
    echo "$path: larger than 1 MB" >> "$out/skipped-files.txt"
  else
    mkdir -p "$out/files/$(dirname "$path")"
    cp "$path" "$out/files/$path"
  fi
done < <(git diff -z --name-only --diff-filter=d "$BASE_SHA...$HEAD_SHA")

# run_check NAME COMMAND...: runs a check with a time limit and records its result without failing.
run_check() {
  local name=$1
  shift
  local status=0
  timeout 900 "$@" > "$out/checks/$name.txt" 2>&1 || status=$?
  if [ "$status" -eq 0 ]; then
    echo "$name: pass" >> "$out/checks/summary.txt"
  else
    echo "$name: fail (exit code $status, output in checks/$name.txt)" >> "$out/checks/summary.txt"
  fi
}

: > "$out/checks/summary.txt"
if [ ! -f pyproject.toml ]; then
  echo "uv sync, ruff and pytest: not run (no pyproject.toml)" >> "$out/checks/summary.txt"
else
  if [ -f uv.lock ]; then
    run_check uv-sync uv sync --locked --all-extras
  else
    run_check uv-sync uv sync --all-extras
  fi
  run_check ruff uv run ruff check .
  run_check pytest uv run pytest
fi

echo "Review input for pull request #$PR_NUMBER at $HEAD_SHA:"
cat "$out/checks/summary.txt"
