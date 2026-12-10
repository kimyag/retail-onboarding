"""Tests for a Claude run that failed: the usage-limit check and the report.

limit reads claude-code-action's run log after the Claude step failed. report tells
the issue (implement) or the pull request (fix), against the fake gh from conftest.py.
"""

import json
import re
from datetime import datetime, timezone

import pytest
from conftest import REPO, SCRIPT

WORKFLOWS = SCRIPT.parents[1] / "workflows"
WORKFLOW_TOKEN = "workflow-token"
LIMIT_TEXT = "You've hit your limit · resets 5pm (UTC)"
RESETS = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)
# Run ids are already eleven digits, longer than an issue number may be.
RUN_ID = "48456264489"


def writes(calls):
    return [call for call in calls if call["method"] != "GET"]


def assistant(text, error=None):
    content = [{"type": "text", "text": text}]
    message = {"type": "assistant", "message": {"content": content}}
    if error:
        message["error"] = error
    return message


def result(text, is_error=True):
    return {
        "type": "result",
        "subtype": "success",
        "is_error": is_error,
        "result": text,
    }


def rejected(resets_at):
    return {
        "type": "rate_limit_event",
        "rate_limit_info": {"status": "rejected", "resetsAt": resets_at},
    }


def limit(fakes, messages=None, raw=None, env=None):
    path = fakes.root / "claude-execution-output.json"
    if raw is not None:
        path.write_text(raw)
    elif messages is not None:
        path.write_text(json.dumps(messages))
    return fakes.run("limit", {"EXECUTION_FILE": str(path), **(env or {})}, {})


# limit


@pytest.mark.parametrize(
    "resets_at",
    [int(RESETS.timestamp()), int(RESETS.timestamp()) * 1000],
    ids=["seconds", "milliseconds"],
)
def test_limit_finds_the_usage_limit_and_when_it_resets(fakes, resets_at):
    messages = [
        {"type": "system", "subtype": "init", "session_id": "s"},
        rejected(resets_at),
        assistant(LIMIT_TEXT, error="rate_limit"),
        result(LIMIT_TEXT),
    ]

    code, outputs, calls, text = limit(fakes, messages)

    assert code == 0, text
    assert outputs["limited"] == "true"
    assert f'Claude said: "{LIMIT_TEXT}"' in outputs["limit_note"]
    assert "The limit resets at 2026-12-10 17:00 UTC" in outputs["limit_note"]
    assert "::notice::Claude stopped at the usage limit." in text
    assert calls == []


@pytest.mark.parametrize(
    "messages",
    [
        [result("You've reached your usage limit.")],
        [result("Your org is out of usage · add funds to continue")],
        [assistant("", error="rate_limit"), result("API Error: 429")],
    ],
    ids=["prefix-in-error-result", "org-out-of-usage", "rate-limit-error"],
)
def test_limit_counts_each_usage_limit_signal(fakes, messages):
    code, outputs, _, text = limit(fakes, messages)

    assert code == 0, text
    assert outputs["limited"] == "true"


@pytest.mark.parametrize(
    "messages",
    [
        [assistant("API Error: 500", error="server_error"), result("API Error: 500")],
        # Claude's own words never count, however they read.
        [assistant(LIMIT_TEXT), result("API Error: 500")],
        [result(LIMIT_TEXT, is_error=False)],
        # A rejected limit may have gone on with extra usage; the run then failed for
        # another reason, which still needs a person.
        [rejected(int(RESETS.timestamp())), result("Claude exceeded max turns")],
        [],
    ],
    ids=["server-error", "claude-wrote-it", "not-an-error", "rejected-only", "empty"],
)
def test_limit_ignores_other_failures(fakes, messages):
    code, outputs, _, text = limit(fakes, messages)

    assert code == 0, text
    assert outputs["limited"] == "false"
    assert outputs["limit_note"] == ""


@pytest.mark.parametrize("raw", [None, "not json", '{"type": "result"}'])
def test_limit_never_fails_on_a_missing_or_odd_log(fakes, raw):
    code, outputs, _, text = limit(fakes, raw=raw)

    assert code == 0, text
    assert outputs["limited"] == "false"


def test_limit_falls_back_to_the_log_in_runner_temp(fakes):
    log = fakes.root / "claude-execution-output.json"
    log.write_text(json.dumps([result(LIMIT_TEXT)]))

    code, outputs, _, text = fakes.run(
        "limit", {"EXECUTION_FILE": "", "RUNNER_TEMP": str(fakes.root)}, {}
    )

    assert code == 0, text
    assert outputs["limited"] == "true"


# report


def report(fakes, kind, limited="false", note="", run_id=RUN_ID, number="7"):
    env = {
        "GH_TOKEN": WORKFLOW_TOKEN,
        "KIND": kind,
        "NUMBER": number,
        "RUN_ID": run_id,
        "LIMITED": limited,
        "LIMIT_NOTE": note,
    }
    return fakes.run("report", env, {})


def comment_body(call):
    assert (call["method"], call["path"]) == ("POST", f"repos/{REPO}/issues/7/comments")
    assert call["token"] == WORKFLOW_TOKEN
    return call["args"][-1]


def test_report_at_the_limit_on_an_issue_leaves_the_labels(fakes):
    note = f'Claude said: "{LIMIT_TEXT}". The limit resets at 2026-12-10 17:00 UTC'

    code, _, calls, text = report(fakes, "implement", limited="true", note=note)

    assert code == 0, text
    [call] = writes(calls)  # one comment, and no label added or removed
    body = comment_body(call)
    assert "The Claude usage limit was reached" in body
    assert "nothing was published" in body
    assert note in body
    assert "keeps `implement-ready`" in body
    assert f"`gh run rerun {RUN_ID}`" in body
    assert f"https://github.com/{REPO}/actions/runs/{RUN_ID}" in body
    assert "needs-human" not in body


def test_report_at_the_limit_on_a_pull_request_uses_no_round(fakes):
    code, _, calls, text = report(fakes, "fix", limited="true", note="Claude said: x")

    assert code == 0, text
    [call] = writes(calls)
    body = comment_body(call)
    assert "Claude could not fix the latest Codex review" in body
    assert "This does not use up a fix round." in body
    assert f"`gh run rerun {RUN_ID}`" in body


def test_report_cleans_the_note(fakes):
    note = "@someone Closes #5\nsecond line"

    code, _, calls, text = report(fakes, "fix", limited="true", note=note)

    assert code == 0, text
    body = comment_body(writes(calls)[0])
    assert "@someone" not in body
    assert "Closes #5" not in body
    assert "\nsecond line" not in body


def test_report_on_another_failure_of_an_implement_run(fakes):
    code, _, calls, text = report(fakes, "implement")

    assert code == 0, text
    note, label, unlabel = writes(calls)
    assert comment_body(note).startswith(
        "body=The Claude implement run did not finish or changed nothing."
    )
    assert (label["method"], label["path"]) == ("POST", f"repos/{REPO}/issues/7/labels")
    assert label["args"][-1] == "labels[]=needs-human"
    assert (unlabel["method"], unlabel["path"]) == (
        "DELETE",
        f"repos/{REPO}/issues/7/labels/implement-ready",
    )
    assert all(c["token"] == WORKFLOW_TOKEN for c in (label, unlabel))


def test_report_on_another_failure_of_a_fix_run(fakes):
    code, _, calls, text = report(fakes, "fix")

    assert code == 0, text
    note, label = writes(calls)
    assert comment_body(note) == (
        "body=Claude could not fix the latest Codex review, so nothing was pushed."
        f" See the run: https://github.com/{REPO}/actions/runs/{RUN_ID}"
    )
    assert label["args"][-1] == "labels[]=needs-human"


@pytest.mark.parametrize("kind", ["implement", "fix"])
@pytest.mark.parametrize("limited", ["true", "false"])
def test_report_accepts_an_eleven_digit_run_id_and_number(fakes, kind, limited):
    # Codex on #49: a run id limited to ten digits made every report exit unposted.
    code, _, calls, text = report(
        fakes, kind, limited, run_id="12345678901", number="12345678902"
    )

    assert code == 0, text
    note = writes(calls)[0]
    assert note["path"] == f"repos/{REPO}/issues/12345678902/comments"
    assert f"https://github.com/{REPO}/actions/runs/12345678901" in note["args"][-1]


@pytest.mark.parametrize("run_id", ["", "12a", "1" * 21])
def test_report_refuses_a_run_id_that_is_not_a_number(fakes, run_id):
    code, _, calls, _ = report(fakes, "fix", run_id=run_id)

    assert code != 0
    assert writes(calls) == []


def test_report_refuses_an_unknown_kind(fakes):
    code, _, calls, _ = report(fakes, "merge")

    assert code != 0
    assert writes(calls) == []


# the workflows


def job(workflow, name):
    """The text of one job in a workflow file."""
    text = (WORKFLOWS / workflow).read_text()
    start = text.index(f"\n  {name}:\n")
    following = re.search(r"\n  [a-z-]+:\n", text[start + 1 :])
    return text[start : start + 1 + following.start()] if following else text[start:]


@pytest.mark.parametrize(
    "workflow, claude_job",
    [("claude-implement.yml", "implement"), ("claude-fix.yml", "fix")],
)
def test_a_failed_claude_step_is_checked_and_reported(workflow, claude_job):
    claude = job(workflow, claude_job)
    assert "id: claude" in claude
    assert "if: ${{ !cancelled() && steps.claude.outcome == 'failure' }}" in claude
    assert 'python3 "$RUNNER_TEMP/agentloop.py" limit' in claude
    assert "limited: ${{ steps.limit.outputs.limited }}" in claude
    assert "limit_note: ${{ steps.limit.outputs.limit_note }}" in claude

    reporting = job(workflow, "report")
    # The script needs a checkout, and so contents: read (a missing permission gave
    # the plan job its 403 in #47). It checks out main, never the pull request.
    assert "contents: read" in reporting
    assert "issues: write" in reporting
    assert "persist-credentials: false" in reporting
    assert "ref:" not in reporting
    assert "AGENT_PAT" not in reporting
    assert "run: python3 .github/scripts/agentloop.py report" in reporting
    assert f"LIMITED: ${{{{ needs.{claude_job}.outputs.limited }}}}" in reporting
    assert f"LIMIT_NOTE: ${{{{ needs.{claude_job}.outputs.limit_note }}}}" in reporting
    # The note comes from the job that ran Claude: env only, never inside run:.
    runs = [line for line in reporting.splitlines() if line.strip().startswith("run:")]
    assert runs and all("${{" not in line for line in runs)
