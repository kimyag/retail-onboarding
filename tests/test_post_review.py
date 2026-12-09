"""Tests for .github/scripts/post-review.sh, run against a fake gh on PATH.

The fake gh records every call instead of talking to GitHub: the token it ran
with (GH_TOKEN), its arguments, and any JSON sent with --input.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "post-review.sh"

REPO = "owner/repo"
PR_NUMBER = "19"
SHA = "0123456789abcdef0123456789abcdef01234567"
NEWER_SHA = "f" * 40
JOB_TOKEN = "job-token"
AGENT_PAT = "agent-pat"
FIX = "@codex fix every item under Blocking in the latest review. Follow AGENTS.md."
OFF = "Automatic Codex fix is off. Fix by hand or with Codex desktop."

FAKE_GH = """\
import json
import os
import sys

args = sys.argv[1:]
call = {"token": os.environ.get("GH_TOKEN"), "args": args}
if "--input" in args:
    call["input"] = json.loads(sys.stdin.read())
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(call) + "\\n")
# The head check is the only read: gh api repos/<repo>/pulls/<n> --jq .head.sha
if args[:1] == ["api"] and "--method" not in args:
    print(os.environ["FAKE_GH_HEAD_SHA"])
"""

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None,
    reason="post-review.sh needs bash and jq",
)


def run_post_review(tmp_path, *, verdict, round_, autofix=None, head=SHA):
    """Run post-review.sh once; return the process result and the recorded calls."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}")
    gh.chmod(0o755)
    review_dir = tmp_path / "_review"
    review_dir.mkdir()
    (review_dir / "review.md").write_text("Review text\n")
    (review_dir / "verdict.txt").write_text(f"{verdict}\n")
    log = tmp_path / "calls.jsonl"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GH_TOKEN": JOB_TOKEN,
        "AGENT_PAT": AGENT_PAT,
        "REPO": REPO,
        "PR_NUMBER": PR_NUMBER,
        "HEAD_SHA": SHA,
        "ROUND": str(round_),
        "FAKE_GH_LOG": str(log),
        "FAKE_GH_HEAD_SHA": head,
    }
    if autofix is not None:
        env["CODEX_AUTOFIX"] = autofix
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = []
    if log.exists():
        calls = [json.loads(line) for line in log.read_text().splitlines()]
    return result, calls


def kind(call):
    """Name a recorded call: review, head check, comment or label."""
    args = call["args"]
    if args[:2] == ["pr", "comment"]:
        return "comment"
    path = next((arg for arg in args if arg.startswith("repos/")), "")
    if path.endswith("/reviews"):
        return "review"
    if path.endswith("/labels"):
        return "label"
    return "head check"


def body(call):
    args = call["args"]
    return args[args.index("--body") + 1]


def assert_review_submitted(call, event):
    assert kind(call) == "review"
    assert call["token"] == JOB_TOKEN
    assert call["input"] == {"commit_id": SHA, "event": event, "body": "Review text\n"}


@pytest.mark.parametrize("autofix", [None, "false", "TRUE"])
def test_switch_off_posts_the_notice_and_never_asks_codex(tmp_path, autofix):
    result, calls = run_post_review(
        tmp_path, verdict="REQUEST_CHANGES", round_=1, autofix=autofix
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert [kind(call) for call in calls] == ["review", "head check", "comment"]
    assert_review_submitted(calls[0], "REQUEST_CHANGES")
    assert body(calls[2]) == OFF
    assert calls[2]["token"] == JOB_TOKEN
    assert all(call["token"] != AGENT_PAT for call in calls)
    assert all("@codex" not in " ".join(call["args"]) for call in calls)


@pytest.mark.parametrize("round_", [1, 2])
def test_switch_exactly_true_asks_codex_with_agent_pat(tmp_path, round_):
    result, calls = run_post_review(
        tmp_path, verdict="REQUEST_CHANGES", round_=round_, autofix="true"
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert [kind(call) for call in calls] == ["review", "head check", "comment"]
    assert_review_submitted(calls[0], "REQUEST_CHANGES")
    assert body(calls[2]) == FIX
    assert calls[2]["token"] == AGENT_PAT


@pytest.mark.parametrize("autofix", ["true", None])
def test_approval_posts_only_the_review(tmp_path, autofix):
    result, calls = run_post_review(
        tmp_path, verdict="APPROVE", round_=1, autofix=autofix
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert [kind(call) for call in calls] == ["review"]
    assert_review_submitted(calls[0], "APPROVE")


@pytest.mark.parametrize("autofix", ["true", None])
def test_round_3_adds_needs_human_and_never_asks_codex(tmp_path, autofix):
    result, calls = run_post_review(
        tmp_path, verdict="REQUEST_CHANGES", round_=3, autofix=autofix
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert [kind(call) for call in calls] == ["review", "head check", "label"]
    assert_review_submitted(calls[0], "REQUEST_CHANGES")
    assert "labels[]=needs-human" in calls[2]["args"]
    assert calls[2]["token"] == JOB_TOKEN
    assert all(call["token"] != AGENT_PAT for call in calls)


@pytest.mark.parametrize(("round_", "autofix"), [(1, "true"), (1, None), (3, None)])
def test_moved_head_posts_nothing_after_the_review(tmp_path, round_, autofix):
    result, calls = run_post_review(
        tmp_path,
        verdict="REQUEST_CHANGES",
        round_=round_,
        autofix=autofix,
        head=NEWER_SHA,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert [kind(call) for call in calls] == ["review", "head check"]
    assert_review_submitted(calls[0], "REQUEST_CHANGES")


def test_invalid_verdict_posts_nothing(tmp_path):
    result, calls = run_post_review(
        tmp_path, verdict="MAYBE", round_=1, autofix="true"
    )

    assert result.returncode != 0
    assert calls == []
