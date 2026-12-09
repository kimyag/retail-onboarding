"""Tests for the decisions in .github/scripts/agentloop.py.

detect and plan-fix run as subprocesses against a fake gh on PATH, which answers
from canned GitHub data and records every call. The helpers are imported directly.
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "agentloop.py"

REPO = "owner/repo"
CODEX = "chatgpt-codex-connector[bot]"
SHA = "a" * 40
OLD_SHA = "b" * 40
OLDER_SHA = "c" * 40
NEWER_SHA = "d" * 40
BRANCH = "claude/issue-21-skeleton-follow-ups"
REVIEW_ID = 300

FAKE_GH = """\
import json
import os
import sys

args = sys.argv[1:]
method = args[args.index("--method") + 1] if "--method" in args else "GET"
path = next((a for a in args if a.startswith("repos/")), "")
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps({"method": method, "path": path, "args": args}) + "\\n")
data = json.load(open(os.environ["FAKE_GH_DATA"]))
key = f"{method} {path}"
if key in data:
    print(json.dumps(data[key]))
elif method == "POST":
    print("{}")
else:
    sys.exit("gh: Not Found (HTTP 404)")
"""

spec = importlib.util.spec_from_file_location("agentloop", SCRIPT)
agentloop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agentloop)


def run_script(tmp_path, command, env, data):
    """Run one agentloop command; return (exit code, outputs, gh calls, output text)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}")
    gh.chmod(0o755)
    (tmp_path / "data.json").write_text(json.dumps(data))
    log = tmp_path / "calls.jsonl"
    output = tmp_path / "github_output"
    full_env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_GH_DATA": str(tmp_path / "data.json"),
        "FAKE_GH_LOG": str(log),
        "GITHUB_OUTPUT": str(output),
        "REPO": REPO,
        **env,
    }
    result = subprocess.run(
        [sys.executable, str(SCRIPT), command],
        env=full_env,
        capture_output=True,
        text=True,
        check=False,
    )
    outputs = {}
    if output.exists():
        for line in output.read_text().splitlines():
            name, _, value = line.partition("=")
            outputs[name] = value
    calls = []
    if log.exists():
        calls = [json.loads(line) for line in log.read_text().splitlines()]
    return result.returncode, outputs, calls, result.stdout + result.stderr


def writes(calls):
    return [call for call in calls if call["method"] != "GET"]


# detect


def detect(tmp_path, *, reviewer=CODEX, comments=()):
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
        "OUT_DIR": str(tmp_path / "out"),
    }
    return run_script(tmp_path, "detect", env, data)


def test_detect_saves_pointers_when_codex_has_findings(tmp_path):
    code, outputs, _, text = detect(tmp_path, comments=[{"id": 1}, {"id": 2}])

    assert code == 0, text
    assert outputs["findings"] == "2"
    out = tmp_path / "out"
    assert (out / "pr-number.txt").read_text().strip() == "7"
    assert (out / "review-id.txt").read_text().strip() == str(REVIEW_ID)
    assert (out / "reviewed-sha.txt").read_text().strip() == SHA


def test_detect_saves_nothing_when_codex_has_no_findings(tmp_path):
    code, outputs, _, text = detect(tmp_path, comments=[])

    assert code == 0, text
    assert outputs["findings"] == "0"
    assert not (tmp_path / "out").exists()


def test_detect_ignores_reviews_by_anyone_but_codex(tmp_path):
    code, outputs, calls, text = detect(tmp_path, reviewer="kimyag", comments=[{}])

    assert code == 0, text
    assert outputs["findings"] == "0"
    assert calls == []
    assert not (tmp_path / "out").exists()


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
    tmp_path,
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
    input_dir = tmp_path / "input"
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
        "OUT_DIR": str(tmp_path / "fix-input"),
    }
    if auto_fix is not None:
        env["AUTO_FIX"] = auto_fix
    return run_script(tmp_path, "plan-fix", env, data)


def test_round_1_with_findings_asks_claude_to_fix(tmp_path):
    code, outputs, calls, text = plan(tmp_path)

    assert code == 0, text
    assert outputs["action"] == "fix"
    assert outputs["round"] == "1"
    assert outputs["head_sha"] == SHA
    assert outputs["head_ref"] == BRANCH
    findings = (tmp_path / "fix-input" / "findings.md").read_text()
    assert "server/db.py, line 12" in findings
    assert "Rename the view." in findings
    assert "tests/test_db.py, line 3" in findings
    assert "<!--" not in findings
    assert writes(calls) == []


@pytest.mark.parametrize("auto_fix", [None, "false", "TRUE"])
def test_auto_fix_not_exactly_true_does_nothing(tmp_path, auto_fix):
    code, outputs, calls, text = plan(tmp_path, auto_fix=auto_fix)

    assert code == 0, text
    assert outputs["action"] == "off"
    assert outputs["round"] == "1"
    assert not (tmp_path / "fix-input").exists()
    assert writes(calls) == []


def test_round_counts_earlier_commits_with_codex_findings(tmp_path):
    reviews = [review(100, OLDER_SHA), review(200, OLD_SHA), review(REVIEW_ID, SHA)]
    comments = [comment(100), comment(200), comment(REVIEW_ID)]

    code, outputs, _, text = plan(tmp_path, reviews=reviews, comments=comments)

    assert code == 0, text
    assert outputs["round"] == "3"
    assert outputs["action"] == "needs-human"


def test_round_3_adds_needs_human_and_does_not_fix(tmp_path):
    reviews = [review(100, OLDER_SHA), review(200, OLD_SHA), review(REVIEW_ID, SHA)]
    comments = [comment(100), comment(200), comment(REVIEW_ID)]

    _, _, calls, _ = plan(tmp_path, reviews=reviews, comments=comments)

    assert writes(calls) == [
        {
            "method": "POST",
            "path": f"repos/{REPO}/issues/7/labels",
            "args": writes(calls)[0]["args"],
        }
    ]
    assert "labels[]=needs-human" in writes(calls)[0]["args"]
    assert not (tmp_path / "fix-input").exists()


def test_two_codex_reviews_of_one_commit_count_once(tmp_path):
    reviews = [review(100, OLD_SHA), review(150, OLD_SHA), review(REVIEW_ID, SHA)]
    comments = [comment(100), comment(150), comment(REVIEW_ID)]

    code, outputs, _, text = plan(tmp_path, reviews=reviews, comments=comments)

    assert code == 0, text
    assert outputs["round"] == "2"
    assert outputs["action"] == "fix"


def test_round_ignores_reviews_without_findings_later_reviews_and_others(tmp_path):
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

    code, outputs, _, text = plan(tmp_path, reviews=reviews, comments=comments)

    assert code == 0, text
    assert outputs["round"] == "1"


def test_head_moved_stops_without_posting(tmp_path):
    head = {"ref": BRANCH, "sha": NEWER_SHA, "repo": {"full_name": REPO}}
    pr_changes = {"head": head}

    code, outputs, calls, text = plan(tmp_path, pr_changes=pr_changes)

    assert code == 0, text
    assert outputs["action"] == "stop"
    assert "head moved" in text
    assert writes(calls) == []
    assert not (tmp_path / "fix-input").exists()


def test_review_without_findings_stops(tmp_path):
    code, outputs, calls, text = plan(tmp_path, comments=[comment(100)])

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
def test_pull_requests_claude_does_not_fix(tmp_path, pr_changes):
    run_branch = pr_changes.get("head", {}).get("ref", BRANCH)

    code, outputs, calls, text = plan(
        tmp_path, pr_changes=pr_changes, run_branch=run_branch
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
def test_forged_or_invalid_artifact_fails_without_posting(tmp_path, case):
    code, outputs, calls, text = plan(tmp_path, **case)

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


# apply_patch: the check the publish and push jobs run before they push


def git_run(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A git repository whose base commit has the rule files, a workflow and code."""
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "tester")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "tester@example.invalid")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    git_run("init", "-q")
    for path in ("AGENTS.md", "CLAUDE.md", ".github/workflows/ci.yml", "server/db.py"):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("base\n")
    git_run("add", "-A")
    git_run("commit", "-q", "-m", "base")
    return root


def make_patch(repo, change):
    """Commit a change, save it as a patch, and go back to the base commit."""
    base = agentloop.git("rev-parse", "HEAD")
    change()
    git_run("add", "-A")
    git_run("commit", "-q", "-m", "change")
    patch = agentloop.run(["git", "format-patch", "--stdout", f"{base}..HEAD"])
    input_dir = repo.parent / "input"
    input_dir.mkdir()
    (input_dir / "changes.patch").write_text(patch.stdout)
    git_run("reset", "-q", "--hard", base)
    return input_dir, base


def write(path):
    def change():
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("changed\n")

    return change


def move(source, target):
    def change():
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        git_run("mv", source, target)

    return change


def delete(path):
    return lambda: git_run("rm", "-q", path)


@pytest.mark.parametrize(
    "change, refused",
    [
        (write("AGENTS.md"), "AGENTS.md"),
        (write("CLAUDE.md"), "CLAUDE.md"),
        (delete("AGENTS.md"), "AGENTS.md"),
        (move("CLAUDE.md", "docs/old-notes.md"), "CLAUDE.md"),
        (write("server/AGENTS.md"), "server/AGENTS.md"),
        (write("CLAUDE.local.md"), "CLAUDE.local.md"),
        (write(".github/workflows/ci.yml"), ".github/workflows/ci.yml"),
        (move(".github/workflows/ci.yml", "old/ci.yml"), ".github/workflows/ci.yml"),
    ],
    ids=[
        "edit-agents-md",
        "edit-claude-md",
        "delete-agents-md",
        "move-claude-md-away",
        "add-nested-agents-md",
        "add-claude-local-md",
        "edit-workflow",
        "move-workflow-out-of-github",
    ],
)
def test_patch_touching_protected_files_is_refused(repo, capsys, change, refused):
    input_dir, base = make_patch(repo, change)

    with pytest.raises(SystemExit) as stopped:
        agentloop.apply_patch(input_dir, base)

    assert stopped.value.code == 1
    assert f"::error::Refused: the change touches {refused}." in capsys.readouterr().out


def test_patch_touching_only_code_applies(repo):
    input_dir, base = make_patch(repo, write("server/db.py"))

    assert agentloop.apply_patch(input_dir, base) == ["server/db.py"]
    assert (repo / "server" / "db.py").read_text() == "changed\n"


def test_sanitize_removes_mentions_and_closing_keywords():
    text = agentloop.sanitize("Ask @codex to look. Closes #3 and fixes: #4.", 1000)

    assert "@codex" not in text
    assert "#3" not in text and "#4" not in text
    assert agentloop.sanitize("x" * 50, 10).endswith("(cut)")
