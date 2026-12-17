"""Steps of the issue-to-pull-request loop: Claude implements, Codex reviews.

Standard library only. It calls the git, gh and uv command-line tools.
See docs/automation.md.

  detect      review-detect.yml: does a Codex review have inline findings?
  plan-fix    claude-fix.yml: check the review against GitHub, count the round, decide.
  finish      after Claude, in a job without push rights: drop what Claude did not
              commit, check, write a patch.
  publish-pr  claude-implement.yml: apply the patch, push a new branch, open the PR.
  push-fix    claude-fix.yml: apply the patch on the PR's branch and push it.
  queue       queue.yml: add implement-ready to the next issue that is ready, after CI
              on main passed; pause when a phase is complete.
  merge       merge.yml: merge Claude's pull requests that Codex and every check passed.
  retry-review  retry-review.yml: ask Codex again after it stopped at its usage limit.

Inputs come from environment variables. Results go to $GITHUB_OUTPUT.
"""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

CODEX_BOT = "chatgpt-codex-connector[bot]"
BRANCH_PREFIX = "claude/"
LAST_FIX_ROUND = 2  # rounds 1 and 2 are fixed; round 3 stops the loop
GIVE_UP_MESSAGE = (
    f"Codex still found problems after {LAST_FIX_ROUND + 1} rounds. "
    "A human needs to look."
)
CHECK_TIMEOUT = 900
TASK_DIR = "_task"  # the task files and Claude's summary; never committed or dropped
MAX_DROPPED = 50  # dropped files listed in a pull request body
DROPPED_HEADING = "## Dropped files"
DROPPED_INTRO = (
    "The workflow publishes only Claude's commits. It dropped these files,"
    " which Claude left uncommitted or untracked:"
)
# The agents' rule files, refused in any folder: Codex and Claude Code also read
# copies in subfolders, and the override and local variants take precedence.
RULE_FILES = {"agents.md", "agents.override.md", "claude.md", "claude.local.md"}
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# Every GitHub id (run, review, comment, pull request, issue) is a 64-bit integer:
# up to 20 digits. Run ids are already eleven digits, such as 48456264489.
ID = r"[0-9]{1,20}"
ID_RE = re.compile(rf"^{ID}$")
BRANCH_RE = re.compile(r"^claude/[A-Za-z0-9._/-]{1,200}$")
MENTION_RE = re.compile(r"@(?=[A-Za-z0-9-])")
# The queue never starts an issue with one of these labels. It adds manual itself
# to the next phase when it cannot pause (pause_failed).
QUEUE_SKIP_LABELS = {"implement-ready", "needs-human", "manual"}
# The repository is public, so anyone can open an issue. The queue starts only
# issues opened by people with access to the repository.
QUEUE_AUTHORS = {"OWNER", "MEMBER", "COLLABORATOR"}
# The queue's comments come from the workflow's own token, so GitHub notifies the
# owner. Their hidden markers are trusted only from this account.
QUEUE_BOT = "github-actions[bot]"
CI_WORKFLOW = "ci.yml"
PHASE_MARKER = "<!-- queue: phase complete, milestone {} -->"
# Only stops the failure comment from being posted twice. It does not count as the
# pause: the queue tries the pause again on every run until AUTO_QUEUE can be set.
PAUSE_FAILED_MARKER = "<!-- queue: pause failed, milestone {} -->"
RED_MAIN_MARKER = "<!-- queue: CI failed on main, {} -->"
PHASE_MESSAGE = (
    "Phase complete. Review it, then set AUTO_QUEUE to true to continue.\n\n"
    "Setting the variable starts nothing by itself: then run "
    "`gh workflow run queue.yml`."
)
DEPENDS_HEADING_RE = re.compile(r"^#{1,6}[ \t]*depends on[ \t]*:?[ \t]*$", re.I)
DEPENDS_LINE_RE = re.compile(
    r"^[ \t]*(?:\*\*)?depends on(?::\*\*|\*\*:|:)[ \t]*(.*)$", re.IGNORECASE
)
DEPENDS_VALUE_RE = re.compile(rf"^(?:none|#{ID}(?:[ \t]*,[ \t]*#{ID})*)$", re.I)
HEADING_RE = re.compile(r"^#{1,6}[ \t]")
CLOSING_RE = re.compile(
    r"\b(close[sd]?|fix(?:e[sd])?|resolve[sd]?)(\s*:?\s+)#(\d+)", re.IGNORECASE
)
# merge: a pull request with one of these labels, or whose issue has one, is merged
# by a person.
MERGE_HOLD_LABELS = {"needs-human", "hold"}
# A change to these files changes the dependencies, so a person reviews it.
DEPENDENCY_FILES = {"pyproject.toml", "uv.lock"}
# The CI job that must pass; branch protection requires it too.
REQUIRED_CHECK = "test"
CHECK_PASSED = {"success", "neutral", "skipped"}
# Codex answers a clean review with a comment, not a review.
CODEX_CLEAN_RE = re.compile(r"Codex Review: Didn['’]t find any major issues")
CODEX_REVIEWED_RE = re.compile(r"Reviewed commit:\**\s*`([0-9a-f]{7,40})`")
ISSUE_BRANCH_RE = re.compile(rf"^claude/issue-({ID})-")


class Stop(Exception):
    """A reason to post nothing more. Not an error."""


# Helpers


def fail(message):
    print(f"::error::{message}")
    sys.exit(1)


def notice(message):
    print(f"::notice::{message}")


def env(name, default=None):
    value = os.environ.get(name, default)
    if value is None:
        fail(f"{name} is not set.")
    return value


def set_output(name, value):
    value = str(value).replace("\n", " ")
    print(f"{name}={value}")
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as out:
            out.write(f"{name}={value}\n")


def run(cmd, *, check=True, timeout=None, input_text=None, text=True, extra_env=None):
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=text,
        timeout=timeout,
        input=input_text,
        check=False,
        env={**os.environ, **extra_env} if extra_env else None,
    )
    if check and result.returncode != 0:
        stderr = result.stderr if text else os.fsdecode(result.stderr)
        fail(f"{' '.join(cmd[:3])} failed: {stderr.strip()[-500:]}")
    return result


def run_check(cmd):
    """Run a check that may fail or hang; return (exit code, output)."""
    try:
        result = run(cmd, check=False, timeout=CHECK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return 124, f"Timed out after {CHECK_TIMEOUT} seconds."
    return result.returncode, result.stdout + result.stderr


def gh_json(*args):
    return json.loads(run(["gh", *args]).stdout or "null")


def gh_list(path):
    """Every item of a GitHub list endpoint, from all of its pages.

    Depending on its version, gh --paginate prints the pages either merged into one
    JSON array or as one array per page. Both are read here.
    """
    output = run(["gh", "api", "--paginate", path]).stdout
    decoder = json.JSONDecoder()
    items, index = [], 0
    while True:
        while index < len(output) and output[index].isspace():
            index += 1
        if index == len(output):
            return items
        page, index = decoder.raw_decode(output, index)
        if not isinstance(page, list):
            fail(f"gh api {path} did not return a list.")
        items.extend(page)


def git(*args, check=True):
    return run(["git", *args], check=check).stdout.strip()


def read_small(path, limit=64):
    """Read a short value written by another job. Treat it as untrusted."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read(limit).strip()
    except FileNotFoundError:
        fail(f"{path} is missing.")


def require(pattern, value, what):
    if not pattern.match(value):
        fail(f"{what} is not valid: {value[:80]!r}")
    return value


def branch_name(number, title):
    """claude/issue-<n>-<short-title>, safe for git and readable."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    slug = slug[:40].rstrip("-") or "change"
    return f"{BRANCH_PREFIX}issue-{number}-{slug}"


def protected_paths(paths):
    """Paths the agents may never change: workflows, Claude settings, rule files."""
    return [
        path
        for path in paths
        if path == ".github"
        or path.startswith(".github/")
        or path.startswith(".claude/settings")
        or path.rsplit("/", 1)[-1].lower() in RULE_FILES
    ]


def changed_paths(base):
    """Every path changed since base, exactly as stored.

    Without -z, git quotes and escapes names with unusual characters, such as
    "caf\\303\\251/AGENTS.md", and the protected-path checks would not match them.
    With -z the names are raw and NUL-separated. A rename lists both of its paths.
    """
    result = run(
        ["git", "diff", "--name-only", "-z", "--no-renames", f"{base}..HEAD"],
        text=False,
    )
    return os.fsdecode(result.stdout).split("\0")[:-1]


def sanitize(text, limit):
    """Make agent-written text safe for a PR body: no @mentions, no closing keywords."""
    text = MENTION_RE.sub("@​", text)
    text = CLOSING_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}issue {m.group(3)}", text)
    if len(text) > limit:
        text = text[:limit].rstrip() + "\n\n(cut)"
    return text


def strip_html_comments(text):
    return re.sub(r"<!--.*?-->", "", text or "", flags=re.DOTALL).strip()


def one_line(name):
    """A file name on one line, for logs and files: line breaks escaped.

    Claude chooses the names. A raw line break could start a workflow command
    such as ::error:: in the log, or split one name into two in dropped.txt.
    """
    return name.replace("\r", "\\r").replace("\n", "\\n")


# detect


def cmd_detect():
    reviewer = env("REVIEWER")
    if reviewer != CODEX_BOT:
        notice(f"The review is by {reviewer}, not Codex. Nothing to do.")
        set_output("findings", 0)
        return
    repo = env("REPO")
    pr = require(ID_RE, env("PR_NUMBER"), "PR_NUMBER")
    review_id = require(ID_RE, env("REVIEW_ID"), "REVIEW_ID")
    sha = require(SHA_RE, env("REVIEWED_SHA"), "REVIEWED_SHA")
    comments = gh_list(
        f"repos/{repo}/pulls/{pr}/reviews/{review_id}/comments?per_page=100"
    )
    findings = len(comments)
    set_output("findings", findings)
    if not findings:
        notice("The Codex review has no inline findings. Nothing to fix.")
        return
    out = Path(env("OUT_DIR"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "pr-number.txt").write_text(pr + "\n")
    (out / "review-id.txt").write_text(review_id + "\n")
    (out / "reviewed-sha.txt").write_text(sha + "\n")
    print(f"Codex review {review_id} on {sha} has {findings} inline findings.")


# plan-fix


def count_round(comments, reviews, review_id, reviewed_sha):
    """The round of this review: earlier reviewed commits with Codex findings, plus one.

    A commit counts once, however many Codex reviews it got, so a repeated review of the
    same commit does not use up a round.
    """
    codex_commits = {
        r["id"]: r["commit_id"] for r in reviews if r["user"]["login"] == CODEX_BOT
    }
    earlier = {
        codex_commits[c["pull_request_review_id"]]
        for c in comments
        if c["user"]["login"] == CODEX_BOT
        and c.get("pull_request_review_id") in codex_commits
        and c["pull_request_review_id"] < review_id
    }
    earlier.discard(reviewed_sha)
    return len(earlier) + 1


def findings_markdown(pr, review, findings, round_):
    lines = [
        "# Codex review findings",
        "",
        f"Pull request #{pr['number']}, branch {pr['head']['ref']}, reviewed commit "
        f"{review['commit_id']}, round {round_} of {LAST_FIX_ROUND + 1}.",
        "",
        "## Review summary",
        "",
        strip_html_comments(review.get("body")) or "(none)",
        "",
        "## Findings",
    ]
    for number, comment in enumerate(findings, start=1):
        line = comment.get("line") or comment.get("original_line") or "?"
        lines += [
            "",
            f"### {number}. {comment['path']}, line {line}",
            "",
            strip_html_comments(comment.get("body")),
        ]
    return "\n".join(lines) + "\n"


def plan_fix():
    repo = env("REPO")
    input_dir = Path(env("INPUT_DIR"))
    pr_number = require(ID_RE, read_small(input_dir / "pr-number.txt"), "pr-number.txt")
    review_id = int(
        require(ID_RE, read_small(input_dir / "review-id.txt"), "review-id.txt")
    )
    sha = require(
        SHA_RE, read_small(input_dir / "reviewed-sha.txt"), "reviewed-sha.txt"
    )
    run_sha = require(SHA_RE, env("RUN_HEAD_SHA"), "RUN_HEAD_SHA")
    if sha != run_sha:
        fail(f"The artifact names {sha}, but the run was for {run_sha}.")

    # Everything below comes from the GitHub API, not from the artifact.
    review = gh_json("api", f"repos/{repo}/pulls/{pr_number}/reviews/{review_id}")
    if review["user"]["login"] != CODEX_BOT:
        fail(f"Review {review_id} is by {review['user']['login']}, not Codex.")
    if review["commit_id"] != sha:
        fail(f"Review {review_id} is on {review['commit_id']}, not {sha}.")

    pr = gh_json("api", f"repos/{repo}/pulls/{pr_number}")
    if pr["head"]["ref"] != env("RUN_HEAD_BRANCH"):
        fail(f"PR #{pr_number} is on {pr['head']['ref']}, not the run's branch.")
    if (pr["head"]["repo"] or {}).get("full_name") != repo:
        raise Stop("The pull request comes from a fork.")
    if pr["state"] != "open":
        raise Stop("The pull request is closed.")
    if pr["draft"]:
        raise Stop("The pull request is a draft.")
    if not pr["head"]["ref"].startswith(BRANCH_PREFIX):
        raise Stop("Claude did not open this pull request (no claude/ branch).")
    if any(label["name"] == "needs-human" for label in pr["labels"]):
        raise Stop("The pull request is labeled needs-human.")
    if pr["head"]["sha"] != sha:
        raise Stop(f"The head moved to {pr['head']['sha']}: a newer review is coming.")

    # All pages of both lists: a long review history must not hide the latest
    # findings or earlier rounds.
    comments = gh_list(f"repos/{repo}/pulls/{pr_number}/comments?per_page=100")
    findings = [
        c
        for c in comments
        if c.get("pull_request_review_id") == review_id
        and c["user"]["login"] == CODEX_BOT
    ]
    if not findings:
        raise Stop("The Codex review has no inline findings.")
    reviews = gh_list(f"repos/{repo}/pulls/{pr_number}/reviews?per_page=100")
    if any(
        r["id"] > review_id
        and r["user"]["login"] == CODEX_BOT
        and r["commit_id"] == sha
        and r.get("state") != "PENDING"
        for r in reviews
    ):
        raise Stop("A newer Codex review superseded this review on the same commit.")
    round_ = count_round(comments, reviews, review_id, sha)

    set_output("pr_number", pr_number)
    set_output("head_sha", sha)
    set_output("head_ref", pr["head"]["ref"])
    set_output("round", round_)

    if round_ > LAST_FIX_ROUND:
        # GH_TOKEN is the workflow's own token here (claude-fix.yml, job plan), so both
        # come from github-actions[bot]. The comment is what notifies the owner: adding
        # a label alone notifies no one. The label goes first, so the loop stops even
        # if the comment fails.
        gh_json(
            "api",
            "--method",
            "POST",
            f"repos/{repo}/issues/{pr_number}/labels",
            "-f",
            "labels[]=needs-human",
        )
        gh_json(
            "api",
            "--method",
            "POST",
            f"repos/{repo}/issues/{pr_number}/comments",
            "-f",
            f"body={GIVE_UP_MESSAGE}",
        )
        notice(
            f"Round {round_} still has findings. Added needs-human and a comment;"
            " the loop stops."
        )
        return "needs-human"
    if env("AUTO_FIX", "") != "true":
        notice(f"Round {round_}: AUTO_FIX is not \"true\", so Claude does not fix it.")
        return "off"
    out = Path(env("OUT_DIR"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "findings.md").write_text(findings_markdown(pr, review, findings, round_))
    print(f"Round {round_}: Claude fixes {len(findings)} findings on PR #{pr_number}.")
    return "fix"


def cmd_plan_fix():
    try:
        action = plan_fix()
    except Stop as stop:
        notice(f"{stop} Nothing more is posted.")
        action = "stop"
    set_output("action", action)


# finish


def drop_leftovers():
    """Throw away everything Claude did not commit; return those paths.

    Only Claude's own commits are published: uncommitted changes, staged or not,
    and untracked files are dropped. Files git ignores, such as .venv/, stay.
    _task/ stays even if one of Claude's commits stopped ignoring it.
    """
    tracked = run(
        ["git", "diff", "--name-only", "-z", "--no-renames", "HEAD"], text=False
    )
    git("reset", "-q", "--hard", "HEAD")
    keep = f"/{TASK_DIR}/"
    untracked = run(
        ["git", "ls-files", "-z", "--others", "--exclude-standard", "--exclude", keep],
        text=False,
    )
    git("clean", "-q", "-f", "-d", "-e", keep)
    return sorted(set(os.fsdecode(tracked.stdout + untracked.stdout).split("\0")[:-1]))


def cmd_finish():
    base = require(SHA_RE, env("BASE_SHA"), "BASE_SHA")
    out = Path(env("OUT_DIR"))
    out.mkdir(parents=True, exist_ok=True)
    if not git("config", "user.email", check=False):
        git("config", "user.name", "claude[bot]")
        git("config", "user.email", "claude[bot]@users.noreply.github.com")
    summary = Path(TASK_DIR) / "summary.md"
    summary_text = ""
    if summary.is_file():
        summary_text = summary.read_text(errors="replace")[:4000]

    dropped = [one_line(name) for name in drop_leftovers()]
    # Always written, so a file Claude placed in OUT_DIR cannot stand in for it.
    (out / "dropped.txt").write_text("".join(f"{name}\n" for name in dropped))
    if dropped:
        more = f" and {len(dropped) - 20} more" if len(dropped) > 20 else ""
        notice(
            f"Dropped {len(dropped)} files Claude did not commit: "
            f"{', '.join(dropped[:20])}{more}."
        )

    results = [("uv lock", *run_check(["uv", "lock"]))]
    if results[0][1] == 0 and git("status", "--porcelain", "uv.lock"):
        git("add", "uv.lock")
        git("commit", "-q", "-m", "Update uv.lock")
    results.append(("ruff", *run_check(["uv", "run", "ruff", "check", "."])))
    results.append(("pytest", *run_check(["uv", "run", "pytest"])))

    rows = ["| Check | Result |", "| --- | --- |"]
    for name, code, output in results:
        rows.append(f"| {name} | {'pass' if code == 0 else f'fail (exit {code})'} |")
        (out / f"{name.replace(' ', '-')}.txt").write_text(output[-200_000:])
    (out / "checks.md").write_text("\n".join(rows) + "\n")
    print("\n".join(rows))

    changed = changed_paths(base)
    refused = protected_paths(changed)
    if refused:
        fail(f"Refused: the change touches {', '.join(refused)}.")
    if not changed:
        notice("Claude changed nothing.")
        set_output("changed", "false")
        return
    patch = run(
        ["git", "format-patch", "--binary", "--stdout", f"{base}..HEAD"], text=False
    )
    (out / "changes.patch").write_bytes(patch.stdout)
    (out / "base-sha.txt").write_text(base + "\n")
    if summary_text:
        (out / "summary.md").write_text(summary_text)
    set_output("changed", "true")


# publish-pr and push-fix


def apply_patch(input_dir, base):
    patch = input_dir / "changes.patch"
    if not patch.is_file() or not patch.stat().st_size:
        fail("The patch is empty: Claude changed nothing.")
    git("config", "user.name", "claude[bot]")
    git("config", "user.email", "claude[bot]@users.noreply.github.com")
    result = run(["git", "am", "--3way", "--keep-cr", str(patch)], check=False)
    if result.returncode:
        run(["git", "am", "--abort"], check=False)
        fail(f"The patch does not apply: {result.stderr.strip()[-500:]}")
    changed = changed_paths(base)
    refused = protected_paths(changed)
    if refused:
        fail(f"Refused: the change touches {', '.join(refused)}.")
    return changed


def dropped_list(input_dir):
    """The files finish dropped, as Markdown bullets safe for a PR body, or ""."""
    path = input_dir / "dropped.txt"
    if not path.is_file():
        return ""
    names = [name for name in path.read_text(errors="replace").splitlines() if name]
    lines = [
        f"- `{sanitize(name.replace('`', chr(39)), 300)}`"
        for name in names[:MAX_DROPPED]
    ]
    if len(names) > MAX_DROPPED:
        lines.append(f"- and {len(names) - MAX_DROPPED} more")
    return "\n".join(lines)


def remote_git(repo, command, *args, check=True):
    """Run a git command against GitHub with PUSH_TOKEN in a header.

    The token never goes into the URL or the git config. It also works when the
    repository is private.
    """
    token = env("PUSH_TOKEN")
    header = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    print(f"::add-mask::{header}")
    auth = f"http.https://github.com/.extraheader=AUTHORIZATION: basic {header}"
    url = f"https://github.com/{repo}.git"
    return run(["git", "-c", auth, command, url, *args], check=check)


def push(repo, branch):
    remote_git(repo, "push", f"HEAD:refs/heads/{branch}")


def cmd_publish_pr():
    repo = env("REPO")
    number = require(ID_RE, env("ISSUE_NUMBER"), "ISSUE_NUMBER")
    title = env("ISSUE_TITLE").strip()[:200] or f"Issue {number}"
    input_dir = Path(env("INPUT_DIR"))
    base = require(SHA_RE, read_small(input_dir / "base-sha.txt"), "base-sha.txt")
    ancestor = run(["git", "merge-base", "--is-ancestor", base, "HEAD"], check=False)
    if ancestor.returncode:
        fail(f"{base} is not a commit on main.")

    branch = branch_name(number, title)
    if remote_git(repo, "ls-remote", "--heads", f"refs/heads/{branch}").stdout.strip():
        fail(f"The branch {branch} already exists. Delete it to try the issue again.")
    git("checkout", "-q", "-B", branch, base)
    changed = apply_patch(input_dir, base)
    push(repo, branch)

    def part(name, limit):
        path = input_dir / name
        if not path.is_file():
            return ""
        return sanitize(path.read_text(errors="replace").strip(), limit)

    body = "\n".join(
        [
            f"Closes #{number}.",
            "",
            "## Summary from Claude",
            "",
            part("summary.md", 3000) or "(Claude wrote no summary.)",
            "",
            "## Checks run by the workflow",
            "",
            part("checks.md", 2000) or "(no results)",
            "",
            f"Files changed: {len(changed)}. Run: {env('RUN_URL')}",
        ]
    )
    dropped = dropped_list(input_dir)
    if dropped:
        body += f"\n\n{DROPPED_HEADING}\n\n{DROPPED_INTRO}\n\n{dropped}\n"
    url = run(
        [
            "gh", "pr", "create", "--repo", repo, "--base", "main",
            "--head", branch, "--title", title, "--body-file", "-",
        ],
        input_text=body,
    ).stdout.strip()
    print(f"Opened {url}")
    # Codex reviews a pull request only when asked.
    run(["gh", "pr", "comment", url, "--body", "@codex review"])
    run(
        ["gh", "issue", "edit", number, "--repo", repo]
        + ["--remove-label", "implement-ready"]
    )
    set_output("pr_url", url)


def cmd_push_fix():
    repo = env("REPO")
    pr = require(ID_RE, env("PR_NUMBER"), "PR_NUMBER")
    head = require(SHA_RE, env("HEAD_SHA"), "HEAD_SHA")
    branch = require(BRANCH_RE, env("HEAD_REF"), "HEAD_REF")
    input_dir = Path(env("INPUT_DIR"))
    if read_small(input_dir / "base-sha.txt") != head:
        fail("The patch was not made on the reviewed commit.")
    pull = gh_json("api", f"repos/{repo}/pulls/{pr}")
    current = pull["head"]["sha"]
    if current != head:
        notice(f"The head moved to {current}. Nothing is pushed.")
        return
    remote_git(repo, "fetch", "-q", "--no-tags", f"refs/heads/{branch}")
    if git("rev-parse", "FETCH_HEAD") != head:
        notice("The branch moved. Nothing is pushed.")
        return
    git("checkout", "-q", "-B", branch, head)
    apply_patch(input_dir, head)
    push(repo, branch)
    short = git("rev-parse", "--short", "HEAD")
    print(f"Pushed {short} to {branch}.")
    run(["gh", "pr", "comment", pr, "--repo", repo, "--body", "@codex review"])
    dropped = dropped_list(input_dir)
    if dropped:
        add_dropped_to_body(repo, pr, pull.get("body") or "", short, dropped)


def add_dropped_to_body(repo, pr, body, commit, dropped):
    """List a fix's dropped files under "Dropped files" in the PR body.

    This runs after the fix is pushed and Codex is asked to review, so a failure
    here leaves a warning and does not stop the loop.
    """
    if DROPPED_HEADING not in body:
        body = f"{body.rstrip()}\n\n{DROPPED_HEADING}\n\n{DROPPED_INTRO}\n"
    body = f"{body.rstrip()}\n\nFix `{commit}`:\n\n{dropped}\n"
    result = run(
        ["gh", "api", "--method", "PATCH", f"repos/{repo}/pulls/{pr}", "--input", "-"],
        check=False,
        input_text=json.dumps({"body": body}),
    )
    if result.returncode:
        print(
            "::warning::Could not list the dropped files in the pull request body: "
            f"{result.stderr.strip()[-300:]}"
        )


# queue


def parse_depends(body):
    """The issues an issue depends on: a list of numbers, [] for "None", or None.

    The line is either the only content of a "## Depends on" section or a line
    "Depends on: ...". It must be "None" or issue numbers like "#5, #16". None is
    returned when there is no such line, more than one, or it says anything else.
    """
    lines = strip_html_comments((body or "").replace("\r\n", "\n")).split("\n")
    values = []
    for index, line in enumerate(lines):
        inline = DEPENDS_LINE_RE.match(line)
        if inline:
            values.append(inline.group(1).strip())
        elif DEPENDS_HEADING_RE.match(line):
            content = []
            for following in lines[index + 1 :]:
                if HEADING_RE.match(following):
                    break
                if following.strip():
                    content.append(following.strip())
            values.append(content[0] if len(content) == 1 else "")
    if len(values) != 1:
        return None
    value = values[0].removesuffix(".").strip()
    if not DEPENDS_VALUE_RE.match(value):
        return None
    return sorted({int(number) for number in re.findall(r"[0-9]+", value)})


def queue_order(issue):
    """Milestone order (by milestone number, none last), then issue number."""
    milestone = issue.get("milestone") or {}
    return (milestone.get("number", float("inf")), issue["number"])


def bot_gh(*args):
    """gh with the workflow's own token: comments come from github-actions[bot]."""
    result = run(["gh", *args], extra_env={"GH_TOKEN": env("BOT_TOKEN")})
    return json.loads(result.stdout or "null")


def has_marker(repo, number, marker):
    """The queue already left this marker on the issue or pull request."""
    return any(
        c["user"]["login"] == QUEUE_BOT and marker in (c.get("body") or "")
        for c in gh_list(f"repos/{repo}/issues/{number}/comments?per_page=100")
    )


def last_merged_pull(repo, closes=None):
    """The most recently merged pull request into main; with closes, one that closed
    that issue. None when there is none among the last 100 closed."""
    pulls = gh_json(
        "api",
        f"repos/{repo}/pulls?state=closed&base=main&sort=updated&direction=desc"
        "&per_page=100",
    )
    merged = [p for p in pulls or [] if p.get("merged_at")]
    if closes is not None:
        merged = [
            p
            for p in merged
            if any(
                int(m.group(3)) == closes
                for m in CLOSING_RE.finditer(p.get("body") or "")
            )
        ]
    return max(merged, key=lambda p: p["merged_at"], default=None)


def main_ci(repo):
    """The latest CI run on main's head: (passed, waiting or failed, sha, run)."""
    branch = gh_json("api", f"repos/{repo}/branches/main")
    sha = require(SHA_RE, branch["commit"]["sha"], "main's head commit")
    found = bot_gh(
        "api",
        f"repos/{repo}/actions/workflows/{CI_WORKFLOW}/runs?branch=main&event=push"
        f"&head_sha={sha}&per_page=20",
    )
    runs = sorted(found.get("workflow_runs") or [], key=lambda r: r["id"])
    if not runs:
        return "waiting", sha, None
    latest = runs[-1]  # a re-run keeps its id and updates its result
    if latest["status"] != "completed":
        return "waiting", sha, latest
    return ("passed" if latest["conclusion"] == "success" else "failed"), sha, latest


def report_red_main(repo, sha, ci_run):
    """Say once, on the last merged pull request, that CI failed on main."""
    print(f"::warning::CI failed on main at {sha[:10]}. Nothing new starts.")
    pull = last_merged_pull(repo)
    if pull is None:
        return
    marker = RED_MAIN_MARKER.format(sha)
    if has_marker(repo, pull["number"], marker):
        print(f"The failure is already reported on #{pull['number']}.")
        return
    bot_gh(
        "api",
        "--method",
        "POST",
        f"repos/{repo}/issues/{pull['number']}/comments",
        "-f",
        f"body={marker}\nCI failed on main at {sha[:10]}: {ci_run['html_url']}\n\n"
        "The queue starts no new issue until CI on main passes. Fix main, or re-run CI "
        "if the failure was a fluke; the queue continues when CI on main passes.",
    )
    notice(f"Reported the failure on #{pull['number']}.")


def milestone_number(issue):
    return (issue.get("milestone") or {}).get("number")


def mark_next_phase_manual(repo, open_issues, done):
    """Add manual to the open issues of the first milestone after the one numbered
    done that has open issues. Returns (marked, not marked, already manual), as issue
    numbers. An issue that already has manual is left alone, so the owner can remove
    manual from exactly the issues the queue marked.

    Uses the workflow's own token: AGENT_PAT may be what is broken.
    """
    later = [n for i in open_issues if (n := milestone_number(i)) and n > done]
    marked, failed, already = [], [], []
    for issue in open_issues:
        if not later or milestone_number(issue) != min(later):
            continue
        if any(label["name"] == "manual" for label in issue.get("labels") or []):
            already.append(issue["number"])
            continue
        result = run(
            ["gh", "api", "--method", "POST"]
            + [f"repos/{repo}/issues/{issue['number']}/labels"]
            + ["-f", "labels[]=manual"],
            check=False,
            extra_env={"GH_TOKEN": env("BOT_TOKEN")},
        )
        (marked if result.returncode == 0 else failed).append(issue["number"])
    return marked, failed, already


def numbers(items):
    return ", ".join(f"#{n}" for n in items)


def pause_failed(repo, milestone, target, open_issues, stderr):
    """AUTO_QUEUE could not be set to false, so the queue cannot pause. Fail closed:
    mark the next phase manual, say why on the phase's last pull request, and fail
    the job.

    A failed label does not stop the comment, and nothing here lets the job pass.
    """
    errors = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    reason = sanitize(errors[-1] if errors else "no error message", 300)
    reason = reason.replace("`", "'")
    marked, failed, already = mark_next_phase_manual(
        repo, open_issues, milestone["number"]
    )
    report = [f"Could not set AUTO_QUEUE to false: {reason}."]
    if marked:
        report.append(f"Added manual to {numbers(marked)}.")
    if failed:
        report.append(f"Could not add manual to {numbers(failed)}.")

    marker = PAUSE_FAILED_MARKER.format(milestone["number"])
    if has_marker(repo, target, marker):
        report.append(f"The failure is already reported on #{target}.")
        fail(" ".join(report))
    lines = [
        f"The queue could not pause after {milestone['title']}: setting AUTO_QUEUE"
        f" to false failed with `{reason}`."
    ]
    if marked:
        lines.append(
            "So that nothing in the next phase starts, it added `manual` to"
            f" {numbers(marked)}."
        )
    elif not failed and not already:
        lines.append("No later phase has open issues, so no issue was marked.")
    if failed:
        lines.append(f"It could not add `manual` to {numbers(failed)}: add it by hand.")
    if already:
        lines.append(f"{numbers(already)} already had `manual` and keep it.")
    lines.append(
        'To fix it, give AGENT_PAT "Variables: Read and write" and run'
        " `gh workflow run queue.yml`: the queue then pauses as usual. Until then,"
        " every queue run fails."
    )
    if marked or failed:
        lines.append(
            "To continue after your review, remove `manual` from exactly"
            f" {numbers(marked + failed)}, set AUTO_QUEUE to true and run"
            " `gh workflow run queue.yml`."
        )
    posted = run(
        ["gh", "api", "--method", "POST", f"repos/{repo}/issues/{target}/comments"]
        + ["-f", "body=" + marker + "\n" + "\n\n".join(lines)],
        check=False,
        extra_env={"GH_TOKEN": env("BOT_TOKEN")},
    )
    if posted.returncode == 0:
        report.append(f"Commented on #{target}.")
    else:
        report.append(f"Could not comment on #{target}.")
    fail(" ".join(report))


def pause_after_phase(repo, open_issues):
    """Pause the queue once when the milestone of the last closed issue is done.

    Returns True when the queue pauses. The comment's marker records that the owner
    was told, so the queue goes on once AUTO_QUEUE is true again.
    """
    closed = [
        i
        for i in gh_json(
            "api",
            f"repos/{repo}/issues?state=closed&sort=updated&direction=desc"
            "&per_page=100",
        )
        or []
        if "pull_request" not in i and i.get("milestone") and i.get("closed_at")
    ]
    if not closed:
        return False
    last = max(closed, key=lambda i: i["closed_at"])
    milestone = last["milestone"]
    if any(
        (i.get("milestone") or {}).get("number") == milestone["number"]
        for i in open_issues
    ):
        return False
    pull = last_merged_pull(repo, closes=last["number"])
    target = pull["number"] if pull else last["number"]
    marker = PHASE_MARKER.format(milestone["number"])
    if has_marker(repo, target, marker):
        return False
    # The variable first: if setting it fails, no comment says the queue paused, and
    # the next run tries again. Until then the queue fails closed (pause_failed).
    result = run(
        ["gh", "api", "--method", "PATCH"]
        + [f"repos/{repo}/actions/variables/AUTO_QUEUE"]
        + ["-f", "name=AUTO_QUEUE", "-f", "value=false"],
        check=False,
    )
    if result.returncode != 0:
        pause_failed(repo, milestone, target, open_issues, result.stderr)
    bot_gh(
        "api",
        "--method",
        "POST",
        f"repos/{repo}/issues/{target}/comments",
        "-f",
        f"body={marker}\n{PHASE_MESSAGE}",
    )
    notice(
        f"{milestone['title']} is complete. Set AUTO_QUEUE to false and commented on"
        f" #{target}. Nothing new starts."
    )
    set_output("paused", milestone["number"])
    return True


def cmd_queue():
    """Add implement-ready to the next ready issue, if nothing else is in progress,
    CI on main passed, and no phase just finished."""
    repo = env("REPO")
    items = gh_list(f"repos/{repo}/issues?state=open&per_page=100")
    issues = sorted((i for i in items if "pull_request" not in i), key=queue_order)
    open_numbers = {item["number"] for item in items}

    def labels(issue):
        return {label["name"] for label in issue.get("labels") or []}

    started = [i["number"] for i in issues if "implement-ready" in labels(i)]
    if started:
        notice(f"Issue #{started[0]} has implement-ready. Nothing new starts.")
        return
    for pull in gh_list(f"repos/{repo}/pulls?state=open&per_page=100"):
        head = pull.get("head") or {}
        same_repo = (head.get("repo") or {}).get("full_name") == repo
        if same_repo and head.get("ref", "").startswith(BRANCH_PREFIX):
            number = pull["number"]
            notice(f"Claude's pull request #{number} is open. Nothing new starts.")
            return

    ci, sha, ci_run = main_ci(repo)
    if ci == "waiting":
        notice(
            f"CI on main ({sha[:10]}) has not finished. The queue runs again when it"
            " does."
        )
        return
    if ci == "failed":
        report_red_main(repo, sha, ci_run)
        return
    if pause_after_phase(repo, issues):
        return

    states = {}

    def state(number):
        """open, closed, or None when the issue does not exist."""
        if number in open_numbers:
            return "open"
        if number not in states:
            result = run(["gh", "api", f"repos/{repo}/issues/{number}"], check=False)
            found = result.returncode == 0
            states[number] = json.loads(result.stdout).get("state") if found else None
        return states[number]

    ready = []
    for issue in issues:
        number = issue["number"]
        if issue.get("author_association") not in QUEUE_AUTHORS:
            print(f"#{number}: skipped, not opened by the owner or a collaborator.")
            continue
        skip = sorted(labels(issue) & QUEUE_SKIP_LABELS)
        if skip:
            print(f"#{number}: skipped, labeled {', '.join(skip)}.")
            continue
        depends = parse_depends(issue.get("body"))
        if depends is None:
            print(f"::warning::#{number}: skipped, its Depends on line cannot be read.")
            continue
        missing = [d for d in depends if state(d) is None]
        if missing:
            names = ", ".join(f"#{d}" for d in missing)
            print(f"::warning::#{number}: skipped, it depends on {names}, not found.")
            continue
        waiting = [d for d in depends if state(d) != "closed"]
        if waiting:
            print(f"#{number}: waits for {', '.join(f'#{d}' for d in waiting)}.")
            continue
        print(f"#{number}: ready.")
        ready.append(number)
    if not ready:
        notice("No issue is ready. Nothing new starts.")
        return
    run(
        ["gh", "api", "--method", "POST", f"repos/{repo}/issues/{ready[0]}/labels"]
        + ["-f", "labels[]=implement-ready"]
    )
    notice(f"Started issue #{ready[0]}: added implement-ready.")
    set_output("started", ready[0])


# merge


def is_claude_pull(pull, repo):
    """Opened by the loop: from this repository, on a claude/ branch, by the owner."""
    head = pull.get("head") or {}
    return (
        (head.get("repo") or {}).get("full_name") == repo
        and head.get("ref", "").startswith(BRANCH_PREFIX)
        and (pull.get("user") or {}).get("login") == repo.split("/")[0]
    )


def codex_passed(repo, number, head):
    """Codex's clean comment names this head, and Codex has no findings on it."""
    comments = gh_list(f"repos/{repo}/issues/{number}/comments?per_page=100")
    clean = False
    for comment in comments:
        body = comment.get("body") or ""
        if comment["user"]["login"] != CODEX_BOT or not CODEX_CLEAN_RE.search(body):
            continue
        reviewed = CODEX_REVIEWED_RE.search(body)
        if reviewed and head.startswith(reviewed.group(1)):
            clean = True
    if not clean:
        raise Stop(f"Codex has not passed {head[:10]}.")
    reviews = {
        r["id"]
        for r in gh_list(f"repos/{repo}/pulls/{number}/reviews?per_page=100")
        if r["user"]["login"] == CODEX_BOT and r["commit_id"] == head
    }
    if reviews and any(
        c.get("pull_request_review_id") in reviews and c["user"]["login"] == CODEX_BOT
        for c in gh_list(f"repos/{repo}/pulls/{number}/comments?per_page=100")
    ):
        raise Stop(f"Codex has inline findings on {head[:10]}.")


def checks_passed(repo, head):
    """Every check on this head finished and passed, and the CI job is one of them."""
    runs = gh_json("api", f"repos/{repo}/commits/{head}/check-runs?per_page=100")
    latest = {}
    for check in sorted(runs.get("check_runs") or [], key=lambda c: c["id"]):
        latest[check["name"]] = check  # a re-run replaces the earlier result
    if REQUIRED_CHECK not in latest:
        raise Stop(f"CI has not run on {head[:10]}.")
    waiting = sorted(n for n, c in latest.items() if c["status"] != "completed")
    if waiting:
        raise Stop(f"Waiting for {', '.join(waiting)}.")
    failed = sorted(n for n, c in latest.items() if c["conclusion"] not in CHECK_PASSED)
    if latest[REQUIRED_CHECK]["conclusion"] != "success":
        failed = sorted(set(failed) | {REQUIRED_CHECK})
    if failed:
        raise Stop(f"Failed: {', '.join(failed)}.")
    status = gh_json("api", f"repos/{repo}/commits/{head}/status")
    if status.get("total_count") and status.get("state") != "success":
        raise Stop(f"The commit status is {status.get('state')}.")


def open_claude_pull(repo, number):
    """(pull request, head sha) of an open, ready, unheld Claude pull; else Stop."""
    pr = gh_json("api", f"repos/{repo}/pulls/{number}")
    if pr["state"] != "open":
        raise Stop("It is closed.")
    if pr["draft"]:
        raise Stop("It is a draft.")
    if not is_claude_pull(pr, repo):
        raise Stop("It is not Claude's pull request.")
    head = require(SHA_RE, pr["head"]["sha"], "The head commit")
    labels = {label["name"] for label in pr["labels"]}
    issue = ISSUE_BRANCH_RE.match(pr["head"]["ref"])
    if issue:
        found = gh_json("api", f"repos/{repo}/issues/{issue.group(1)}")
        labels |= {label["name"] for label in found.get("labels") or []}
    hold = sorted(labels & MERGE_HOLD_LABELS)
    if hold:
        raise Stop(f"Labeled {', '.join(hold)}.")
    return pr, head


def merge_pull(repo, number):
    """Merge one pull request if Codex and every check passed it; else raise Stop."""
    pr, head = open_claude_pull(repo, number)
    codex_passed(repo, number, head)
    checks_passed(repo, head)

    files = gh_list(f"repos/{repo}/pulls/{number}/files?per_page=100")
    names = {f["filename"] for f in files} | {
        f["previous_filename"] for f in files if f.get("previous_filename")
    }
    dependencies = sorted(names & DEPENDENCY_FILES)
    if dependencies:
        # The workflow's own token, so the label and comment come from
        # github-actions[bot] and GitHub notifies the owner; AGENT_PAT acts as the
        # owner, who is not notified of their own comments.
        bot_gh(
            "api",
            "--method",
            "POST",
            f"repos/{repo}/issues/{number}/labels",
            "-f",
            "labels[]=needs-human",
        )
        changed = " and ".join(f"`{name}`" for name in dependencies)
        bot_gh(
            "api",
            "--method",
            "POST",
            f"repos/{repo}/issues/{number}/comments",
            "-f",
            f"body=Not merged automatically: this pull request changes {changed}, so a"
            " person reviews its dependencies. Merge it by hand, or close it.",
        )
        notice(f"#{number} changes {', '.join(dependencies)}. Added needs-human.")
        return

    # sha= makes GitHub refuse the merge if the head moved after these checks.
    result = run(
        ["gh", "api", "--method", "PUT", f"repos/{repo}/pulls/{number}/merge"]
        + ["-f", "merge_method=squash", "-f", f"sha={head}"]
        + ["-f", f"commit_title={pr['title']} (#{number})"],
        check=False,
    )
    if result.returncode != 0:
        print(f"::warning::#{number}: GitHub refused the merge: {result.stderr[-300:]}")
        return
    notice(f"Merged #{number} at {head[:10]}: Codex and every check passed it.")
    set_output("merged", number)


def cmd_merge():
    """Merge each of Claude's open pull requests that Codex and every check passed."""
    repo = env("REPO")
    pulls = [
        p
        for p in gh_list(f"repos/{repo}/pulls?state=open&per_page=100")
        if is_claude_pull(p, repo)
    ]
    if not pulls:
        notice("No pull request from Claude is open. Nothing to merge.")
        return
    for pull in sorted(pulls, key=lambda p: p["number"]):
        try:
            merge_pull(repo, pull["number"])
        except Stop as stop:
            print(f"#{pull['number']}: not merged. {stop}")


# retry-review: Codex stopped at its usage limit

CODEX_LIMIT_RE = re.compile(r"reached your Codex usage limits")
CODEX_REQUEST_RE = re.compile(r"^\s*@codex review\s*$", re.I)
RETRY_FIRST_WAIT = 1800  # seconds after the limit message; doubles each time
RETRY_LAST_WAIT = 21600
RETRY_GIVE_UP = 12  # limit messages on one commit before a person is asked
GAVE_UP_MARKER = "<!-- retry-review: gave up on {} -->"


def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def current_time():
    """NOW (an ISO time) is for tests."""
    now = env("NOW", "")
    return parse_time(now) if now else datetime.now(timezone.utc)


def retry_review(repo, number):
    """Ask Codex again if it hit its usage limit on the head commit; else Stop."""
    pr, head = open_claude_pull(repo, number)
    try:
        codex_passed(repo, number, head)
    except Stop:
        pass  # not passed, or findings: told apart below
    else:
        raise Stop("Codex has already passed it.")
    if any(
        r["user"]["login"] == CODEX_BOT and r["commit_id"] == head
        for r in gh_list(f"repos/{repo}/pulls/{number}/reviews?per_page=100")
    ):
        raise Stop("Codex reviewed it, so its findings are the fix loop's job.")

    since = parse_time(
        gh_json("api", f"repos/{repo}/commits/{head}")["commit"]["committer"]["date"]
    )
    comments = gh_list(f"repos/{repo}/issues/{number}/comments?per_page=100")
    owner = repo.split("/")[0]
    limits = sorted(
        parse_time(c["created_at"])
        for c in comments
        if c["user"]["login"] == CODEX_BOT
        and CODEX_LIMIT_RE.search(c.get("body") or "")
        and parse_time(c["created_at"]) >= since
    )
    if not limits:
        raise Stop("Codex has not stopped at its usage limit on this commit.")
    if any(
        c["user"]["login"] == owner
        and CODEX_REQUEST_RE.match(c.get("body") or "")
        and parse_time(c["created_at"]) > limits[-1]
        for c in comments
    ):
        raise Stop("A review was requested after the last limit message.")

    if len(limits) > RETRY_GIVE_UP:
        marker = GAVE_UP_MARKER.format(head[:10])
        if not has_marker(repo, number, marker):
            bot_gh(
                "api", "--method", "POST", f"repos/{repo}/issues/{number}/labels",
                "-f", "labels[]=needs-human",
            )
            bot_gh(
                "api", "--method", "POST", f"repos/{repo}/issues/{number}/comments",
                "-f",
                f"body={marker}\nCodex stopped at its usage limit {len(limits)} times"
                " on this commit, so the automatic retries stop. Ask for a review"
                " again by hand once Codex has usage, then remove needs-human.",
            )
        raise Stop(f"Gave up after {len(limits)} limit messages.")
    wait = min(RETRY_FIRST_WAIT * 2 ** (len(limits) - 1), RETRY_LAST_WAIT)
    due = limits[-1].timestamp() + wait
    if current_time().timestamp() < due:
        raise Stop(f"Waiting {wait // 60} minutes after the last limit message.")
    checks_passed(repo, head)

    # AGENT_PAT: a review request must come from the owner's account.
    run(
        ["gh", "api", "--method", "POST", f"repos/{repo}/issues/{number}/comments"]
        + ["-f", "body=@codex review"]
    )
    notice(
        f"#{number}: asked Codex to review {head[:10]} again"
        f" ({len(limits)} limit messages)."
    )


def cmd_retry_review():
    """Ask Codex again on each of Claude's pull requests that Codex could not review."""
    repo = env("REPO")
    pulls = [
        p
        for p in gh_list(f"repos/{repo}/pulls?state=open&per_page=100")
        if is_claude_pull(p, repo)
    ]
    if not pulls:
        notice("No pull request from Claude is open. Nothing to retry.")
        return
    for pull in sorted(pulls, key=lambda p: p["number"]):
        try:
            retry_review(repo, pull["number"])
        except Stop as stop:
            print(f"#{pull['number']}: no retry. {stop}")


# limit and report: a Claude run that failed

# Texts that mean a usage limit was reached: USAGE_LIMIT_ERROR_PREFIXES in
# @anthropic-ai/claude-agent-sdk 0.3.337. The CLI's wording may change; an assistant
# message's error "rate_limit" does not depend on it.
USAGE_LIMIT_PREFIXES = (
    "You've hit your",
    "You've reached your",
    "You're out of usage credits",
    "Your org is out of usage · add funds to continue",
    "Your org is out of usage · contact your admin",
    "Your seat type doesn't include usage credits",
    "Your seat type doesn't include usage",
    "Your usage allocation has been disabled by your admin",
    "Your group's usage limit is set to $0",
    "Fable 5 requires usage credits",
    "You're out of extra usage",
    "Your seat type doesn't include extra usage",
)
EXECUTION_FILE = "claude-execution-output.json"  # claude-code-action's run log


def assistant_text(message):
    content = (message.get("message") or {}).get("content")
    if isinstance(content, str):
        return content.strip()
    blocks = content if isinstance(content, list) else []
    texts = [b.get("text") for b in blocks if isinstance(b, dict)]
    return " ".join(t for t in texts if isinstance(t, str)).strip()


def reset_time(value):
    """resetsAt as a UTC time; GitHub's runners and the owner may be in other zones."""
    seconds = value / 1000 if value > 1e12 else value
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def usage_limit(messages):
    """(limited, note) for the messages of a Claude run that failed.

    Only error-path text counts: an assistant message that carries an error, or a
    result with is_error. Claude's own words never do, however they read. A rejected
    rate_limit_event only gives the reset time: the run may have gone on with extra
    usage and failed for another reason.
    """
    limited, texts, resets = False, [], None
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict):
            continue
        kind = message.get("type")
        if kind == "assistant" and message.get("error"):
            text = assistant_text(message)
            at_limit = text.startswith(USAGE_LIMIT_PREFIXES)
            if message["error"] == "rate_limit" or at_limit:
                limited = True
                texts.append(text)
        elif kind == "result" and message.get("is_error") is True:
            text = message.get("result")
            text = text.strip() if isinstance(text, str) else ""
            if text.startswith(USAGE_LIMIT_PREFIXES):
                limited = True
                texts.append(text)
        elif kind == "rate_limit_event":
            info = message.get("rate_limit_info")
            info = info if isinstance(info, dict) else {}
            when = info.get("resetsAt")
            if info.get("status") == "rejected" and isinstance(when, int | float):
                resets = when
    if not limited:
        return False, ""
    note = []
    said = next((t for t in texts if t), "")
    if said:
        note.append(f'Claude said: "{one_line(said)[:200]}"')
    if resets is not None:
        try:
            note.append(f"The limit resets at {reset_time(resets)}")
        except (OverflowError, OSError, ValueError):
            pass
    return True, ". ".join(note)


def cmd_limit():
    """After a Claude step failed: did it stop at the usage limit? Never fails.

    Runs in the job that ran Claude, from the copy of this script made before Claude
    ran. The note is untrusted text: the report job reads it only from env.
    """
    path = os.environ.get("EXECUTION_FILE") or os.path.join(
        os.environ.get("RUNNER_TEMP", ""), EXECUTION_FILE
    )
    try:
        with open(path, encoding="utf-8") as file:
            messages = json.load(file)
    except (OSError, ValueError):
        messages = []
    limited, note = usage_limit(messages)
    set_output("limited", "true" if limited else "false")
    set_output("limit_note", note)
    if limited:
        notice(f"Claude stopped at the usage limit. {note}")


def comment_on(repo, number, body):
    gh_json(
        "api",
        "--method",
        "POST",
        f"repos/{repo}/issues/{number}/comments",
        "-f",
        f"body={body}",
    )


def cmd_report():
    """Tell the issue (implement) or the pull request (fix) that its Claude run failed.

    A usage limit is nobody's mistake: the comment says so and how to re-run the run,
    and no label changes, so the re-run carries on where the loop was and uses up no
    fix round. Any other failure gets needs-human, as before. Uses the workflow's own
    token, so the comment comes from github-actions[bot] and notifies the owner.
    """
    repo = env("REPO")
    kind = env("KIND")
    if kind not in ("implement", "fix"):
        fail(f"KIND must be implement or fix, not {kind!r}.")
    number = require(ID_RE, env("NUMBER"), "The issue or pull request number")
    run_id = require(ID_RE, env("RUN_ID"), "The run id")
    run_url = f"https://github.com/{repo}/actions/runs/{run_id}"

    if env("LIMITED", "") == "true":
        note = sanitize(one_line(env("LIMIT_NOTE", "")).strip()[:300], 400)
        said = f" {note}." if note else ""
        rerun = (
            "Re-run it once the limit resets or more usage is available:"
            f" `gh run rerun {run_id}`, or Re-run all jobs on {run_url}."
        )
        if kind == "implement":
            body = (
                "The Claude usage limit was reached, so the implement run stopped"
                f" before it finished, and nothing was published.{said} The issue keeps"
                " `implement-ready`, so the queue starts nothing else meanwhile. "
                + rerun
            )
        else:
            body = (
                "The Claude usage limit was reached, so Claude could not fix the latest"
                f" Codex review, and nothing was pushed.{said} This does not use up a"
                " fix round. " + rerun
            )
        comment_on(repo, number, body)
        notice(f"#{number}: the Claude usage limit was reached. Labels unchanged.")
        return

    if kind == "implement":
        body = (
            f"The Claude implement run did not finish or changed nothing. See the run:"
            f" {run_url}. The issue is labeled needs-human, so the queue skips it. To"
            " retry, close any pull request it opened, delete its claude/ branch if one"
            " was pushed, remove needs-human, and add implement-ready again."
        )
    else:
        body = (
            "Claude could not fix the latest Codex review, so nothing was pushed. See"
            f" the run: {run_url}"
        )
    comment_on(repo, number, body)
    gh_json(
        "api",
        "--method",
        "POST",
        f"repos/{repo}/issues/{number}/labels",
        "-f",
        "labels[]=needs-human",
    )
    if kind == "implement":
        # needs-human keeps the queue from starting the issue again at the next merge.
        run(
            ["gh", "api", "--method", "DELETE"]
            + [f"repos/{repo}/issues/{number}/labels/implement-ready"],
            check=False,
        )
    notice(f"#{number}: the Claude {kind} run failed. Added needs-human.")


COMMANDS = {
    "detect": cmd_detect,
    "plan-fix": cmd_plan_fix,
    "finish": cmd_finish,
    "publish-pr": cmd_publish_pr,
    "push-fix": cmd_push_fix,
    "queue": cmd_queue,
    "merge": cmd_merge,
    "retry-review": cmd_retry_review,
    "limit": cmd_limit,
    "report": cmd_report,
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=sorted(COMMANDS))
    COMMANDS[parser.parse_args(argv).command]()


if __name__ == "__main__":
    main()
