"""Fakes for the tests of .github/scripts/agentloop.py.

The fixture `fakes` puts a fake gh and a fake uv on PATH, runs agentloop.py commands
against them, and sends https://github.com/owner/repo.git to a local bare repository.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "agentloop.py"
REPO = "owner/repo"
PR_URL = "https://github.com/owner/repo/pull/7"

# gh: answers `gh api` from canned data and records every call. Lists come back in
# pages of 100, like GitHub's, one JSON array per page; without --paginate, only the
# first page. `gh pr create` saves the body it reads and prints PR_URL. `gh api
# --input -` saves what it reads. A POST, PATCH or PUT without canned data succeeds;
# each call named in FAKE_GH_FAIL, such as "PATCH repos/owner/repo/pulls/7", fails
# (several are separated by "|").
FAKE_GH = f"""\
import json
import os
import sys

args = sys.argv[1:]
if args[:1] == ["api"]:
    method = args[args.index("--method") + 1] if "--method" in args else "GET"
    path = next((a for a in args if a.startswith("repos/")), "")
    if "--input" in args:
        with open(os.environ["FAKE_GH_INPUT"], "w") as handle:
            handle.write(sys.stdin.read())
else:
    method, path = "CLI", ""
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    # The token shows which account a call acts as.
    token = os.environ.get("GH_TOKEN")
    call = {{"method": method, "path": path, "args": args, "token": token}}
    log.write(json.dumps(call) + "\\n")
if args[:2] == ["pr", "create"]:
    with open(os.environ["FAKE_GH_BODY"], "w") as body:
        body.write(sys.stdin.read())
    print("{PR_URL}")
    sys.exit(0)
if method == "CLI":
    sys.exit(0)
with open(os.environ["FAKE_GH_DATA"]) as handle:
    data = json.load(handle)
key = f"{{method}} {{path}}"
if key in os.environ.get("FAKE_GH_FAIL", "").split("|"):
    sys.exit("gh: Server Error (HTTP 500)")
if key not in data:
    if method in ("POST", "PATCH", "PUT"):
        print("{{}}")
        sys.exit(0)
    sys.exit("gh: Not Found (HTTP 404)")
value = data[key]
if not isinstance(value, list):
    print(json.dumps(value))
    sys.exit(0)
pages = [value[start : start + 100] for start in range(0, len(value), 100)] or [[]]
for page in pages if "--paginate" in args else pages[:1]:
    print(json.dumps(page))
"""

# uv: records every call. `uv lock` appends FAKE_UV_LOCK to uv.lock when it is set.
# `uv run ruff ...` and `uv run pytest ...` exit with FAKE_RUFF_EXIT and
# FAKE_PYTEST_EXIT, 0 by default.
FAKE_UV = """\
import os
import sys

args = sys.argv[1:]
with open(os.environ["FAKE_UV_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
if args == ["lock"]:
    if os.environ.get("FAKE_UV_LOCK"):
        with open("uv.lock", "a") as lock:
            lock.write(os.environ["FAKE_UV_LOCK"] + "\\n")
    sys.exit(0)
if args[:1] != ["run"] or len(args) < 2:
    sys.exit(f"fake uv: unexpected arguments {args}")
print(f"{args[1]} output")
sys.exit(int(os.environ.get(f"FAKE_{args[1].upper()}_EXIT", "0")))
"""


class Result(NamedTuple):
    code: int
    outputs: dict
    calls: list
    text: str


class Fakes:
    """A fake gh and uv, a bare remote, and a runner for agentloop.py commands."""

    def __init__(self, root):
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        for name, source in (("gh", FAKE_GH), ("uv", FAKE_UV)):
            tool = self.bin / name
            tool.write_text(f"#!{sys.executable}\n{source}")
            tool.chmod(0o755)
        self.data = {}
        self.remote = root / "remote.git"
        self.env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(root),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "tester",
            "GIT_AUTHOR_EMAIL": "tester@example.invalid",
            "GIT_COMMITTER_NAME": "tester",
            "GIT_COMMITTER_EMAIL": "tester@example.invalid",
            # The script pushes to and fetches from GitHub: use the bare remote.
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{self.remote}.insteadOf",
            "GIT_CONFIG_VALUE_0": f"https://github.com/{REPO}.git",
            "FAKE_GH_DATA": str(root / "gh-data.json"),
            "FAKE_GH_LOG": str(root / "gh-calls.jsonl"),
            "FAKE_GH_BODY": str(root / "pr-body.md"),
            "FAKE_GH_INPUT": str(root / "gh-input.json"),
            "FAKE_UV_LOG": str(root / "uv-calls.txt"),
            "GITHUB_OUTPUT": str(root / "github-output.txt"),
            "REPO": REPO,
        }

    def git(self, cwd, *args, check=True):
        """Run git in cwd with the test identity; return its output."""
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=self.env,
            capture_output=True,
            text=True,
            check=check,
        )
        return result.stdout

    def rev(self, cwd, rev="HEAD"):
        """The commit or tree a revision names, or "" when it does not exist."""
        return self.git(cwd, "rev-parse", "--verify", "-q", rev, check=False).strip()

    def run(self, command, env=None, data=None, cwd=None):
        """Run one agentloop.py command; return exit code, outputs, gh calls, text."""
        if data is not None:
            self.data = data
        (self.root / "gh-data.json").write_text(json.dumps(self.data))
        for name in (
            "gh-calls.jsonl",
            "uv-calls.txt",
            "github-output.txt",
            "pr-body.md",
            "gh-input.json",
        ):
            (self.root / name).unlink(missing_ok=True)
        result = subprocess.run(
            [sys.executable, str(SCRIPT), command],
            cwd=cwd or self.root,
            env={**self.env, **(env or {})},
            capture_output=True,
            text=True,
            check=False,
        )
        outputs = {}
        output = self.root / "github-output.txt"
        if output.exists():
            for line in output.read_text().splitlines():
                name, _, value = line.partition("=")
                outputs[name] = value
        calls = []
        log = self.root / "gh-calls.jsonl"
        if log.exists():
            calls = [json.loads(line) for line in log.read_text().splitlines()]
        return Result(result.returncode, outputs, calls, result.stdout + result.stderr)

    @property
    def body(self):
        """The body of the last `gh pr create`, or None."""
        path = self.root / "pr-body.md"
        return path.read_text() if path.exists() else None

    @property
    def input(self):
        """What the last `gh api --input -` read, parsed as JSON, or None."""
        path = self.root / "gh-input.json"
        return json.loads(path.read_text()) if path.exists() else None

    @property
    def uv_calls(self):
        path = self.root / "uv-calls.txt"
        return path.read_text().splitlines() if path.exists() else []


@pytest.fixture
def fakes(tmp_path):
    return Fakes(tmp_path)
