"""Tests for the decisions in .github/scripts/agentloop.py.

detect and plan-fix run as subprocesses against the fake gh from conftest.py, which
answers from canned GitHub data in pages of 100 and records every call. The helpers
are imported directly. finish, publish-pr and push-fix are in test_agentloop_publish.py.
"""

import importlib.util

import pytest
from conftest import REPO, SCRIPT

CODEX = "chatgpt-codex-connector[bot]"
SHA = "a" * 40
OLD_SHA = "b" * 40
OLDER_SHA = "c" * 40
NEWER_SHA = "d" * 40
BRANCH = "claude/issue-21-skeleton-follow-ups"
REVIEW_ID = 300

spec = importlib.util.spec_from_file_location("agentloop", SCRIPT)
agentloop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agentloop)


def writes(calls):
    return [call for call in calls if call["method"] != "GET"]


# detect


def detect(fakes, *, reviewer=CODEX, comments=()):
    data = {
        f"GET repos/{REPO}/pulls/7/reviews/{REVIEW_ID}/comments?per_page=100": list(
            comments
        )
    }
    env = {
        "REVIEWER": reviewer,
        "PR_NUMBER": "7",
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
):
    pr = {
        "number": 7,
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
    base = f"repos/{REPO}/pulls/7"
    data = {
        f"GET {base}/reviews/{REVIEW_ID}": the_review,
        f"GET {base}": pr,
        f"GET {base}/comments?per_page=100": comments,
        f"GET {base}/reviews?per_page=100": reviews,
    }
    input_dir = fakes.root / "input"
    input_dir.mkdir()
    pointers = {"pr-number.txt": "7", "review-id.txt": str(REVIEW_ID)}
    pointers["reviewed-sha.txt"] = SHA
    pointers.update(artifact or {})
    for name, value in pointers.items():
        (input_dir / name).write_text(value + "\n")
    env = {
        "INPUT_DIR": str(input_dir),
        "RUN_HEAD_SHA": run_sha,
        "RUN_HEAD_BRANCH": run_branch,
        "OUT_DIR": str(fakes.root / "fix-input"),
    }
    if auto_fix is not None:
        env["AUTO_FIX"] = auto_fix
    return fakes.run("plan-fix", env, data)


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

    _, _, calls, _ = plan(fakes, reviews=reviews, comments=comments)

    assert writes(calls) == [
        {
            "method": "POST",
            "path": f"repos/{REPO}/issues/7/labels",
            "args": writes(calls)[0]["args"],
        }
    ]
    assert "labels[]=needs-human" in writes(calls)[0]["args"]
    assert not (fakes.root / "fix-input").exists()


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
        review(400, NEWER_SHA),  # later than this review
    ]
    comments = [
        comment(200, user="kimyag"),
        comment(REVIEW_ID),
        comment(400),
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
