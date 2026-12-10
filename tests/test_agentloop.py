"""Tests for the decisions in .github/scripts/agentloop.py.

detect and plan-fix run as subprocesses against the fake gh from conftest.py, which
answers from canned GitHub data in pages of 100 and records every call. The helpers
are imported directly. finish, publish-pr and push-fix are in test_agentloop_publish.py.
"""

import importlib.util
import shutil

import pytest
from conftest import REPO, SCRIPT

CODEX = "chatgpt-codex-connector[bot]"
SHA = "a" * 40
OLD_SHA = "b" * 40
OLDER_SHA = "c" * 40
NEWER_SHA = "d" * 40
BRANCH = "claude/issue-21-skeleton-follow-ups"
# Eleven digits, longer than ids once were, so every detect and plan test reads one.
REVIEW_ID = 12345678901
LONG_NUMBER = 12345678902

spec = importlib.util.spec_from_file_location("agentloop", SCRIPT)
agentloop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agentloop)


def writes(calls):
    return [call for call in calls if call["method"] != "GET"]


# detect


def detect(fakes, *, reviewer=CODEX, comments=(), pr=7):
    data = {
        f"GET repos/{REPO}/pulls/{pr}/reviews/{REVIEW_ID}/comments?per_page=100": list(
            comments
        )
    }
    env = {
        "REVIEWER": reviewer,
        "PR_NUMBER": str(pr),
        "REVIEW_ID": str(REVIEW_ID),
        "REVIEWED_SHA": SHA,
        "OUT_DIR": str(fakes.root / "out"),
    }
    return fakes.run("detect", env, data)


def test_detect_saves_pointers_when_codex_has_findings(fakes):
    code, outputs, _, text = detect(fakes, comments=[{"id": 1}, {"id": 2}])

    assert code == 0, text
    assert outputs["findings"] == "2"
    out = fakes.root / "out"
    assert (out / "pr-number.txt").read_text().strip() == "7"
    assert (out / "review-id.txt").read_text().strip() == str(REVIEW_ID)
    assert (out / "reviewed-sha.txt").read_text().strip() == SHA


def test_detect_accepts_an_eleven_digit_pull_request_and_review(fakes):
    code, outputs, _, text = detect(fakes, comments=[{"id": 1}], pr=LONG_NUMBER)

    assert code == 0, text
    assert outputs["findings"] == "1"
    out = fakes.root / "out"
    assert (out / "pr-number.txt").read_text().strip() == str(LONG_NUMBER)
    assert (out / "review-id.txt").read_text().strip() == str(REVIEW_ID)


def test_detect_saves_nothing_when_codex_has_no_findings(fakes):
    code, outputs, _, text = detect(fakes, comments=[])

    assert code == 0, text
    assert outputs["findings"] == "0"
    assert not (fakes.root / "out").exists()


def test_detect_ignores_reviews_by_anyone_but_codex(fakes):
    code, outputs, calls, text = detect(fakes, reviewer="kimyag", comments=[{}])

    assert code == 0, text
    assert outputs["findings"] == "0"
    assert calls == []
    assert not (fakes.root / "out").exists()


def test_detect_counts_findings_on_every_page(fakes):
    code, outputs, calls, text = detect(fakes, comments=[{"id": n} for n in range(130)])

    assert code == 0, text
    assert outputs["findings"] == "130"
    assert "--paginate" in calls[0]["args"]


# plan-fix


def comment(review_id, user=CODEX, path="server/db.py", line=12, body="Finding"):
    return {
        "pull_request_review_id": review_id,
        "user": {"login": user},
        "path": path,
        "line": line,
        "body": body,
    }


def review(review_id, commit, user=CODEX, body="Review"):
    return {"id": review_id, "user": {"login": user}, "commit_id": commit, "body": body}


WORKFLOW_TOKEN = "workflow-token"
FIX_WORKFLOW = SCRIPT.parents[1] / "workflows" / "claude-fix.yml"


def plan(
    fakes,
    *,
    pr_changes=None,
    the_review=None,
    comments=None,
    reviews=None,
    artifact=None,
    run_sha=SHA,
    run_branch=BRANCH,
    auto_fix="true",
    number=7,
):
    pr = {
        "number": number,
        "state": "open",
        "draft": False,
        "labels": [],
        "head": {"ref": BRANCH, "sha": SHA, "repo": {"full_name": REPO}},
    }
    pr.update(pr_changes or {})
    the_review = the_review or review(REVIEW_ID, SHA)
    if comments is None:
        comments = [
            comment(REVIEW_ID, body="<!-- tag -->Rename the view."),
            comment(REVIEW_ID, path="tests/test_db.py", line=3, body="Add a test."),
        ]
    reviews = [the_review] if reviews is None else reviews
    base = f"repos/{REPO}/pulls/{number}"
    data = {
        f"GET {base}/reviews/{REVIEW_ID}": the_review,
        f"GET {base}": pr,
        f"GET {base}/comments?per_page=100": comments,
        f"GET {base}/reviews?per_page=100": reviews,
    }
    input_dir = fakes.root / "input"
    input_dir.mkdir()
    pointers = {"pr-number.txt": str(number), "review-id.txt": str(REVIEW_ID)}
    pointers["reviewed-sha.txt"] = SHA
    pointers.update(artifact or {})
    for name, value in pointers.items():
        (input_dir / name).write_text(value + "\n")
    env = {
        "INPUT_DIR": str(input_dir),
        "RUN_HEAD_SHA": run_sha,
        "RUN_HEAD_BRANCH": run_branch,
        "OUT_DIR": str(fakes.root / "fix-input"),
        "GH_TOKEN": WORKFLOW_TOKEN,  # the plan job's github.token
    }
    if auto_fix is not None:
        env["AUTO_FIX"] = auto_fix
    return fakes.run("plan-fix", env, data)


def test_a_rerun_after_a_failed_fix_is_the_same_round(fakes):
    # A fix run that stopped at the usage limit pushed nothing and added no label, so
    # re-running it plans the same review in the same round.
    reviews = [review(100, OLD_SHA), review(REVIEW_ID, SHA)]
    comments = [comment(100), comment(REVIEW_ID)]
    rounds = []
    for _ in range(2):
        for folder in ("input", "fix-input"):
            shutil.rmtree(fakes.root / folder, ignore_errors=True)
        code, outputs, _, text = plan(fakes, reviews=reviews, comments=comments)
        assert code == 0, text
        assert outputs["action"] == "fix"
        rounds.append(outputs["round"])

    assert rounds == ["2", "2"]


def test_round_1_with_findings_asks_claude_to_fix(fakes):
    code, outputs, calls, text = plan(fakes)

    assert code == 0, text
    assert outputs["action"] == "fix"
    assert outputs["round"] == "1"
    assert outputs["head_sha"] == SHA
    assert outputs["head_ref"] == BRANCH
    findings = (fakes.root / "fix-input" / "findings.md").read_text()
    assert "server/db.py, line 12" in findings
    assert "Rename the view." in findings
    assert "tests/test_db.py, line 3" in findings
    assert "<!--" not in findings
    assert writes(calls) == []


def test_plan_accepts_an_eleven_digit_pull_request_and_review(fakes):
    code, outputs, _, text = plan(fakes, number=LONG_NUMBER)

    assert code == 0, text
    assert outputs["action"] == "fix"
    assert outputs["pr_number"] == str(LONG_NUMBER)


@pytest.mark.parametrize("auto_fix", [None, "false", "TRUE"])
def test_auto_fix_not_exactly_true_does_nothing(fakes, auto_fix):
    code, outputs, calls, text = plan(fakes, auto_fix=auto_fix)

    assert code == 0, text
    assert outputs["action"] == "off"
    assert outputs["round"] == "1"
    assert not (fakes.root / "fix-input").exists()
    assert writes(calls) == []


def test_round_counts_earlier_commits_with_codex_findings(fakes):
    reviews = [review(100, OLDER_SHA), review(200, OLD_SHA), review(REVIEW_ID, SHA)]
    comments = [comment(100), comment(200), comment(REVIEW_ID)]

    code, outputs, _, text = plan(fakes, reviews=reviews, comments=comments)

    assert code == 0, text
    assert outputs["round"] == "3"
    assert outputs["action"] == "needs-human"


def test_round_3_adds_needs_human_and_does_not_fix(fakes):
    reviews = [review(100, OLDER_SHA), review(200, OLD_SHA), review(REVIEW_ID, SHA)]
    comments = [comment(100), comment(200), comment(REVIEW_ID)]

    _, _, calls, text = plan(fakes, reviews=reviews, comments=comments)

    label, note = writes(calls)
    assert (label["method"], label["path"]) == ("POST", f"repos/{REPO}/issues/7/labels")
    assert "labels[]=needs-human" in label["args"]
    assert (note["method"], note["path"]) == ("POST", f"repos/{REPO}/issues/7/comments")
    message = "Codex still found problems after 3 rounds. A human needs to look."
    assert note["args"][-1] == f"body={message}"
    # Both use the job's own token, so they come from github-actions[bot] and the
    # comment notifies the owner.
    assert label["token"] == note["token"] == WORKFLOW_TOKEN
    assert "Added needs-human and a comment; the loop stops." in text
    assert not (fakes.root / "fix-input").exists()


def test_the_plan_job_posts_with_the_workflow_token_never_agent_pat():
    workflow = FIX_WORKFLOW.read_text()
    plan_job = workflow[workflow.index("\n  plan:\n") : workflow.index("\n  fix:\n")]

    assert "AGENT_PAT" not in plan_job
    assert "agentloop.py plan-fix" in plan_job
    tokens = [line.strip() for line in plan_job.splitlines() if "GH_TOKEN:" in line]
    assert tokens and set(tokens) == {"GH_TOKEN: ${{ github.token }}"}
    # Round 3 labels and comments on a pull request. With pull-requests: read, GitHub
    # refused it with 403 (#44, run 48456264489).
    permissions = {
        line.split("#")[0].strip()
        for line in plan_job.splitlines()
        if line.startswith("      ") and line.strip().endswith(("read", "write"))
    }
    assert "pull-requests: write" in permissions
    assert "pull-requests: read" not in permissions


def test_two_codex_reviews_of_one_commit_count_once(fakes):
    reviews = [review(100, OLD_SHA), review(150, OLD_SHA), review(REVIEW_ID, SHA)]
    comments = [comment(100), comment(150), comment(REVIEW_ID)]

    code, outputs, _, text = plan(fakes, reviews=reviews, comments=comments)

    assert code == 0, text
    assert outputs["round"] == "2"
    assert outputs["action"] == "fix"


def test_round_ignores_reviews_without_findings_later_reviews_and_others(fakes):
    reviews = [
        review(100, OLDER_SHA),  # Codex, but no inline findings
        review(200, OLD_SHA, user="kimyag"),  # a person
        review(REVIEW_ID, SHA),
        review(REVIEW_ID + 100, NEWER_SHA),  # later than this review
    ]
    comments = [
        comment(200, user="kimyag"),
        comment(REVIEW_ID),
        comment(REVIEW_ID + 100),
    ]

    code, outputs, _, text = plan(fakes, reviews=reviews, comments=comments)

    assert code == 0, text
    assert outputs["round"] == "1"


@pytest.mark.parametrize("earlier_rounds", [False, True])
def test_newer_codex_review_on_same_commit_supersedes_findings(fakes, earlier_rounds):
    reviews = [review(REVIEW_ID, SHA), review(REVIEW_ID + 1, SHA)]
    comments = [comment(REVIEW_ID)]
    if earlier_rounds:
        reviews[:0] = [review(100, OLDER_SHA), review(200, OLD_SHA)]
        comments[:0] = [comment(100), comment(200)]

    code, outputs, calls, text = plan(fakes, reviews=reviews, comments=comments)

    assert code == 0, text
    assert outputs["action"] == "stop"
    assert "superseded" in text
    assert writes(calls) == []
    assert not (fakes.root / "fix-input").exists()


def test_findings_after_the_first_page_are_found(fakes):
    people = [comment(50, user="kimyag") for _ in range(120)]
    findings = [comment(REVIEW_ID, body="Rename the view.")]

    code, outputs, calls, text = plan(fakes, comments=people + findings)

    assert code == 0, text
    assert outputs["action"] == "fix"
    assert "Rename the view." in (fakes.root / "fix-input" / "findings.md").read_text()
    lists = [call for call in calls if "per_page=100" in call["path"]]
    assert len(lists) == 2
    assert all("--paginate" in call["args"] for call in lists)


def test_round_counts_reviews_after_the_first_page(fakes):
    no_findings = [review(n, OLDER_SHA) for n in range(1, 121)]
    reviews = no_findings + [review(150, OLD_SHA), review(REVIEW_ID, SHA)]
    comments = [comment(150), comment(REVIEW_ID)]

    code, outputs, _, text = plan(fakes, reviews=reviews, comments=comments)

    assert code == 0, text
    assert outputs["round"] == "2"
    assert outputs["action"] == "fix"


def test_head_moved_stops_without_posting(fakes):
    head = {"ref": BRANCH, "sha": NEWER_SHA, "repo": {"full_name": REPO}}
    pr_changes = {"head": head}

    code, outputs, calls, text = plan(fakes, pr_changes=pr_changes)

    assert code == 0, text
    assert outputs["action"] == "stop"
    assert "head moved" in text
    assert writes(calls) == []
    assert not (fakes.root / "fix-input").exists()


def test_review_without_findings_stops(fakes):
    code, outputs, calls, text = plan(fakes, comments=[comment(100)])

    assert code == 0, text
    assert outputs["action"] == "stop"
    assert writes(calls) == []


@pytest.mark.parametrize(
    "pr_changes",
    [
        {"head": {"ref": "my-branch", "sha": SHA, "repo": {"full_name": REPO}}},
        {"labels": [{"name": "needs-human"}]},
        {"state": "closed"},
        {"draft": True},
        {"head": {"ref": BRANCH, "sha": SHA, "repo": {"full_name": "fork/repo"}}},
    ],
    ids=["not-a-claude-branch", "needs-human", "closed", "draft", "fork"],
)
def test_pull_requests_claude_does_not_fix(fakes, pr_changes):
    run_branch = pr_changes.get("head", {}).get("ref", BRANCH)

    code, outputs, calls, text = plan(
        fakes, pr_changes=pr_changes, run_branch=run_branch
    )

    assert code == 0, text
    assert outputs["action"] == "stop"
    assert writes(calls) == []


@pytest.mark.parametrize(
    "case",
    [
        {"the_review": review(REVIEW_ID, SHA, user="kimyag")},
        {"the_review": review(REVIEW_ID, OLD_SHA)},
        {"run_sha": OLD_SHA},
        {"run_branch": "claude/issue-9-other"},
        {"artifact": {"pr-number.txt": "7; rm -rf /"}},
        {"artifact": {"reviewed-sha.txt": "not-a-sha"}},
        {"artifact": {"review-id.txt": "abc"}},
    ],
    ids=[
        "review-not-by-codex",
        "review-on-another-commit",
        "artifact-not-for-this-run",
        "branch-not-the-runs",
        "pr-number-not-numeric",
        "sha-not-hex",
        "review-id-not-numeric",
    ],
)
def test_forged_or_invalid_artifact_fails_without_posting(fakes, case):
    code, outputs, calls, text = plan(fakes, **case)

    assert code == 1, text
    assert "action" not in outputs
    assert writes(calls) == []


# helpers


def test_branch_name_is_short_and_safe():
    assert agentloop.branch_name(21, "Skeleton follow-ups") == BRANCH
    long = agentloop.branch_name(3, "A very long title that goes on and on, forever!")
    assert long.startswith("claude/issue-3-a-very-long-title")
    assert len(long.split("issue-3-")[1]) <= 40
    assert not long.endswith("-")
    assert agentloop.branch_name(4, "!!!") == "claude/issue-4-change"


def test_protected_paths_refuses_workflows_settings_and_rule_files():
    paths = [
        ".github/workflows/ci.yml",
        ".claude/settings.json",
        ".claude/settings.local.json",
        "AGENTS.md",
        "CLAUDE.md",
        "server/AGENTS.md",
        "docs/claude.md",
        "AGENTS.override.md",
        "CLAUDE.local.md",
        ".claude/skills/retail-data-onboarding/SKILL.md",
        ".mcp.json",
        "server/github.py",
        "docs/.github-notes.md",
        "docs/agents-notes.md",
        "CLAUDE.md.bak",
    ]

    assert agentloop.protected_paths(paths) == [
        ".github/workflows/ci.yml",
        ".claude/settings.json",
        ".claude/settings.local.json",
        "AGENTS.md",
        "CLAUDE.md",
        "server/AGENTS.md",
        "docs/claude.md",
        "AGENTS.override.md",
        "CLAUDE.local.md",
    ]


def test_changed_paths_reads_unusual_names_exactly(fakes, monkeypatch):
    repo = fakes.root / "repo"
    fakes.git(fakes.root, "init", "-q", str(repo))
    # git's default, set here so a personal config cannot hide the quoting.
    fakes.git(repo, "config", "core.quotePath", "true")
    (repo / "README.md").write_text("hello\n")
    fakes.git(repo, "add", "-A")
    fakes.git(repo, "commit", "-q", "-m", "base")
    base = fakes.rev(repo)
    names = [".github/workflows/café.yml", "café/AGENTS.md", "notes/a b.md"]
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x\n")
    fakes.git(repo, "add", "-A")
    fakes.git(repo, "commit", "-q", "-m", "change")
    monkeypatch.chdir(repo)

    changed = agentloop.changed_paths(base)

    assert sorted(changed) == sorted(names)
    assert agentloop.protected_paths(changed) == [
        ".github/workflows/café.yml",
        "café/AGENTS.md",
    ]


def test_sanitize_removes_mentions_and_closing_keywords():
    text = agentloop.sanitize("Ask @codex to look. Closes #3 and fixes: #4.", 1000)

    assert "@codex" not in text
    assert "#3" not in text and "#4" not in text
    assert agentloop.sanitize("x" * 50, 10).endswith("(cut)")


# queue

ISSUES = f"GET repos/{REPO}/issues?state=open&per_page=100"
PULLS = f"GET repos/{REPO}/pulls?state=open&per_page=100"


def issue(number, depends="None", milestone=None, labels=(), body=None, author="OWNER"):
    if body is None:
        body = f"## Goal\n\nSomething.\n\n## Depends on\n\n{depends}\n"
    return {
        "number": number,
        "labels": [{"name": name} for name in labels],
        "milestone": {"number": milestone} if milestone else None,
        "body": body,
        "author_association": author,
    }


def pull(number, ref, repo=REPO):
    return {"number": number, "head": {"ref": ref, "repo": {"full_name": repo}}}


MAIN_SHA = "c" * 40
CI_RUNS = (
    f"GET repos/{REPO}/actions/workflows/ci.yml/runs?branch=main&event=push"
    f"&head_sha={MAIN_SHA}&per_page=20"
)
CLOSED_ISSUES = (
    f"GET repos/{REPO}/issues?state=closed&sort=updated&direction=desc&per_page=100"
)
CLOSED_PULLS = (
    f"GET repos/{REPO}/pulls?state=closed&base=main&sort=updated&direction=desc"
    "&per_page=100"
)
AGENT_TOKEN, BOT_TOKEN = "agent-pat", "bot-token"


def ci_run(status="completed", conclusion="success", id_=1):
    url = f"https://github.com/{REPO}/actions/runs/{id_}"
    return {"id": id_, "status": status, "conclusion": conclusion, "html_url": url}


def queue(
    fakes,
    issues,
    pulls=(),
    closed=(),
    runs=None,
    closed_issues=(),
    closed_pulls=(),
    comments=None,
    fail=None,
):
    """Run the queue. By default CI on main passed and no phase has just finished."""
    data = {
        ISSUES: list(issues),
        PULLS: list(pulls),
        f"GET repos/{REPO}/branches/main": {"commit": {"sha": MAIN_SHA}},
        CI_RUNS: {"workflow_runs": [ci_run()] if runs is None else list(runs)},
        CLOSED_ISSUES: list(closed_issues),
        CLOSED_PULLS: list(closed_pulls),
    }
    for number in closed:
        data[f"GET repos/{REPO}/issues/{number}"] = {"state": "closed"}
    for number, items in (comments or {}).items():
        data[f"GET repos/{REPO}/issues/{number}/comments?per_page=100"] = list(items)
    env = {"GH_TOKEN": AGENT_TOKEN, "BOT_TOKEN": BOT_TOKEN}
    if fail:
        env["FAKE_GH_FAIL"] = fail
    return fakes.run("queue", env, data)


def labeled(calls):
    """The issues the queue added implement-ready to."""
    return [
        (call["path"], call["args"][-1])
        for call in writes(calls)
        if call["path"].endswith("/labels")
    ]


def started(number):
    return [(f"repos/{REPO}/issues/{number}/labels", "labels[]=implement-ready")]


def test_queue_starts_the_first_ready_issue_by_milestone_then_number(fakes):
    issues = [
        issue(6, "None", milestone=2),
        issue(21, "#1", milestone=1),
        issue(40, "None"),
        issue(13, "#2, #3", milestone=1),
    ]

    code, outputs, calls, text = queue(fakes, issues, closed=[1, 2, 3])

    assert code == 0, text
    assert labeled(calls) == started(13)
    assert outputs["started"] == "13"
    assert "::notice::Started issue #13: added implement-ready." in text


def test_queue_puts_issues_without_a_milestone_last(fakes):
    issues = [issue(2, milestone=None), issue(50, milestone=6)]

    code, _, calls, text = queue(fakes, issues)

    assert code == 0, text
    assert labeled(calls) == started(50)


def test_queue_waits_until_every_dependency_is_closed(fakes):
    issues = [
        issue(13, "#2, #28", milestone=1),
        issue(21, "#13", milestone=1),
        issue(28, "#2", milestone=1, labels=["needs-human"]),
        issue(6, "#2", milestone=2),
    ]

    code, _, calls, text = queue(fakes, issues, closed=[2])

    assert code == 0, text
    assert "#13: waits for #28." in text
    assert "#21: waits for #13." in text
    assert labeled(calls) == started(6)


@pytest.mark.parametrize("label", ["needs-human", "manual"])
def test_queue_never_starts_an_issue_labeled_needs_human_or_manual(fakes, label):
    issues = [issue(5, milestone=1, labels=[label]), issue(6, milestone=1)]

    code, _, calls, text = queue(fakes, issues)

    assert code == 0, text
    assert f"#5: skipped, labeled {label}." in text
    assert labeled(calls) == started(6)


@pytest.mark.parametrize("author", ["NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR"])
def test_queue_never_starts_an_issue_opened_by_someone_without_access(fakes, author):
    issues = [issue(5, milestone=1, author=author), issue(6, milestone=1)]

    code, _, calls, text = queue(fakes, issues)

    assert code == 0, text
    assert "#5: skipped, not opened by the owner or a collaborator." in text
    assert labeled(calls) == started(6)


@pytest.mark.parametrize("author", ["MEMBER", "COLLABORATOR"])
def test_queue_starts_issues_opened_by_members_and_collaborators(fakes, author):
    code, _, calls, text = queue(fakes, [issue(5, milestone=1, author=author)])

    assert code == 0, text
    assert labeled(calls) == started(5)


def test_queue_starts_nothing_while_an_issue_has_implement_ready(fakes):
    issues = [issue(5, milestone=1), issue(9, milestone=4, labels=["implement-ready"])]

    code, _, calls, text = queue(fakes, issues)

    assert code == 0, text
    assert "::notice::Issue #9 has implement-ready. Nothing new starts." in text
    assert writes(calls) == []


def test_queue_starts_nothing_while_a_claude_pull_request_is_open(fakes):
    pulls = [pull(30, "docs-update"), pull(31, "claude/issue-28-sample-window")]

    code, _, calls, text = queue(fakes, [issue(5, milestone=1)], pulls=pulls)

    assert code == 0, text
    assert "::notice::Claude's pull request #31 is open. Nothing new starts." in text
    assert writes(calls) == []


def test_queue_ignores_the_owners_branches_and_forks(fakes):
    pulls = [
        pull(30, "docs-update"),
        pull(32, "claude/issue-5-from-a-fork", repo="someone/fork"),
        {"number": 33, "head": {"ref": "claude/issue-6-deleted-fork", "repo": None}},
    ]

    code, _, calls, text = queue(fakes, [issue(5, milestone=1)], pulls=pulls)

    assert code == 0, text
    assert labeled(calls) == started(5)


UNREADABLE = {
    11: "## Goal\n\nNo Depends on section.\n",
    12: "## Depends on\n\nIssue 2.\n",
    13: "## Depends on\n\n#2 (Data sampling script).\n",
    14: "## Depends on\n\n#1\n\nWait for the PR for #13 to merge.\n",
    15: "## Depends on\n\n",
    16: '## Depends on\n\n<!-- Issue numbers, for example "#4, #16", or "None". -->\n',
    17: "Depends on: #1\n\n## Depends on\n\n#1\n",
    18: "## Depends on\n\n#2 and #3\n",
}


def test_queue_skips_issues_whose_depends_on_cannot_be_read(fakes):
    issues = [issue(n, milestone=1, body=body) for n, body in UNREADABLE.items()]
    issues.append(issue(19, milestone=1))

    code, _, calls, text = queue(fakes, issues)

    assert code == 0, text
    for number in UNREADABLE:
        warning = f"::warning::#{number}: skipped, its Depends on line cannot be read."
        assert warning in text
    assert labeled(calls) == started(19)


def test_queue_skips_an_issue_that_depends_on_a_missing_issue(fakes):
    issues = [issue(5, "#2, #99", milestone=1), issue(6, milestone=2)]

    code, _, calls, text = queue(fakes, issues, closed=[2])

    assert code == 0, text
    assert "::warning::#5: skipped, it depends on #99, not found." in text
    assert labeled(calls) == started(6)


def test_queue_treats_an_open_pull_request_as_an_open_dependency(fakes):
    issues = [
        {**issue(29, milestone=1), "pull_request": {"url": "x"}},
        issue(6, "#29", milestone=2),
        issue(7, "None", milestone=3),
    ]

    code, _, calls, text = queue(fakes, issues)

    assert code == 0, text
    assert "#6: waits for #29." in text
    assert labeled(calls) == started(7)


def test_queue_reads_issues_after_the_first_page(fakes):
    issues = [issue(n, milestone=1, labels=["manual"]) for n in range(100, 250)]
    issues.append(issue(300, milestone=1))

    code, _, calls, text = queue(fakes, issues)

    assert code == 0, text
    assert labeled(calls) == started(300)


def test_queue_starts_nothing_when_no_issue_is_ready(fakes):
    code, outputs, calls, text = queue(fakes, [issue(5, "#4", milestone=1)])

    assert code == 0, text
    assert "::notice::No issue is ready. Nothing new starts." in text
    assert writes(calls) == []
    assert "started" not in outputs


@pytest.mark.parametrize(
    "body, depends",
    [
        ("## Depends on\n\n#5, #16\n", [5, 16]),
        ("## Depends on\n\n#16,#5,#5\n", [5, 16]),
        ("## Depends on\n\nNone\n", []),
        ("## Depends on\n\nnone.\n", []),
        ("## Depends on\r\n\r\n#3, #9\r\n", [3, 9]),
        ("## Depends on\n\n<!-- a note -->\n#7\n", [7]),
        ("## Depends on\n\n#2.\n\n## Notes\n\nMore text.\n", [2]),
        ("Depends on: #5, #16\n", [5, 16]),
        ("**Depends on:** #4\n", [4]),
        ("Depends on: None\n", []),
        ("## Depends on\n\n#12345678901, #5\n", [5, 12345678901]),
    ],
)
def test_parse_depends_reads_numbers_or_none(body, depends):
    assert agentloop.parse_depends(body) == depends


@pytest.mark.parametrize("body", list(UNREADABLE.values()) + ["", None])
def test_parse_depends_refuses_anything_else(body):
    assert agentloop.parse_depends(body) is None


# queue: CI on main, and the pause after a phase

VARIABLE = f"repos/{REPO}/actions/variables/AUTO_QUEUE"
PHASE_TEXT = "Phase complete. Review it, then set AUTO_QUEUE to true to continue."


def closed_issue(number, milestone, closed_at):
    return {
        "number": number,
        "milestone": {"number": milestone, "title": f"Phase {milestone}"},
        "closed_at": closed_at,
    }


def merged_pull(number, closes, merged_at):
    return {"number": number, "merged_at": merged_at, "body": f"Closes #{closes}.\n"}


def queue_comment(marker, user="github-actions[bot]"):
    return {"user": {"login": user}, "body": f"{marker}\nSome text."}


def posted(calls):
    """(path, body, token) of each comment the queue posted."""
    return [
        (c["path"], c["args"][-1], c["token"])
        for c in calls
        if c["method"] == "POST" and c["path"].endswith("/comments")
    ]


def red_marker():
    return agentloop.RED_MAIN_MARKER.format(MAIN_SHA)


def phase_marker(milestone):
    return agentloop.PHASE_MARKER.format(milestone)


@pytest.mark.parametrize(
    "runs",
    [[], [ci_run(status="in_progress", conclusion=None)], [ci_run(status="queued")]],
    ids=["not-started", "running", "queued"],
)
def test_queue_waits_until_ci_on_main_finishes(fakes, runs):
    code, _, calls, text = queue(fakes, [issue(6)], runs=runs)

    assert code == 0, text
    assert writes(calls) == []
    assert f"CI on main ({MAIN_SHA[:10]}) has not finished." in text


def test_queue_reads_ci_with_the_workflow_token_and_labels_with_agent_pat(fakes):
    code, _, calls, text = queue(fakes, [issue(6)])

    assert code == 0, text
    [ci] = [c for c in calls if "/actions/workflows/ci.yml/runs" in c["path"]]
    assert ci["token"] == BOT_TOKEN
    [label] = writes(calls)
    assert label["token"] == AGENT_TOKEN
    assert labeled(calls) == started(6)


def test_queue_counts_the_latest_ci_run_on_main(fakes):
    runs = [ci_run(conclusion="failure", id_=1), ci_run(id_=2)]

    code, _, calls, text = queue(fakes, [issue(6)], runs=runs)

    assert code == 0, text
    assert labeled(calls) == started(6)


def test_queue_reports_a_red_main_on_the_last_merged_pull_request(fakes):
    pulls = [
        merged_pull(40, 13, "2026-12-10T01:00:00Z"),
        merged_pull(41, 6, "2026-12-10T02:00:00Z"),
        {"number": 42, "merged_at": None, "body": "Closes #9."},
    ]

    code, _, calls, text = queue(
        fakes,
        [issue(6)],
        runs=[ci_run(conclusion="failure", id_=7)],
        closed_pulls=pulls,
        comments={41: []},
    )

    assert code == 0, text
    assert labeled(calls) == []
    [(path, body, token)] = posted(calls)
    assert path == f"repos/{REPO}/issues/41/comments"
    assert token == BOT_TOKEN
    assert red_marker() in body
    assert f"https://github.com/{REPO}/actions/runs/7" in body
    assert f"::warning::CI failed on main at {MAIN_SHA[:10]}." in text


@pytest.mark.parametrize(
    "existing, posts",
    [
        ([queue_comment(red_marker())], 0),
        ([queue_comment(red_marker(), user="someone")], 1),
        ([queue_comment(agentloop.RED_MAIN_MARKER.format("d" * 40))], 1),
    ],
    ids=["already-reported", "marker-from-a-person", "older-failure"],
)
def test_queue_reports_each_red_main_once(fakes, existing, posts):
    code, _, calls, text = queue(
        fakes,
        [issue(6)],
        runs=[ci_run(conclusion="failure")],
        closed_pulls=[merged_pull(41, 6, "2026-12-10T02:00:00Z")],
        comments={41: existing},
    )

    assert code == 0, text
    assert labeled(calls) == []
    assert len(posted(calls)) == posts


def test_queue_starts_nothing_on_a_red_main_with_no_merged_pull_request(fakes):
    runs = [ci_run(conclusion="cancelled")]

    code, _, calls, text = queue(fakes, [issue(6)], runs=runs)

    assert code == 0, text
    assert writes(calls) == []
    assert "::warning::CI failed on main" in text


PHASE_2_DONE = dict(
    closed_issues=[
        closed_issue(13, 1, "2026-12-10T00:54:00Z"),
        closed_issue(6, 2, "2026-12-10T01:20:00Z"),
    ],
    closed_pulls=[
        merged_pull(36, 21, "2026-12-10T01:00:00Z"),
        merged_pull(37, 6, "2026-12-10T01:20:00Z"),
    ],
)


def test_queue_pauses_when_the_last_issue_of_a_phase_closes(fakes):
    code, outputs, calls, text = queue(
        fakes, [issue(16, milestone=3)], comments={37: []}, **PHASE_2_DONE
    )

    assert code == 0, text
    assert labeled(calls) == []
    variable, note = writes(calls)
    assert (variable["method"], variable["path"]) == ("PATCH", VARIABLE)
    assert variable["args"][-2:] == ["-f", "value=false"]
    assert variable["token"] == AGENT_TOKEN
    assert note["path"] == f"repos/{REPO}/issues/37/comments"
    assert note["token"] == BOT_TOKEN
    assert phase_marker(2) in note["args"][-1]
    assert PHASE_TEXT in note["args"][-1]
    assert outputs["paused"] == "2"
    assert "Phase 2 is complete. Set AUTO_QUEUE to false" in text


def test_queue_goes_on_once_the_phase_comment_is_there(fakes):
    code, _, calls, text = queue(
        fakes,
        [issue(16, milestone=3)],
        comments={37: [queue_comment(phase_marker(2))]},
        **PHASE_2_DONE,
    )

    assert code == 0, text
    assert labeled(calls) == started(16)


@pytest.mark.parametrize(
    "existing",
    [
        [queue_comment(phase_marker(2), user="someone")],
        [queue_comment(phase_marker(1))],
    ],
    ids=["marker-from-a-person", "other-phase"],
)
def test_queue_trusts_only_its_own_phase_comment(fakes, existing):
    code, _, calls, text = queue(
        fakes, [issue(16, milestone=3)], comments={37: existing}, **PHASE_2_DONE
    )

    assert code == 0, text
    assert labeled(calls) == []
    assert [c["method"] for c in writes(calls)] == ["PATCH", "POST"]


def test_queue_does_not_pause_while_the_phase_has_open_issues(fakes):
    issues = [issue(8, "#16", milestone=2), issue(16, milestone=3)]

    code, _, calls, text = queue(fakes, issues, **PHASE_2_DONE)

    assert code == 0, text
    assert labeled(calls) == started(16)


def test_queue_looks_at_the_issue_closed_last(fakes):
    closed = [
        closed_issue(13, 1, "2026-12-10T02:00:00Z"),
        closed_issue(6, 2, "2026-12-10T01:00:00Z"),
        {"number": 50, "milestone": None, "closed_at": "2026-12-10T03:00:00Z"},
        {**closed_issue(37, 2, "2026-12-10T04:00:00Z"), "pull_request": {}},
    ]
    pulls = [merged_pull(36, 13, "2026-12-10T02:00:00Z")]

    code, _, calls, text = queue(
        fakes,
        [issue(16, milestone=2)],
        closed_issues=closed,
        closed_pulls=pulls,
        comments={36: []},
    )

    assert code == 0, text
    [(path, body, _)] = posted(calls)
    assert path == f"repos/{REPO}/issues/36/comments"
    assert phase_marker(1) in body


def test_queue_comments_on_the_issue_when_no_pull_request_closed_it(fakes):
    code, _, calls, text = queue(
        fakes,
        [issue(16, milestone=3)],
        closed_issues=[closed_issue(6, 2, "2026-12-10T01:20:00Z")],
        comments={6: []},
    )

    assert code == 0, text
    [(path, body, _)] = posted(calls)
    assert path == f"repos/{REPO}/issues/6/comments"
    assert PHASE_TEXT in body


def pause_failed_marker(milestone):
    return agentloop.PAUSE_FAILED_MARKER.format(milestone)


def marked(calls):
    """(issue path, token) of each manual label the queue added."""
    return [
        (c["path"], c["token"])
        for c in writes(calls)
        if c["path"].endswith("/labels") and c["args"][-1] == "labels[]=manual"
    ]


def manual_on(number):
    return (f"repos/{REPO}/issues/{number}/labels", BOT_TOKEN)


# Phase 2 is done. Phase 3 has no open issue, so the next phase is 4.
AFTER_PHASE_2 = [
    issue(16, milestone=4),
    issue(17, "#16", milestone=4),
    issue(30, milestone=6),
    issue(40),
]


def test_queue_fails_closed_when_the_variable_cannot_be_set(fakes):
    code, outputs, calls, text = queue(
        fakes,
        AFTER_PHASE_2,
        comments={37: []},
        fail=f"PATCH {VARIABLE}",
        **PHASE_2_DONE,
    )

    assert code != 0
    assert "paused" not in outputs
    # Nothing starts, and every open issue of the next phase gets manual, from the bot.
    assert labeled(calls) == [
        (f"repos/{REPO}/issues/16/labels", "labels[]=manual"),
        (f"repos/{REPO}/issues/17/labels", "labels[]=manual"),
    ]
    assert marked(calls) == [manual_on(16), manual_on(17)]
    # One comment from the bot on the phase's last pull request, saying why and
    # listing exactly the issues it marked.
    [(path, body, token)] = posted(calls)
    assert path == f"repos/{REPO}/issues/37/comments"
    assert token == BOT_TOKEN
    assert body.startswith(f"body={pause_failed_marker(2)}\n")
    assert "could not pause after Phase 2" in body
    assert "gh: Server Error (HTTP 500)" in body
    assert "it added `manual` to #16, #17." in body
    assert "remove `manual` from exactly #16, #17," in body
    assert "hold" not in body
    assert phase_marker(2) not in body
    assert PHASE_TEXT not in body
    assert "::error::Could not set AUTO_QUEUE to false: gh: Server Error" in text


def test_a_failed_pause_leaves_an_issue_that_was_already_manual_alone(fakes):
    issues = [issue(16, milestone=4, labels=["manual"]), issue(17, milestone=4)]

    code, _, calls, text = queue(
        fakes,
        issues,
        comments={37: []},
        fail=f"PATCH {VARIABLE}",
        **PHASE_2_DONE,
    )

    assert code != 0
    assert marked(calls) == [manual_on(17)]
    [(_, body, _)] = posted(calls)
    assert "it added `manual` to #17." in body
    assert "#16 already had `manual` and keep it." in body
    assert "remove `manual` from exactly #17," in body


@pytest.mark.parametrize(
    "existing, posts",
    [
        ([queue_comment(pause_failed_marker(2))], 0),
        ([queue_comment(pause_failed_marker(2), user="someone")], 1),
    ],
    ids=["already-reported", "marker-from-a-person"],
)
def test_queue_reports_a_failed_pause_once_and_keeps_failing(fakes, existing, posts):
    code, _, calls, text = queue(
        fakes,
        AFTER_PHASE_2,
        comments={37: existing},
        fail=f"PATCH {VARIABLE}",
        **PHASE_2_DONE,
    )

    assert code != 0
    assert marked(calls) == [manual_on(16), manual_on(17)]
    assert len(posted(calls)) == posts


def test_a_failed_label_still_comments_and_fails(fakes):
    code, _, calls, text = queue(
        fakes,
        AFTER_PHASE_2,
        comments={37: []},
        fail=f"PATCH {VARIABLE}|POST repos/{REPO}/issues/16/labels",
        **PHASE_2_DONE,
    )

    assert code != 0
    # Both are tried (the fake logs the failed call too); only #17 got it.
    assert marked(calls) == [manual_on(16), manual_on(17)]
    [(_, body, _)] = posted(calls)
    assert "it added `manual` to #17." in body
    assert "It could not add `manual` to #16: add it by hand." in body
    assert "Could not add manual to #16." in text


def test_a_failed_pause_with_no_later_phase_marks_nothing_and_fails(fakes):
    code, _, calls, text = queue(
        fakes,
        [issue(40)],
        comments={37: []},
        fail=f"PATCH {VARIABLE}",
        **PHASE_2_DONE,
    )

    assert code != 0
    assert marked(calls) == []
    [(_, body, _)] = posted(calls)
    assert "No later phase has open issues, so no issue was marked." in body


def test_marked_issues_stay_stopped_when_another_phase_issue_closes(fakes):
    # The case the labels are for: the pause failed after phase 2, then an issue of
    # phase 6 closed. The issue closed last now has open siblings, so the queue does
    # not try the pause again, and without the labels it would start #16.
    closed = PHASE_2_DONE["closed_issues"] + [
        closed_issue(29, 6, "2026-12-10T03:00:00Z")
    ]
    issues = [
        issue(16, milestone=4, labels=["manual"]),
        issue(17, "#16", milestone=4, labels=["manual"]),
        issue(30, "#17", milestone=6),
    ]

    code, _, calls, text = queue(
        fakes, issues, closed_issues=closed, closed_pulls=PHASE_2_DONE["closed_pulls"]
    )

    assert code == 0, text
    assert writes(calls) == []
    assert "#16: skipped, labeled manual." in text
    assert "::notice::No issue is ready. Nothing new starts." in text


def test_hold_on_an_issue_does_not_stop_the_queue(fakes):
    # hold only keeps merge.yml from merging; the queue still starts the issue.
    code, _, calls, text = queue(fakes, [issue(16, milestone=4, labels=["hold"])])

    assert code == 0, text
    assert labeled(calls) == started(16)


def test_queue_reports_a_red_main_before_a_finished_phase(fakes):
    code, _, calls, text = queue(
        fakes,
        [issue(16, milestone=3)],
        runs=[ci_run(conclusion="failure")],
        comments={37: []},
        **PHASE_2_DONE,
    )

    assert code == 0, text
    assert [c["method"] for c in writes(calls)] == ["POST"]
    [(_, body, _)] = posted(calls)
    assert red_marker() in body
