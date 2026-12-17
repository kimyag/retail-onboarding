"""Tests for agentloop.py retry-review, against the fake gh in conftest.py."""

import pytest
from conftest import REPO
from test_agentloop_merge import (
    BOT_TOKEN,
    CODEX,
    HEAD,
    NUMBER,
    OWNER,
    check,
    clean,
    pull,
    setup,
)

COMMITTED = "2026-12-15T21:00:00Z"
LIMIT = "You have reached your Codex usage limits for code reviews."
COMMENTS = f"repos/{REPO}/issues/{NUMBER}/comments"


def said(text, at, user=CODEX):
    return {"user": {"login": user}, "body": text, "created_at": at}


def limit(at):
    return said(LIMIT, at)


def ask(at):
    return said("@codex review", at, user=OWNER)


def data(comments, **kwargs):
    fakes = setup(comments=comments, **kwargs)
    fakes[f"GET repos/{REPO}/commits/{HEAD}"] = {
        "commit": {"committer": {"date": COMMITTED}}
    }
    return fakes


def retry(fakes, data, now):
    tokens = {"GH_TOKEN": "agent-pat", "BOT_TOKEN": BOT_TOKEN, "NOW": now}
    return fakes.run("retry-review", tokens, data)


def posts(calls):
    return [c for c in calls if c["method"] == "POST"]


def requests(calls):
    return [c for c in posts(calls) if c["path"] == COMMENTS]


def test_asks_again_after_the_wait_with_the_owners_token(fakes):
    comments = [ask("2026-12-15T21:20:00Z"), limit("2026-12-15T21:25:00Z")]

    code, _, calls, text = retry(fakes, data(comments), "2026-12-15T21:56:00Z")

    assert code == 0, text
    [post] = posts(calls)
    assert post["path"] == COMMENTS
    assert "body=@codex review" in post["args"]
    assert post["token"] == "agent-pat"
    assert f"::notice::#{NUMBER}: asked Codex to review {HEAD[:10]} again" in text


def test_waits_30_minutes_after_the_first_limit_message(fakes):
    comments = [limit("2026-12-15T21:25:00Z")]

    code, _, calls, text = retry(fakes, data(comments), "2026-12-15T21:54:00Z")

    assert code == 0, text
    assert posts(calls) == []
    assert "Waiting 30 minutes" in text


def test_the_wait_doubles_with_each_limit_message(fakes):
    comments = [
        limit("2026-12-15T21:25:00Z"),
        ask("2026-12-15T21:56:00Z"),
        limit("2026-12-15T21:57:00Z"),
    ]

    _, _, early, text = retry(fakes, data(comments), "2026-12-15T22:50:00Z")
    _, _, late, _ = retry(fakes, data(comments), "2026-12-15T22:58:00Z")

    assert posts(early) == [] and "Waiting 60 minutes" in text
    assert len(requests(late)) == 1


def test_the_wait_stops_growing_at_six_hours(fakes):
    comments = [limit(f"2026-12-15T21:{m:02d}:00Z") for m in range(10, 20)]

    _, _, calls, text = retry(fakes, data(comments), "2026-12-16T01:00:00Z")

    assert posts(calls) == [] and "Waiting 360 minutes" in text


def test_does_not_ask_twice_for_one_limit_message(fakes):
    comments = [limit("2026-12-15T21:25:00Z"), ask("2026-12-15T22:00:00Z")]

    code, _, calls, text = retry(fakes, data(comments), "2026-12-16T09:00:00Z")

    assert code == 0, text
    assert posts(calls) == []


@pytest.mark.parametrize(
    "comments",
    [
        [],
        [said("Reviewing now.", "2026-12-15T21:25:00Z")],
        [limit("2026-12-15T20:30:00Z")],
        [said(LIMIT, "2026-12-15T21:25:00Z", user=OWNER)],
    ],
    ids=["no-comment", "no-limit", "older-commit", "copied-by-a-person"],
)
def test_asks_only_when_codex_itself_hit_the_limit_on_this_commit(fakes, comments):
    code, _, calls, text = retry(fakes, data(comments), "2026-12-16T09:00:00Z")

    assert code == 0, text
    assert posts(calls) == []


def test_leaves_a_pull_request_codex_already_passed(fakes):
    comments = [limit("2026-12-15T21:25:00Z"), clean()]

    _, _, calls, text = retry(fakes, data(comments), "2026-12-16T09:00:00Z")

    assert posts(calls) == []
    assert "already passed" in text


def test_leaves_a_pull_request_with_findings_to_the_fix_loop(fakes):
    reviews = [{"id": 5, "user": {"login": CODEX}, "commit_id": HEAD}]
    findings = [{"pull_request_review_id": 5, "user": {"login": CODEX}}]
    fakes_data = data(
        [limit("2026-12-15T21:25:00Z")], reviews=reviews, review_comments=findings
    )

    _, _, calls, text = retry(fakes, fakes_data, "2026-12-16T09:00:00Z")

    assert posts(calls) == []
    assert "fix loop" in text


def test_waits_for_ci(fakes):
    fakes_data = data(
        [limit("2026-12-15T21:25:00Z")], checks=[check(conclusion="failure")]
    )

    _, _, calls, text = retry(fakes, fakes_data, "2026-12-16T09:00:00Z")

    assert posts(calls) == []
    assert "Failed: test" in text


@pytest.mark.parametrize(
    "kwargs",
    [
        {"pr": pull(labels=["needs-human"])},
        {"pr": pull(labels=["hold"])},
        {"pr": pull(draft=True)},
        {"pr": pull(user="someone")},
        {"issue_labels": ["needs-human"]},
    ],
    ids=["needs-human", "hold", "draft", "not-claudes", "issue-needs-human"],
)
def test_skips_pull_requests_the_loop_does_not_handle(fakes, kwargs):
    fakes_data = data([limit("2026-12-15T21:25:00Z")], **kwargs)

    code, _, calls, text = retry(fakes, fakes_data, "2026-12-16T09:00:00Z")

    assert code == 0, text
    assert posts(calls) == []


def many(count):
    return [limit(f"2026-12-15T21:{m:02d}:00Z") for m in range(10, 10 + count)]


def test_gives_up_with_needs_human_after_too_many_limit_messages(fakes):
    code, _, calls, text = retry(fakes, data(many(13)), "2026-12-17T09:00:00Z")

    assert code == 0, text
    label, comment = posts(calls)
    assert label["path"] == f"repos/{REPO}/issues/{NUMBER}/labels"
    assert "labels[]=needs-human" in label["args"]
    assert any("retry-review: gave up" in a for a in comment["args"])
    assert requests(calls) == [comment]
    assert "Gave up after 13" in text


def test_gives_up_only_once(fakes):
    bot = said(
        f"<!-- retry-review: gave up on {HEAD[:10]} -->",
        "2026-12-16T00:00:00Z",
        user="github-actions[bot]",
    )

    _, _, calls, _ = retry(fakes, data(many(13) + [bot]), "2026-12-17T09:00:00Z")

    assert posts(calls) == []


def test_no_open_pull_request(fakes):
    code, _, calls, text = retry(fakes, data([], pulls=[]), "2026-12-16T09:00:00Z")

    assert code == 0, text
    assert posts(calls) == []
    assert "Nothing to retry" in text


def test_runs_without_a_test_clock(fakes):
    tokens = {"GH_TOKEN": "agent-pat", "BOT_TOKEN": BOT_TOKEN}
    comments = [limit("2026-12-15T21:25:00Z")]

    code, _, calls, text = fakes.run("retry-review", tokens, data(comments))

    assert code == 0, text
    assert len(requests(calls)) == 1
