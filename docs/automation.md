# Automation

This repository builds its code with two AI agents and one person. Claude writes the code for each GitHub issue, through the Claude Code GitHub Action on the owner's Claude subscription. Codex, OpenAI's coding agent, reviews each pull request through its GitHub integration on the owner's ChatGPT plan, so no OpenAI API key is involved. The owner, the person who runs the repository, writes the issues and reviews what the loop hands back: the queue starts each issue, and the merge workflow merges each pull request that Codex and every check passed.

## Phases and labels

Issues are grouped into six milestones, one per build phase, worked through in order:

| Milestone | Covers |
|---|---|
| Phase 1: Foundation | Repo skeleton, data samples, planted faults. |
| Phase 2: Server tools | Fact tools and retail checks. |
| Phase 3: Cleaning | Cleaning plan, fixes, validation. |
| Phase 4: Skill and evaluation | First skill, scoring, first full run on the real data. |
| Phase 5: Advanced AI | Mapping memory, three agents with the critic loop. |
| Phase 6: Proof and polish | Reuse run on the second dataset, README and results. |

Every issue carries one label from each of the first three groups. The fourth group tracks the automation.

- **Area**: the part of the project the issue touches. `area:repo`, `area:data`, `area:server`, `area:cleaning`, `area:skill`, `area:eval`, `area:docs`, `area:automation`.
- **Type**: the kind of change. `type:feature`, `type:fix`, `type:docs`.
- **Size**: how much work it is. `size:S`, `size:M`, `size:L`. `size:L` means the issue is too big for one pull request: split it before it starts.
- **Status**: `implement-ready` starts Claude on the issue. `needs-human` means a person decides what happens next: on a pull request, the fix loop stopped or the pull request changes the dependencies; on an issue, its implement run failed. `manual` keeps the queue from ever starting the issue; the queue adds it itself to the next phase when it cannot pause. `hold`, on a pull request or on its issue, keeps the merge workflow from merging it.

Only `implement-ready` starts the automation. After each merge, once CI on main passes, the queue (see "The queue") adds it to the next ready issue, and the owner can also add it by hand. Milestones set the queue's order; they and the other labels never trigger a run. One issue is in progress at a time.

## How the loop works

1. **Start.** The queue or the owner adds the label `implement-ready` to an issue. That starts `claude-implement.yml`.
2. **Implement.** The job `implement` checks out main and runs uv sync. Claude then reads the issue from a file, `_task/issue.md`, written from environment variables, and treats it as data. Claude follows AGENTS.md, writes the change and its tests, runs ruff and pytest, deletes its scratch files, and commits the files that belong to the change. Its tools are Read, Glob, Grep, Edit and Write, plus Bash only for `uv sync`, `uv lock`, `uv add`, `uv remove`, `uv run ruff`, `uv run pytest`, `rm`, and `git status`, `git diff`, `git add` and `git commit`. The job has a read-only token, so it cannot push. After Claude, the workflow itself drops everything Claude did not commit (uncommitted changes and untracked files; ignored files such as `_task/` stay), so only Claude's own commits are published. It then runs `uv lock` and commits `uv.lock` if that changed it, runs ruff and pytest, refuses any change to the protected paths (see below), and saves the commits as a patch.
3. **Publish.** The job `publish` applies the patch to the same commit of main and checks the paths again. It then pushes the branch `claude/issue-<n>-<short-title>`, opens a pull request with "Closes #n", the check results, Claude's summary and, if the workflow dropped any files, their names under "Dropped files", and comments "@codex review". It also removes `implement-ready`. All of this uses `AGENT_PAT`, so it comes from the owner's account: CI starts, and Codex reviews. If any of it fails, or Claude changed nothing, the issue gets a comment with a link to the run and the label `needs-human`, so the queue does not start it again. The one exception is the Claude usage limit (see "Other rules").
4. **Review.** Codex reviews the pull request against the "Review guidelines" in AGENTS.md. If it finds nothing, it says so in a comment. If it finds problems, it submits a review with inline findings.
5. **Fix.** A Codex review with inline findings starts two workflows:
   - `review-detect.yml` runs on every submitted review, with no secrets and a read-only token. If the reviewer is `chatgpt-codex-connector[bot]` and the review has inline findings, it saves the PR number, the review id and the reviewed commit as an artifact.
   - `claude-fix.yml` starts when that run completes, and runs from main. It treats the artifact as a pointer only, and checks it against the GitHub API:
     - the review exists, is by Codex and is on that commit;
     - the pull request is open, is not a draft, comes from this repository, is on a `claude/` branch, and has no `needs-human` label;
     - its head is still the reviewed commit. If the head moved, it stops, because a newer review is coming.
   - In rounds 1 and 2, if the repository variable `AUTO_FIX` is `true`, Claude fixes the findings with the same tools and limits as in step 2. A separate job then checks the head again, pushes the fix with `AGENT_PAT` and comments "@codex review". If the workflow dropped files from the fix, that job adds their names under "Dropped files" in the pull request body. Codex reviews again, and step 5 repeats.
   - In round 3, the pull request gets the label `needs-human` and the comment "Codex still found problems after 3 rounds. A human needs to look.", and the loop stops. Both come from the workflow's own token, as `github-actions[bot]`; the comment is what notifies the owner, since adding a label notifies no one.
6. **Merge.** When Codex's clean comment names the pull request's head commit and every check on that commit passed, `merge.yml` squash-merges it, unless the pull request or its issue has `needs-human` or `hold`. A pull request that changes `pyproject.toml` or `uv.lock` is not merged: it gets `needs-human` and a comment from `github-actions[bot]`, so GitHub notifies the owner, who reviews the dependencies and merges it by hand. The merge closes the issue, and the queue starts the next one. See "The merge".

The round is the number of earlier commits on the pull request that got a Codex review with inline findings, plus one. A commit counts once, however many reviews it got.

Other rules of the loop:

- `ci.yml` runs ruff and pytest on every pull request and on every push to main.
- Only one implement run per issue, and one fix run per branch, goes at a time. A running job is never cancelled.
- Fixes run only on `claude/` branches, so Claude never pushes to a branch the owner opened. Codex still reviews those pull requests when asked.
- Codex reviews only when asked, so every "@codex review" comment comes from the workflow, posted with `AGENT_PAT` from the owner's account.
- No job that holds `AGENT_PAT` runs code from the repository. Claude's code (uv lock, ruff, pytest) runs only in the jobs that have no write token, and the publishing jobs only apply the patch, check its paths and push.
- The workflow refuses any change to the protected paths, so the agents cannot change the workflows that run them or the rules they follow. The protected paths are:
  - everything under `.github/`;
  - `.claude/settings*.json`;
  - every `AGENTS.md` and `CLAUDE.md`, in any folder and in any letter case, plus `AGENTS.override.md` and `CLAUDE.local.md`. Codex and Claude Code also read copies in subfolders, and the override and local files take precedence.

  The check runs twice: in the job that runs Claude, and again in the publish or push job before anything is pushed. Edits, new files, deletions and renames are all refused, including a rename out of a protected path. The check reads file names exactly as stored, so a name with accents or other unusual characters cannot hide a protected path. A refused change fails the run, nothing is pushed, and the issue or pull request gets a comment. When an issue really needs one of these files changed, the owner changes it by hand. Codex also treats any unrequested change under `.github/` as a P1.
- Issue titles and bodies, review text and Claude's summary reach the scripts only through the GitHub API, environment variables or files, never written into a workflow command. Claude's summary loses its @mentions and closing keywords before it goes into a pull request.
- If Claude cannot finish a fix, the pull request gets a comment and the label `needs-human`.
- If the Claude step of an implement or fix run fails because the Claude usage limit was reached, the run is not the task's fault, so no label changes. The job that ran Claude reads the action's run log, `claude-execution-output.json`, and counts only the error path: an assistant message with the error `rate_limit`, or error text that starts with one of the Agent SDK's usage-limit messages. Claude's own words never count. The report job then posts, from `github-actions[bot]`, that the limit was reached, Claude's message and the reset time when the log gives one, and how to re-run the run: `gh run rerun <run id>`. An issue keeps `implement-ready`, so the queue starts nothing else meanwhile. A pull request gets no `needs-human`, so the re-run fixes the same Codex review. Rounds count Codex's reviewed commits, and a failed fix adds none, so the re-run is the same round. A run that hits its 120-minute timeout is cancelled, and is handled like any other failure.

## The queue

`queue.yml` starts the next issue by itself, so the issues are worked through one after another without anyone adding labels.

- It runs when CI finishes on main, as it does after every merge, and whenever an issue is closed, and only when the repository variable `AUTO_QUEUE` is `true`. It can also be started by hand with `gh workflow run queue.yml`.
- It starts nothing while any issue has `implement-ready` or any `claude/` pull request is open, so one issue is in progress at a time.
- It starts nothing until CI passed on main's head commit, judged by the latest CI run for that commit. While that run is queued or running, the queue waits, and the run's end starts it again. If the run failed, the queue posts a comment from `github-actions[bot]` on the last merged pull request, once per failing commit, with a link to the run. Fix main, or re-run CI if the failure was a fluke; the queue goes on when CI on main passes.
- It pauses after each phase. When the issue closed last leaves its milestone with no open issue, the queue sets `AUTO_QUEUE` to `false` and posts, from `github-actions[bot]`, "Phase complete. Review it, then set AUTO_QUEUE to true to continue." on the pull request that closed that issue, or on the issue if no pull request did. The comment carries a hidden marker, trusted only from `github-actions[bot]`: once the owner sets `AUTO_QUEUE` back to `true` and runs `gh workflow run queue.yml`, the queue sees it and starts the next phase. Only the milestone of the issue closed last counts, so a phase is never paused after the next one has started.
- If it cannot set `AUTO_QUEUE` to `false`, for example because `AGENT_PAT` lacks "Variables: Read and write", the pause fails closed. The queue adds `manual` to every open issue of the next phase (the next milestone that has open issues), posts from `github-actions[bot]` on the same pull request why the pause failed, and fails the run. The comment lists exactly the issues it marked; an issue that already had `manual` is left alone and named as such. The labels and the comment use the workflow's own token, in case `AGENT_PAT` is what is broken. Every later run tries the pause again and fails until the variable can be set. The comment carries its own hidden marker, so it is posted only once, and that marker never counts as the pause. Later phases are not marked. While the next phase is marked, nothing in it starts, even after an issue of another phase closes and the queue stops trying the pause.
- Otherwise it looks at the open issues opened by the owner, a member or a collaborator, without `implement-ready`, `needs-human` or `manual`, and keeps those whose "Depends on" issues are all closed. The repository is public, so anyone can open an issue; the queue never starts one opened by someone without access, and the owner decides about those. It adds `implement-ready` to the first of them by milestone (milestone number order, issues without a milestone last), then by issue number.
- It reads one line per issue: the only line under the "Depends on" heading of the Task template, or a line "Depends on: ...". The line must be "None" or issue numbers only, such as "#5, #16". An issue whose line is missing, says anything else, or names an issue that does not exist is skipped, with a warning in the run log. The log lists every issue it looked at and why it was or was not started.
- It adds the label and sets `AUTO_QUEUE` with `AGENT_PAT`, from the `agents` environment, because a label added with the workflow's own token would not start `claude-implement.yml`, and that token cannot change variables. Its comments use the workflow's own token, so they come from `github-actions[bot]` and GitHub notifies the owner; that token also reads CI's runs. Like the publish jobs, it runs only the loop script from main. It runs on CI's `workflow_run`, issue and manual events rather than on the pull request event, because a pull request event runs on the pull request's merge ref, which the environment refuses.
- A merge that closes an issue starts the queue twice: at once for the closed issue, while CI on main is still running, and again when CI finishes. Queue runs go one at a time, so a later run sees the label an earlier one added.

## The merge

`merge.yml` merges Claude's pull requests once Codex and every check have passed them, so a finished issue reaches main and the queue moves on without anyone clicking merge.

- It runs when Codex comments on a pull request, when CI finishes on a pull request, when another app's checks finish (such as the secret scan), and by hand with `gh workflow run merge.yml`. It runs only when the repository variable `AUTO_MERGE` is `true`.
- It looks only at Claude's pull requests: open, not a draft, from this repository, on a `claude/` branch and opened by the owner's account, as the publish job does. The owner's own pull requests are never merged by it.
- Codex must have passed the head commit: a comment by `chatgpt-codex-connector[bot]` that says "Didn't find any major issues" and names that commit, and no Codex review with inline findings on it. The same text from anyone else, or about an older commit, does not count. If Codex ever answers with a 👍 reaction instead of a comment, nothing merges, and the owner merges by hand.
- Every check must have passed on the head commit: the CI check `test`, and every other check and commit status, each finished as success, neutral or skipped. When a check is re-run, its latest result counts.
- It never merges a pull request labeled `needs-human` or `hold`, or one whose issue has either label. A pull request that changes `pyproject.toml` or `uv.lock` gets `needs-human` and a comment instead, because new dependencies need a person's review. Both come from the workflow's own token, as `github-actions[bot]`, so GitHub notifies the owner; from `AGENT_PAT` they would come from the owner's own account, and GitHub does not notify people about their own comments.
- It squash-merges with the head commit it checked, so GitHub refuses the merge if anything was pushed in between. A refused merge is a warning in the run log; the next event checks again.
- It merges with `AGENT_PAT`, from the `agents` environment, because a merge with the workflow's own token would not start CI on main or the queue. `AGENT_PAT` is the owner's token, and main's branch rule does not bind the owner, so these checks are what stand between a pull request and main. The job reads nothing from the event, never checks out or runs pull request code, and checks every open pull request from Claude against the GitHub API. Runs go one at a time.
- With `AUTO_QUEUE`, `AUTO_FIX` and `AUTO_MERGE` all `true`, the loop works through the issues with no one in it: start, implement, review, fix, merge, next issue. With `AUTO_MERGE` set to `false`, each finished pull request waits for the owner, and nothing new starts until it is merged or closed.

## The Codex usage limit

When Codex has no usage left, it answers "@codex review" with "You have reached your Codex usage limits for code reviews" and reviews nothing. `merge.yml` then correctly merges nothing, and no later event wakes the pull request up. `retry-review.yml` does.

- It runs every 30 minutes and by hand with `gh workflow run retry-review.yml`. It runs only when the repository variable `AUTO_FIX` or `AUTO_MERGE` is `true`.
- It looks at Claude's pull requests, with the same rules as `merge.yml`: open, not a draft, from this repository, on a `claude/` branch, opened by the owner's account, and not labeled `needs-human` or `hold`, on the pull request or its issue.
- It asks again only when all of these hold: Codex has not passed the head commit and has no review on it; a comment by `chatgpt-codex-connector[bot]` with the limit message is newer than the head commit; no "@codex review" from the owner is newer than that message; the wait has passed; and every check on the head commit passed. The same text from anyone else does not count.
- Codex gives no reset time, so the wait is 30 minutes after the first limit message on a commit and doubles with each later one, up to 6 hours.
- After more than 12 limit messages on one commit it stops: the workflow's own token adds `needs-human` and a comment, once, so GitHub notifies the owner. Ask for a review by hand when Codex has usage again, then remove the label.
- The request is posted with `AGENT_PAT`, from the `agents` environment, like every request for a review. The job reads nothing from the event and never checks out or runs pull request code. When Codex answers clean, its comment starts `merge.yml`; when it has findings, `review-detect.yml` starts the fix loop. Neither needs the owner.

## Why the secrets live in an environment

Repository secrets are handed to every workflow run, including runs for pull request branches. A pull request can change a workflow file, and for a branch in this repository that changed workflow runs with the repository's secrets. So any branch Claude pushes could, in principle, read `CLAUDE_CODE_OAUTH_TOKEN` and `AGENT_PAT`.

That is why both secrets live only in the GitHub environment `agents`. Its deployment branch policy allows only main. A job gets the secrets only if it declares `environment: agents` and runs on main. Jobs that start from issue events (`claude-implement.yml`), from comments or check suites (`merge.yml`) or from `workflow_run` (`claude-fix.yml`, `merge.yml`, `queue.yml`) run on main, so they get them. A job for a pull request or a review runs on the pull request's merge ref, so GitHub refuses it the environment, even if the pull request edits a workflow to ask for it. For the same reason, the repository must keep no repository-level copies of these secrets.

The fix loop has two stages for the same reason. `review-detect.yml` starts from the review itself, so it runs the pull request's copy of the workflow and gets no secrets. Its artifact could be forged, so `claude-fix.yml` uses it only as a pointer and checks everything against the GitHub API.

The jobs are split by what they may do. The jobs that run Claude hold the Claude token but only a read-only GitHub token. The jobs that hold `AGENT_PAT` never run code from the repository. Code that Claude wrote could otherwise change the environment of a later step in the same job and read the token there.

| File | Role |
| --- | --- |
| `.github/workflows/claude-implement.yml` | Claude implements an issue labeled `implement-ready`; a second job opens the pull request |
| `.github/workflows/review-detect.yml` | Notices a Codex review with inline findings and saves pointers to it |
| `.github/workflows/claude-fix.yml` | Checks the review, counts the round, has Claude fix the findings, pushes the fix and asks Codex to review again |
| `.github/workflows/queue.yml` | Starts the next ready issue when nothing else is in progress and CI on main passed; pauses after each phase |
| `.github/workflows/merge.yml` | Merges Claude's pull requests that Codex and every check passed, unless a label or a dependency change holds them |
| `.github/workflows/retry-review.yml` | Asks Codex to review again when it stopped at its usage limit, with a growing wait |
| `.github/workflows/ci.yml` | Runs ruff and pytest |
| `.github/scripts/agentloop.py` | The steps of the loop: detect, plan-fix, finish, publish-pr, push-fix, queue, merge and retry-review |
| `tests/test_agentloop.py` | Tests the loop's decisions against a fake `gh`: findings or none, round counting, findings and reviews past the first page of 100, a moved head, forged pointers, which pull requests are skipped, and the protected paths. Also the queue: its order, dependencies, skipped labels, unreadable "Depends on" lines, an open `claude/` pull request, issues past the first page, waiting for CI on main, a failed CI on main reported once, the pause after a phase, a pause that fails closed (`manual` on the next phase, one comment, a failed run), and which token each call uses |
| `tests/test_agentloop_publish.py` | Runs `finish`, `publish-pr` and `push-fix` in temporary git repositories, with a bare repository standing in for GitHub: the patch round trip, dropped leftover files and how they are listed, refused protected paths (edit, add, delete, rename), an existing branch, and a moved head or branch before a push |
| `tests/test_agentloop_merge.py` | Tests the merge decisions against a fake `gh`: Codex's clean comment on the head commit only, and only from Codex; inline findings; every check finished and passed, with re-runs; `needs-human` and `hold` on the pull request or its issue; drafts, forks and other pull requests left alone; a dependency change handed to the owner; a refused merge |
| `tests/test_agentloop_retry.py` | Tests the retry after Codex's usage limit against a fake `gh`: the wait and its doubling, a request already made, a limit message from anyone but Codex or on an older commit, a pass or a review on the head, failing checks, held pull requests, and giving up with `needs-human` once |
| `tests/test_agentloop_limit.py` | Tests a failed Claude run: the usage limit found in the run log only from its error path, the reset time, other failures left to `needs-human`, a missing log; the report on the issue or pull request, with no label change at the limit; and the report jobs' checkout, permissions and env-only note |
| `tests/conftest.py` | The fake `gh` (pages of 100 items) and fake `uv` the tests above use |
| `.github/ISSUE_TEMPLATE/task.md` | The Task issue template |
| `AGENTS.md` | Commands, rules for Claude, and the review guidelines for Codex |
| `CLAUDE.md` | Pointers for Claude, and the owner's working rules for local Claude Code sessions |

## One-time setup

Do these once, in this order. The automation needs two secrets and nothing else, `CLAUDE_CODE_OAUTH_TOKEN` and `AGENT_PAT`, and both go in the `agents` environment. It also reads three repository variables, `AUTO_FIX`, `AUTO_QUEUE` and `AUTO_MERGE`, which are not secrets.

1. **Connect Codex to GitHub.** In Codex on chatgpt.com, connect your GitHub account and give Codex access to this repository. Then turn on code review for the repository in the Codex settings. Codex reviews when someone comments "@codex review" on a pull request. On this repository, reviews have worked without a Codex environment.
2. **Create the environment.** Create the GitHub environment `agents` (Settings, Environments). Set its deployment branches to selected branches, with main as the only one.
3. **Create the Claude token.** On your own computer, with Claude Code installed and signed in to your Claude subscription, run `claude setup-token`. Store exactly that token as the environment secret: `gh secret set CLAUDE_CODE_OAUTH_TOKEN --env agents`. Paste it without spaces or line breaks.
4. **Create AGENT_PAT.** In your GitHub settings, create a fine-grained personal access token for this repository only, with read and write access to Contents, Issues, Pull requests and Variables, and nothing else. Store it with `gh secret set AGENT_PAT --env agents`. An existing token can be edited to add Variables. It pushes Claude's branches, opens the pull requests, adds and removes `implement-ready`, posts the "@codex review" comments, merges the pull requests that passed, and sets `AUTO_QUEUE` to `false` when a phase is complete.
5. **Remove repository-level copies.** `gh secret list` must not show either secret. Delete any copy with `gh secret delete <name>`.
6. **Check the labels.** The labels `implement-ready`, `needs-human`, `manual` and `hold` must exist. Create the last two with `gh label create manual --description "Never start this issue automatically"` and `gh label create hold --description "Never merge this pull request, or this issue's pull request, automatically"`.
7. **Protect main.** Add a branch rule for main that requires the CI check `test` to pass before a merge.
8. **Check the Codex bot.** A Codex review starts `claude-fix.yml`, and the Claude action refuses runs started by a bot unless the bot is listed in `allowed_bots`. The fix job lists `chatgpt-codex-connector[bot]`, the account Codex uses on GitHub.
9. **Set the fix switch.** Create the repository variable with `gh variable set AUTO_FIX --body true`. Set it to `false` to stop Claude from fixing reviews on its own.
10. **Keep the default token read-only.** In Settings, Actions, General, under Workflow permissions, choose read-only access and turn off "Allow GitHub Actions to create and approve pull requests". The loop needs neither: each job asks for the permissions it needs, and `AGENT_PAT` opens the pull requests.
11. **Delete merged branches.** In Settings, General, under Pull Requests, turn on "Automatically delete head branches", or run `gh api --method PATCH repos/<owner>/<repo> -F delete_branch_on_merge=true`. GitHub then deletes each `claude/` branch when its pull request is merged.
12. **Set the queue switch.** Create the repository variable with `gh variable set AUTO_QUEUE --body true`. Set it to `false` to start every issue by hand instead. The queue sets it to `false` itself at the end of each phase.
13. **Set the merge switch.** Create the repository variable with `gh variable set AUTO_MERGE --body true`. Set it to `false` to merge every pull request by hand instead.

## Day-to-day use

- An issue must be final before the issues it depends on are closed: the queue starts it at the next merge after that. Keep its "Depends on" line to issue numbers, or "None".
- Add `manual` to an issue that must never start by itself, for example one that has to change `.github/`, which the workflow refuses anyway.
- To start an issue by hand, add `implement-ready` yourself. A label that is already on an issue starts nothing; take it off and put it back on.
- To pause the queue, run `gh variable set AUTO_QUEUE --body false`. To resume, set it back to `true` and run `gh workflow run queue.yml`; changing the variable does not start a run by itself.
- At the end of each phase the queue pauses itself and comments on the phase's last pull request. Review the phase, then run `gh variable set AUTO_QUEUE --body true` and `gh workflow run queue.yml`.
- If the pause failed, the comment says why and lists the issues of the next phase that the queue marked `manual`. Give `AGENT_PAT` "Variables: Read and write" and run `gh workflow run queue.yml`, so the queue pauses as usual. After your review, remove `manual` from exactly the issues the comment lists, and from no other issue, then run `gh variable set AUTO_QUEUE --body true` and `gh workflow run queue.yml`.
- If CI fails on main, the queue comments on the last merged pull request and starts nothing. Fix main; when CI on main passes, the queue goes on by itself.
- Read Codex's review next to the code of any pull request you merge by hand. Codex flags only serious problems (P0 and P1) on GitHub.
- To merge a pull request yourself, add `hold` to it, or to its issue before the issue starts. To let the workflow merge it after all, remove `hold` and run `gh workflow run merge.yml`; removing a label starts nothing by itself.
- To pause merging, run `gh variable set AUTO_MERGE --body false`. To resume, set it back to `true` and run `gh workflow run merge.yml`.
- To stop or start the automatic fixes, run `gh variable set AUTO_FIX --body false` (or `true`). The switch is read when a review arrives.
- A pull request labeled `needs-human` is yours, because the fix loop stopped or it changes the dependencies: fix it and merge it by hand, or close it and start the issue again.
- If a pull request lists "Dropped files", check that none of them belonged to the change. A file Claude forgot to commit is not in the pull request.
- To redo an issue, close its pull request, delete its `claude/` branch, and remove `needs-human` from the issue if it has it. Then add `implement-ready`, or let the queue start it at the next merge. The publish job refuses to reuse a branch that exists.
- A pull request you close without merging leaves its issue open, so the queue starts that issue again at the next merge. Add `manual` or close the issue if you do not want that.
- Claude runs count against the Claude subscription, reviews against the ChatGPT plan, and every job uses GitHub Actions minutes.

## What cleans up after itself

- **Labels.** The publish job removes `implement-ready` when it opens the pull request. If a run fails or changes nothing, the report job removes it, adds `needs-human` and comments on the issue. Nothing new starts until CI passes on main after the next merge, an issue is closed, or `gh workflow run queue.yml` runs. `needs-human` stays until you remove it.
- **Issues and branches.** Merging a pull request closes its issue ("Closes #n") and deletes its `claude/` branch (setup step 11).
- **Runner files.** Every job runs on a fresh GitHub runner, which is thrown away with the checkout, the task files and Claude's working files when the job ends.
- **Artifacts and logs.** The patch and review-pointer artifacts expire after 7 days. Run logs follow the repository's retention setting, 90 days by default.

Two things stay until you remove them: the `claude/` branch of a pull request you close without merging, and the `needs-human` and `hold` labels.
