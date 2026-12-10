"""Tests for agentloop.py merge, against the fake gh in conftest.py."""

import pytest
from conftest import REPO

CODEX = "chatgpt-codex-connector[bot]"
OWNER = REPO.split("/")[0]
HEAD = "a1b2c3d4e5" + "f" * 30
OLD = "0" * 40
NUMBER = 7
ISSUE = 13
BRANCH = f"claude/issue-{ISSUE}-notes"
PR = f"repos/{REPO}/pulls/{NUMBER}"
MERGE = f"{PR}/merge"


def pull(number=NUMBER, ref=BRANCH, repo=REPO, user=OWNER, labels=(), draft=False):
    return {
        "number": number,
        "title": "Data notes",
        "state": "open",
        "draft": draft,
        "user": {"login": user},
        "labels": [{"name": name} for name in labels],
        "head": {"ref": ref, "sha": HEAD, "repo": {"full_name": repo}},
    }


def clean(sha=HEAD, user=CODEX, quote="'"):
    return {
        "user": {"login": user},
        "body": "<!-- codex-review-receipt:v1 -->\n\n"
        f"Codex Review: Didn{quote}t find any major issues. You're on a roll.\n\n"
        f"**Reviewed commit:** `{sha[:10]}`\n",
    }


def check(name="test", status="completed", conclusion="success", id_=1):
    return {"id": id_, "name": name, "status": status, "conclusion": conclusion}


def setup(
    pr=None,
    comments=None,
    checks=None,
    status=None,
    files=("server/notes.py",),
    issue_labels=(),
    reviews=(),
    review_comments=(),
    pulls=None,
):
    pr = pr or pull()
    return {
        f"GET repos/{REPO}/pulls?state=open&per_page=100": (
            [pr] if pulls is None else pulls
        ),
        f"GET {PR}": pr,
        f"GET repos/{REPO}/issues/{ISSUE}": {
            "labels": [{"name": name} for name in issue_labels]
        },
        f"GET repos/{REPO}/issues/{NUMBER}/comments?per_page=100": (
            [clean()] if comments is None else comments
        ),
        f"GET {PR}/reviews?per_page=100": list(reviews),
        f"GET {PR}/comments?per_page=100": list(review_comments),
        f"GET repos/{REPO}/commits/{HEAD}/check-runs?per_page=100": {
            "check_runs": [check()] if checks is None else checks
        },
        f"GET repos/{REPO}/commits/{HEAD}/status": status
        or {"state": "pending", "total_count": 0},
        f"GET {PR}/files?per_page=100": [{"filename": name} for name in files],
    }


AGENT_TOKEN, BOT_TOKEN = "agent-pat", "bot-token"


def merge(fakes, data, env=None):
    tokens = {"GH_TOKEN": AGENT_TOKEN, "BOT_TOKEN": BOT_TOKEN}
    return fakes.run("merge", {**tokens, **(env or {})}, data)


def merges(calls):
    return [call for call in calls if call["method"] == "PUT"]


def test_merge_squashes_a_clean_green_pull_request_at_its_head(fakes):
    code, outputs, calls, text = merge(fakes, setup())

    assert code == 0, text
    [put] = merges(calls)
    assert put["path"] == MERGE
    assert "merge_method=squash" in put["args"]
    assert f"sha={HEAD}" in put["args"]
    assert f"commit_title=Data notes (#{NUMBER})" in put["args"]
    assert outputs["merged"] == str(NUMBER)
    assert f"::notice::Merged #{NUMBER} at {HEAD[:10]}" in text


def test_merge_accepts_a_curly_apostrophe_and_any_other_passed_checks(fakes):
    checks = [
        check(),
        check("GitGuardian Security Checks", id_=2),
        check("docs", conclusion="skipped", id_=3),
    ]
    status = {"state": "success", "total_count": 1}
    data = setup(comments=[clean(quote="’")], checks=checks, status=status)

    code, _, calls, text = merge(fakes, data)

    assert code == 0, text
    assert len(merges(calls)) == 1


def test_merge_uses_the_latest_run_of_a_rerun_check(fakes):
    checks = [check(conclusion="failure", id_=1), check(conclusion="success", id_=5)]

    code, _, calls, text = merge(fakes, setup(checks=checks))

    assert code == 0, text
    assert len(merges(calls)) == 1


@pytest.mark.parametrize(
    "comments, reason",
    [
        ([], f"Codex has not passed {HEAD[:10]}."),
        ([clean(sha=OLD)], f"Codex has not passed {HEAD[:10]}."),
        ([clean(user=OWNER)], f"Codex has not passed {HEAD[:10]}."),
        ([{"user": {"login": CODEX}, "body": f"Reviewed commit:** `{HEAD[:10]}`"}],
         f"Codex has not passed {HEAD[:10]}."),
    ],
    ids=["no-comment", "older-commit", "copied-by-a-person", "not-the-clean-text"],
)
def test_merge_needs_codex_clean_comment_on_the_head(fakes, comments, reason):
    code, _, calls, text = merge(fakes, setup(comments=comments))

    assert code == 0, text
    assert merges(calls) == []
    assert f"#{NUMBER}: not merged. {reason}" in text


def test_merge_stops_when_codex_has_findings_on_the_head(fakes):
    reviews = [{"id": 90, "user": {"login": CODEX}, "commit_id": HEAD}]
    findings = [{"pull_request_review_id": 90, "user": {"login": CODEX}}]
    data = setup(reviews=reviews, review_comments=findings)

    code, _, calls, text = merge(fakes, data)

    assert code == 0, text
    assert merges(calls) == []
    assert f"Codex has inline findings on {HEAD[:10]}." in text


@pytest.mark.parametrize(
    "checks, status, reason",
    [
        ([], None, f"CI has not run on {HEAD[:10]}."),
        ([check(status="in_progress", conclusion=None)], None, "Waiting for test."),
        ([check(conclusion="failure")], None, "Failed: test."),
        ([check(conclusion="skipped")], None, "Failed: test."),
        ([check(), check("GitGuardian Security Checks", conclusion="failure", id_=2)],
         None, "Failed: GitGuardian Security Checks."),
        ([check(), check("scan", status="queued", conclusion=None, id_=2)],
         None, "Waiting for scan."),
        ([check()], {"state": "failure", "total_count": 1},
         "The commit status is failure."),
        ([check()], {"state": "pending", "total_count": 1},
         "The commit status is pending."),
    ],
    ids=[
        "no-ci",
        "ci-running",
        "ci-failed",
        "ci-skipped",
        "other-check-failed",
        "other-check-queued",
        "status-failed",
        "status-pending",
    ],
)
def test_merge_needs_every_check_to_pass(fakes, checks, status, reason):
    code, _, calls, text = merge(fakes, setup(checks=checks, status=status))

    assert code == 0, text
    assert merges(calls) == []
    assert f"#{NUMBER}: not merged. {reason}" in text


@pytest.mark.parametrize(
    "pr_labels, issue_labels, reason",
    [
        (["needs-human"], [], "Labeled needs-human."),
        (["hold"], [], "Labeled hold."),
        ([], ["hold"], "Labeled hold."),
        (["hold"], ["needs-human"], "Labeled hold, needs-human."),
    ],
    ids=["needs-human", "hold-on-pr", "hold-on-issue", "both"],
)
def test_merge_skips_held_pull_requests(fakes, pr_labels, issue_labels, reason):
    data = setup(pr=pull(labels=pr_labels), issue_labels=issue_labels)

    code, _, calls, text = merge(fakes, data)

    assert code == 0, text
    assert merges(calls) == []
    assert f"#{NUMBER}: not merged. {reason}" in text


def test_merge_reads_the_labels_of_an_eleven_digit_issue(fakes):
    # The issue comes from the branch name. If the number did not match, its labels
    # would go unread and a held issue would merge.
    long_issue = 12345678901
    data = setup(pr=pull(ref=f"claude/issue-{long_issue}-notes"))
    data[f"GET repos/{REPO}/issues/{long_issue}"] = {"labels": [{"name": "hold"}]}

    code, _, calls, text = merge(fakes, data)

    assert code == 0, text
    assert merges(calls) == []
    assert f"#{NUMBER}: not merged. Labeled hold." in text


def test_merge_skips_a_draft(fakes):
    code, _, calls, text = merge(fakes, setup(pr=pull(draft=True)))

    assert code == 0, text
    assert merges(calls) == []
    assert f"#{NUMBER}: not merged. It is a draft." in text


@pytest.mark.parametrize(
    "pr",
    [
        pull(repo="someone/fork"),
        pull(ref="feature/notes"),
        pull(user="someone"),
    ],
    ids=["fork", "not-a-claude-branch", "not-opened-by-the-owner"],
)
def test_merge_leaves_other_pull_requests_alone(fakes, pr):
    code, _, calls, text = merge(fakes, setup(pr=pr))

    assert code == 0, text
    assert merges(calls) == []
    assert [c for c in calls if c["path"] == PR] == []
    assert "No pull request from Claude is open. Nothing to merge." in text


@pytest.mark.parametrize("files", [["pyproject.toml", "uv.lock"], ["uv.lock"]])
def test_merge_hands_a_dependency_change_to_a_person(fakes, files):
    code, outputs, calls, text = merge(fakes, setup(files=files))

    assert code == 0, text
    assert merges(calls) == []
    assert "merged" not in outputs
    writes = [
        (c["method"], c["path"], c["args"][-1]) for c in calls if c["method"] != "GET"
    ]
    labels = f"repos/{REPO}/issues/{NUMBER}/labels"
    assert writes[0] == ("POST", labels, "labels[]=needs-human")
    assert writes[1][:2] == ("POST", f"repos/{REPO}/issues/{NUMBER}/comments")
    assert "`uv.lock`" in writes[1][2]
    assert "@" not in writes[1][2]
    assert len(writes) == 2


def test_merge_hands_over_from_the_bot_account_and_merges_with_agent_pat(fakes):
    _, _, held, text = merge(fakes, setup(files=["pyproject.toml"]))
    _, _, merged, _ = merge(fakes, setup())

    # The label and comment notify the owner only if they come from another account.
    writes = [
        (c["path"].rsplit("/", 1)[-1], c["token"]) for c in held if c["method"] != "GET"
    ]
    assert writes == [("labels", BOT_TOKEN), ("comments", BOT_TOKEN)], text
    assert {c["token"] for c in held if c["method"] == "GET"} == {AGENT_TOKEN}
    [put] = merges(merged)
    assert put["token"] == AGENT_TOKEN


def test_merge_only_warns_when_github_refuses(fakes):
    code, outputs, calls, text = merge(fakes, setup(), {"FAKE_GH_FAIL": f"PUT {MERGE}"})

    assert code == 0, text
    assert len(merges(calls)) == 1
    assert "merged" not in outputs
    assert f"::warning::#{NUMBER}: GitHub refused the merge" in text


def test_merge_does_nothing_without_an_open_claude_pull_request(fakes):
    code, _, calls, text = merge(fakes, setup(pulls=[]))

    assert code == 0, text
    assert [c for c in calls if c["method"] != "GET"] == []
    assert "No pull request from Claude is open. Nothing to merge." in text


def test_merge_does_nothing_when_the_pull_request_closed_meanwhile(fakes):
    closed = {**pull(), "state": "closed"}
    data = setup()
    data[f"GET {PR}"] = closed

    code, _, calls, text = merge(fakes, data)

    assert code == 0, text
    assert merges(calls) == []
    assert f"#{NUMBER}: not merged. It is closed." in text
