"""Tests for finish, publish-pr and push-fix in .github/scripts/agentloop.py.

Each test runs the real commands in temporary git repositories, with a bare
repository standing in for GitHub and the fake gh and uv from conftest.py.
"""

import sys

import pytest
from conftest import PR_URL

BRANCH = "claude/issue-21-skeleton-follow-ups"
TOKEN = "s3cr3t-push-token"
# Eleven digits: GitHub ids are 64-bit, and run ids are already this long.
LONG_NUMBER = 12345678901
BASE_FILES = {
    ".gitignore": "_task/\n",
    "README.md": "hello\n",
    "AGENTS.md": "rules\n",
    "CLAUDE.md": "pointers\n",
    ".github/workflows/ci.yml": "name: CI\n",
    "server/db.py": "x = 1\n",
}


# Repositories


def write_files(repo, files):
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)


def commit(fakes, repo, message):
    fakes.git(repo, "add", "-A")
    fakes.git(repo, "commit", "-q", "-m", message)
    return fakes.rev(repo)


def clone(fakes, name, ref=None):
    """A full clone of the remote, like a checkout with fetch-depth 0."""
    fakes.git(fakes.root, "clone", "-q", str(fakes.remote), name)
    repo = fakes.root / name
    if ref:
        fakes.git(repo, "checkout", "-q", ref)
    return repo


@pytest.fixture
def base(fakes):
    """Create the remote with one commit on main; return that commit."""
    fakes.git(fakes.root, "init", "-q", "--bare", "-b", "main", str(fakes.remote))
    fakes.git(fakes.root, "init", "-q", "seed")
    seed = fakes.root / "seed"
    write_files(seed, BASE_FILES)
    sha = commit(fakes, seed, "base")
    fakes.git(seed, "push", "-q", str(fakes.remote), "HEAD:refs/heads/main")
    return sha


@pytest.fixture
def pr_head(fakes, base):
    """Push Claude's pull request branch; return its head commit."""
    repo = clone(fakes, "pr", base)
    write_files(repo, {"server/db.py": "x = 2\n"})
    head = commit(fakes, repo, "Implement issue 21")
    fakes.git(repo, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
    return head


def remote_head(fakes, branch=BRANCH):
    return fakes.rev(fakes.remote, f"refs/heads/{branch}")


def tree(fakes, repo, rev):
    return fakes.rev(repo, f"{rev}^{{tree}}")


# Changes Claude might make


def edit_code(fakes, repo):
    write_files(repo, {"server/db.py": "x = 3\n"})


def edit_agents_md(fakes, repo):
    write_files(repo, {"AGENTS.md": "new rules\n"})


def add_nested_claude_md(fakes, repo):
    write_files(repo, {"server/CLAUDE.md": "more rules\n"})


def delete_claude_md(fakes, repo):
    fakes.git(repo, "rm", "-q", "CLAUDE.md")


def move_workflow_out_of_github(fakes, repo):
    (repo / "old").mkdir()
    fakes.git(repo, "mv", ".github/workflows/ci.yml", "old/ci.yml")


def add_workflow_with_non_ascii_name(fakes, repo):
    write_files(repo, {".github/workflows/café.yml": "name: CI\n"})


def add_rules_in_non_ascii_directory(fakes, repo):
    write_files(repo, {"café/AGENTS.md": "more rules\n"})


PROTECTED = pytest.mark.parametrize(
    "change, refused",
    [
        (edit_agents_md, "AGENTS.md"),
        (add_nested_claude_md, "server/CLAUDE.md"),
        (delete_claude_md, "CLAUDE.md"),
        (move_workflow_out_of_github, ".github/workflows/ci.yml"),
        (add_workflow_with_non_ascii_name, ".github/workflows/café.yml"),
        (add_rules_in_non_ascii_directory, "café/AGENTS.md"),
    ],
    ids=["edit", "add", "delete", "rename", "unicode-workflow", "unicode-rule-dir"],
)


def make_patch(fakes, on, change, name="patch"):
    """Commit a change on top of `on` and save it the way finish does.

    This skips finish, so the publish and push checks can be tested on their own.
    """
    repo = clone(fakes, f"work-{name}", on)
    change(fakes, repo)
    commit(fakes, repo, "Claude's change")
    patch = fakes.git(repo, "format-patch", "--binary", "--stdout", f"{on}..HEAD")
    input_dir = fakes.root / name
    input_dir.mkdir()
    (input_dir / "changes.patch").write_text(patch)
    (input_dir / "base-sha.txt").write_text(on + "\n")
    return input_dir, repo


# finish


def finish(fakes, repo, **env):
    return fakes.run(
        "finish",
        {
            "BASE_SHA": fakes.rev(repo, "origin/main"),
            "OUT_DIR": str(fakes.root / "out"),
            **env,
        },
        cwd=repo,
    )


def dropped(fakes):
    return (fakes.root / "out" / "dropped.txt").read_text().splitlines()


def test_finish_and_publish_pr_carry_the_change_to_github_unchanged(fakes, base):
    claude = clone(fakes, "claude")
    edit_code(fakes, claude)
    # Claude commits a new text file, a binary file and a CRLF file with its change.
    write_files(
        claude,
        {
            "notes/plan.md": "next steps\n",
            "data/sample.bin": bytes(range(256)) * 4,
            "notes/crlf.txt": b"first\r\nsecond\r\n",
        },
    )
    commit(fakes, claude, "Claude's own commit")
    write_files(claude, {"_task/summary.md": "Changed x.\n"})

    code, outputs, _, text = finish(fakes, claude)

    assert code == 0, text
    assert outputs["changed"] == "true"
    log = fakes.git(claude, "log", "--format=%s", f"{base}..HEAD").splitlines()
    assert log == ["Claude's own commit"]
    assert fakes.git(claude, "ls-files", "_task") == ""
    out = fakes.root / "out"
    assert (out / "base-sha.txt").read_text().strip() == base
    assert (out / "summary.md").read_text() == "Changed x.\n"
    assert dropped(fakes) == []
    assert fakes.uv_calls == ["lock", "run ruff check .", "run pytest"]

    code, _, _, text = publish(fakes, out)

    assert code == 0, text
    # The tree comparison covers both the binary file and the CRLF text file.
    assert tree(fakes, fakes.remote, remote_head(fakes)) == tree(fakes, claude, "HEAD")
    binary = "data/sample.bin"
    assert fakes.rev(fakes.remote, f"{BRANCH}:{binary}") == fakes.rev(
        claude, f"HEAD:{binary}"
    )
    assert "Dropped files" not in fakes.body


def test_finish_drops_what_claude_did_not_commit(fakes, base):
    claude = clone(fakes, "claude")
    edit_code(fakes, claude)
    commit(fakes, claude, "Claude's own commit")
    write_files(
        claude,
        {
            "tests/test_tmp_debug.py": "",  # an empty scratch file, as on PR #26
            "scratch/notes.txt": "try this\n",
            "README.md": "edited, not committed\n",
            "staged.py": "y = 1\n",
            "_task/summary.md": "Changed x.\n",
        },
    )
    fakes.git(claude, "add", "staged.py")

    code, outputs, _, text = finish(fakes, claude)

    assert code == 0, text
    assert outputs["changed"] == "true"
    log = fakes.git(claude, "log", "--format=%s", f"{base}..HEAD").splitlines()
    assert log == ["Claude's own commit"]
    assert fakes.git(claude, "status", "--porcelain") == ""
    assert (claude / "README.md").read_text() == "hello\n"
    for gone in ("tests/test_tmp_debug.py", "scratch", "staged.py"):
        assert not (claude / gone).exists(), gone
    assert (claude / "_task" / "summary.md").exists()
    assert (fakes.root / "out" / "summary.md").read_text() == "Changed x.\n"
    names = ["README.md", "scratch/notes.txt", "staged.py", "tests/test_tmp_debug.py"]
    assert dropped(fakes) == names
    notice = f"::notice::Dropped 4 files Claude did not commit: {', '.join(names)}."
    assert notice in text
    patch = (fakes.root / "out" / "changes.patch").read_text()
    assert "test_tmp_debug" not in patch
    assert "server/db.py" in patch


def test_finish_drops_a_change_claude_did_not_commit_at_all(fakes, base):
    claude = clone(fakes, "claude")
    edit_code(fakes, claude)

    code, outputs, _, text = finish(fakes, claude)

    assert code == 0, text
    assert outputs["changed"] == "false"
    assert dropped(fakes) == ["server/db.py"]
    assert (claude / "server" / "db.py").read_text() == "x = 1\n"
    assert not (fakes.root / "out" / "changes.patch").exists()


def test_finish_keeps_task_files_when_a_commit_stops_ignoring_them(fakes, base):
    claude = clone(fakes, "claude")
    edit_code(fakes, claude)
    write_files(claude, {".gitignore": ""})
    commit(fakes, claude, "Claude's own commit")
    write_files(claude, {"_task/summary.md": "Changed x.\n", "_task/issue.md": "#21\n"})

    code, outputs, _, text = finish(fakes, claude)

    assert code == 0, text
    assert dropped(fakes) == []
    assert (claude / "_task" / "issue.md").exists()
    assert (fakes.root / "out" / "summary.md").read_text() == "Changed x.\n"


@pytest.mark.skipif(sys.platform == "win32", reason="no line breaks in Windows names")
def test_finish_escapes_line_breaks_in_dropped_names(fakes, base):
    claude = clone(fakes, "claude")
    edit_code(fakes, claude)
    commit(fakes, claude, "Claude's own commit")
    write_files(claude, {"evil\n::error::x.py": ""})

    code, _, _, text = finish(fakes, claude)

    assert code == 0, text
    assert dropped(fakes) == ["evil\\n::error::x.py"]
    assert not any(line.startswith("::error::") for line in text.splitlines())


def test_finish_writes_the_check_results(fakes, base):
    claude = clone(fakes, "claude")
    edit_code(fakes, claude)
    commit(fakes, claude, "Claude's own commit")

    code, outputs, _, text = finish(fakes, claude, FAKE_PYTEST_EXIT="1")

    assert code == 0, text
    assert outputs["changed"] == "true"
    out = fakes.root / "out"
    assert (out / "checks.md").read_text().splitlines() == [
        "| Check | Result |",
        "| --- | --- |",
        "| uv lock | pass |",
        "| ruff | pass |",
        "| pytest | fail (exit 1) |",
    ]
    assert (out / "pytest.txt").read_text() == "pytest output\n"


def test_finish_commits_an_updated_lock_file(fakes, base):
    claude = clone(fakes, "claude")
    edit_code(fakes, claude)
    commit(fakes, claude, "Claude's own commit")

    code, _, _, text = finish(fakes, claude, FAKE_UV_LOCK="locked")

    assert code == 0, text
    assert fakes.git(claude, "log", "-1", "--format=%s").strip() == "Update uv.lock"
    assert "uv.lock" in (fakes.root / "out" / "changes.patch").read_text()


def test_finish_replaces_a_lock_file_claude_left_with_its_own(fakes, base):
    claude = clone(fakes, "claude")
    edit_code(fakes, claude)
    commit(fakes, claude, "Claude's own commit")
    write_files(claude, {"uv.lock": "claude's lock\n"})

    code, _, _, text = finish(fakes, claude, FAKE_UV_LOCK="locked")

    assert code == 0, text
    assert dropped(fakes) == ["uv.lock"]
    log = fakes.git(claude, "log", "--format=%s", f"{base}..HEAD").splitlines()
    assert log == ["Update uv.lock", "Claude's own commit"]
    assert fakes.git(claude, "show", "HEAD:uv.lock") == "locked\n"


def test_finish_reports_no_change(fakes, base):
    claude = clone(fakes, "claude")
    out = fakes.root / "out"
    out.mkdir()
    (out / "dropped.txt").write_text("planted by Claude\n")

    code, outputs, _, text = finish(fakes, claude)

    assert code == 0, text
    assert outputs["changed"] == "false"
    assert not (out / "changes.patch").exists()
    assert dropped(fakes) == []


@PROTECTED
def test_finish_refuses_protected_paths(fakes, base, change, refused):
    claude = clone(fakes, "claude")
    change(fakes, claude)
    commit(fakes, claude, "Claude's change")

    code, outputs, _, text = finish(fakes, claude)

    assert code == 1
    assert f"::error::Refused: the change touches {refused}." in text
    assert "changed" not in outputs
    assert not (fakes.root / "out" / "changes.patch").exists()


# publish-pr


def publish(fakes, input_dir, number=21):
    return fakes.run(
        "publish-pr",
        {
            "ISSUE_NUMBER": str(number),
            "ISSUE_TITLE": "Skeleton follow-ups",
            "INPUT_DIR": str(input_dir),
            "GH_TOKEN": TOKEN,
            "PUSH_TOKEN": TOKEN,
            "RUN_URL": "https://example.invalid/run/1",
        },
        cwd=clone(fakes, f"publish-{input_dir.name}"),
    )


def test_publish_pr_pushes_the_branch_and_opens_the_pull_request(fakes, base):
    input_dir, work = make_patch(fakes, base, edit_code)
    (input_dir / "summary.md").write_text("Ask @codex to look. Fixes #5.\n")
    (input_dir / "checks.md").write_text("| Check | Result |\n| ruff | pass |\n")

    code, outputs, calls, text = publish(fakes, input_dir)

    assert code == 0, text
    assert TOKEN not in text
    assert outputs["pr_url"] == PR_URL
    assert fakes.git(fakes.remote, "log", "-1", "--format=%s", BRANCH).strip() == (
        "Claude's change"
    )
    assert tree(fakes, fakes.remote, remote_head(fakes)) == tree(fakes, work, "HEAD")
    assert [call["args"] for call in calls] == [
        [
            "pr", "create", "--repo", "owner/repo", "--base", "main",
            "--head", BRANCH, "--title", "Skeleton follow-ups", "--body-file", "-",
        ],
        ["pr", "comment", PR_URL, "--body", "@codex review"],
        ["issue", "edit", "21", "--repo", "owner/repo", "--remove-label",
         "implement-ready"],
    ]  # fmt: skip
    body = fakes.body
    assert body.startswith("Closes #21.\n")
    assert "Ask @​codex to look. Fixes issue 5." in body
    assert "| ruff | pass |" in body
    assert "Files changed: 1. Run: https://example.invalid/run/1" in body
    assert "Dropped files" not in body


def test_publish_pr_accepts_an_eleven_digit_issue_number(fakes, base):
    input_dir, _ = make_patch(fakes, base, edit_code)

    code, _, calls, text = publish(fakes, input_dir, number=LONG_NUMBER)

    assert code == 0, text
    branch = f"claude/issue-{LONG_NUMBER}-skeleton-follow-ups"
    assert remote_head(fakes, branch)
    assert calls[0]["args"][calls[0]["args"].index("--head") + 1] == branch
    assert calls[-1]["args"][:3] == ["issue", "edit", str(LONG_NUMBER)]
    assert fakes.body.startswith(f"Closes #{LONG_NUMBER}.\n")


def test_publish_pr_lists_the_dropped_files(fakes, base):
    input_dir, _ = make_patch(fakes, base, edit_code)
    (input_dir / "dropped.txt").write_text(
        "tests/test_tmp_debug.py\nfixes #5 `x`.py\n@codex.md\n"
    )

    code, _, _, text = publish(fakes, input_dir)

    assert code == 0, text
    body = fakes.body
    assert body.endswith(
        "\n\n## Dropped files\n\n"
        "The workflow publishes only Claude's commits. It dropped these files,"
        " which Claude left uncommitted or untracked:\n\n"
        "- `tests/test_tmp_debug.py`\n"
        "- `fixes issue 5 'x'.py`\n"
        "- `@​codex.md`\n"
    )


def test_publish_pr_refuses_an_existing_branch(fakes, base, pr_head):
    input_dir, _ = make_patch(fakes, base, edit_code)

    code, _, calls, text = publish(fakes, input_dir)

    assert code == 1
    assert f"The branch {BRANCH} already exists." in text
    assert remote_head(fakes) == pr_head
    assert calls == []


@PROTECTED
def test_publish_pr_refuses_protected_paths(fakes, base, change, refused):
    input_dir, _ = make_patch(fakes, base, change)

    code, _, calls, text = publish(fakes, input_dir)

    assert code == 1
    assert f"::error::Refused: the change touches {refused}." in text
    assert remote_head(fakes) == ""
    assert calls == []


# push-fix


def push_fix(fakes, input_dir, head, current_head=None, body=None, number=7, **env):
    """Run push-fix for the PR head `head`, with GitHub reporting `current_head`."""
    pr = {"head": {"sha": current_head or head}, "body": body}
    return fakes.run(
        "push-fix",
        {
            "PR_NUMBER": str(number),
            "HEAD_SHA": head,
            "HEAD_REF": BRANCH,
            "INPUT_DIR": str(input_dir),
            "GH_TOKEN": TOKEN,
            "PUSH_TOKEN": TOKEN,
            **env,
        },
        data={f"GET repos/owner/repo/pulls/{number}": pr},
        cwd=clone(fakes, f"push-{input_dir.name}"),
    )


def comments(calls):
    return [call["args"] for call in calls if call["method"] == "CLI"]


def body_edits(calls):
    return [call for call in calls if call["method"] == "PATCH"]


CODEX_REVIEW = ["pr", "comment", "7", "--repo", "owner/repo", "--body", "@codex review"]
DROPPED_INTRO = (
    "The workflow publishes only Claude's commits. It dropped these files,"
    " which Claude left uncommitted or untracked:"
)


def test_push_fix_pushes_the_fix_and_asks_codex_to_review(fakes, pr_head):
    input_dir, work = make_patch(fakes, pr_head, edit_code)
    (input_dir / "dropped.txt").write_text("")

    code, _, calls, text = push_fix(fakes, input_dir, pr_head)

    assert code == 0, text
    assert TOKEN not in text
    new_head = remote_head(fakes)
    assert fakes.rev(fakes.remote, f"{new_head}^") == pr_head
    assert tree(fakes, fakes.remote, new_head) == tree(fakes, work, "HEAD")
    assert comments(calls) == [CODEX_REVIEW]
    assert body_edits(calls) == []


def test_push_fix_accepts_an_eleven_digit_pull_request(fakes, pr_head):
    input_dir, _ = make_patch(fakes, pr_head, edit_code)
    (input_dir / "dropped.txt").write_text("")

    code, _, calls, text = push_fix(fakes, input_dir, pr_head, number=LONG_NUMBER)

    assert code == 0, text
    assert fakes.rev(fakes.remote, f"{remote_head(fakes)}^") == pr_head
    assert comments(calls) == [
        ["pr", "comment", str(LONG_NUMBER), "--repo", "owner/repo", "--body",
         "@codex review"],
    ]  # fmt: skip


def test_push_fix_lists_the_dropped_files_in_the_pr_body(fakes, pr_head):
    input_dir, _ = make_patch(fakes, pr_head, edit_code)
    (input_dir / "dropped.txt").write_text("scratch.py\n")

    code, _, calls, text = push_fix(fakes, input_dir, pr_head, body="Closes #21.\n")

    assert code == 0, text
    assert comments(calls) == [CODEX_REVIEW]
    edits = body_edits(calls)
    assert [call["path"] for call in edits] == ["repos/owner/repo/pulls/7"]
    assert calls.index(edits[0]) > [call["args"] for call in calls].index(CODEX_REVIEW)
    short = fakes.git(fakes.remote, "rev-parse", "--short", remote_head(fakes)).strip()
    assert fakes.input == {
        "body": f"Closes #21.\n\n## Dropped files\n\n{DROPPED_INTRO}\n\n"
        f"Fix `{short}`:\n\n- `scratch.py`\n"
    }


def test_push_fix_adds_to_an_existing_dropped_files_section(fakes, pr_head):
    input_dir, _ = make_patch(fakes, pr_head, edit_code)
    (input_dir / "dropped.txt").write_text("again.py\n")
    body = f"Closes #21.\n\n## Dropped files\n\n{DROPPED_INTRO}\n\n- `first.py`\n"

    code, _, _, text = push_fix(fakes, input_dir, pr_head, body=body)

    assert code == 0, text
    short = fakes.git(fakes.remote, "rev-parse", "--short", remote_head(fakes)).strip()
    assert fakes.input == {"body": f"{body}\nFix `{short}`:\n\n- `again.py`\n"}


def test_push_fix_still_pushes_when_the_pr_body_cannot_be_edited(fakes, pr_head):
    input_dir, work = make_patch(fakes, pr_head, edit_code)
    (input_dir / "dropped.txt").write_text("scratch.py\n")

    code, _, calls, text = push_fix(
        fakes, input_dir, pr_head, FAKE_GH_FAIL="PATCH repos/owner/repo/pulls/7"
    )

    assert code == 0, text
    assert "::warning::Could not list the dropped files" in text
    assert tree(fakes, fakes.remote, remote_head(fakes)) == tree(fakes, work, "HEAD")
    assert comments(calls) == [CODEX_REVIEW]


def test_push_fix_pushes_nothing_when_the_pr_head_moved(fakes, pr_head):
    input_dir, _ = make_patch(fakes, pr_head, edit_code)

    code, _, calls, text = push_fix(fakes, input_dir, pr_head, current_head="d" * 40)

    assert code == 0, text
    assert "::notice::The head moved to dddd" in text
    assert remote_head(fakes) == pr_head
    assert comments(calls) == []


def test_push_fix_pushes_nothing_when_the_branch_moved(fakes, pr_head):
    input_dir, _ = make_patch(fakes, pr_head, edit_code)
    other = clone(fakes, "other", pr_head)
    write_files(other, {"README.md": "pushed meanwhile\n"})
    moved = commit(fakes, other, "Pushed meanwhile")
    fakes.git(other, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")

    code, _, calls, text = push_fix(fakes, input_dir, pr_head)

    assert code == 0, text
    assert "::notice::The branch moved. Nothing is pushed." in text
    assert remote_head(fakes) == moved
    assert comments(calls) == []


def test_push_fix_refuses_a_patch_made_on_another_commit(fakes, base, pr_head):
    input_dir, _ = make_patch(fakes, base, edit_code)

    code, _, calls, text = push_fix(fakes, input_dir, pr_head)

    assert code == 1
    assert "The patch was not made on the reviewed commit." in text
    assert remote_head(fakes) == pr_head
    assert calls == []


@PROTECTED
def test_push_fix_refuses_protected_paths(fakes, pr_head, change, refused):
    input_dir, _ = make_patch(fakes, pr_head, change)

    code, _, calls, text = push_fix(fakes, input_dir, pr_head)

    assert code == 1
    assert f"::error::Refused: the change touches {refused}." in text
    assert remote_head(fakes) == pr_head
    assert comments(calls) == []
