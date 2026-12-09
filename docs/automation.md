# Automation

This repository builds its code with two AI agents and one person. Codex, OpenAI's coding agent, writes the code for each GitHub issue. It runs through its GitHub integration on the owner's ChatGPT plan, so no OpenAI API key is involved. Claude reviews each pull request through the Claude Code GitHub Action, on the owner's Claude subscription. The owner, the person who runs the repository, starts each issue and makes every merge.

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
- **Status**: `codex-ready` starts Codex on the issue. `needs-human` means the review loop stopped and a person decides what happens next.

Only `codex-ready` starts the automation. Milestones and the other labels are for planning and filtering and never trigger a run. Add `codex-ready` to one issue at a time, after the previous pull request is merged.

## How the loop works

1. **Start.** The owner adds the label `codex-ready` to an issue. The workflow `codex-start.yml` comments on the issue: "@codex implement this issue. Follow AGENTS.md. Open a pull request that closes #n."
2. **Implement.** Codex reads the comment, works in its own cloud environment, and opens a pull request.
3. **Review.** On every new commit of a pull request that is not a draft, two workflows run, one after the other:
   - `review-prepare.yml` runs on the pull request's own code. It has a read-only token, no secrets and no environment. It runs uv sync, ruff and pytest, records their results without failing, and uploads the review input as an artifact: the PR number, the head SHA, the full diff against the base, the full text of every changed file, and the check results.
   - `claude-review.yml` starts when that run completes. It runs from main and checks out main only, never pull request code. It treats the artifact as untrusted data: the PR number must be numeric, and the SHA must be a 40-character hex string that matches the run GitHub reports. If the pull request's head is no longer that SHA, it stops, because a newer run is coming. Otherwise it fetches the linked issue (from "Closes #n"), the earlier reviews and the round number from the GitHub API.
   - Claude follows `.github/prompts/claude-review.md` with the tools Read, Glob, Grep and Write only. It cannot run commands. It reads the check results from the artifact, checks the change against the issue and the docs, and writes `_review/review.md` and `_review/verdict.txt`. The job that runs Claude has read-only GitHub permissions.
   - A separate post job submits the review as github-actions[bot], approve or request changes, with `commit_id` set to the reviewed SHA. The review stays attached to the commit Claude actually read.
4. **Fix.** If Claude requests changes in round 1 or 2, what happens next depends on the repository variable `CODEX_AUTOFIX`:
   - When it is `true`, the workflow comments on the pull request: "@codex fix every item under Blocking in the latest review. Follow AGENTS.md." Codex pushes a fix, and step 3 runs again.
   - Otherwise (`false`, or not set), it posts the review as usual plus the comment "Automatic Codex fix is off. Fix by hand or with Codex desktop." The owner pushes the fix, and step 3 runs again. Rounds count the same way either way.
5. **Stop or merge.** If round 3 still requests changes, the pull request gets the label `needs-human` and the loop stops. When Claude approves and CI passes, the owner reads the pull request and the review, then merges. Nothing merges on its own.

The round is the number of earlier change requests by github-actions[bot] on the pull request, plus one.

Other rules of the loop:

- `ci.yml` runs ruff and pytest on every pull request and on every push to main. Until pyproject.toml exists it skips ruff and runs only `tests/test_post_review.py`, with pytest from uvx.
- A newer push cancels the older `review-prepare.yml` run. Only one `claude-review.yml` run per pull request goes at a time, and a running review is never cancelled.
- Before it asks Codex to fix, posts the "automatic Codex fix is off" comment or adds `needs-human`, the post job checks again that the pull request's head has not moved. If it has, it posts nothing more, because a newer review is coming.
- Reviews skip draft pull requests, pull requests from forks, closed pull requests, and pull requests labeled `needs-human`.
- Every comment that mentions @codex is posted with the secret `AGENT_PAT`, so it comes from the owner's account. Codex may ignore mentions from bots.
- Reviews are posted with the workflow's own `GITHUB_TOKEN`, so the reviewer is github-actions[bot], not the owner and not Codex.
- Any change under `.github/` that the issue did not ask for is blocking in the review, so the agents cannot change their own rules.
- Issue and pull request titles and bodies reach the scripts only through the GitHub API or environment variables, never written into a workflow command.
- The check results in the review input come from the pull request's own code, so they can only be as honest as that code. The `test` check from `ci.yml` is the one that guards merges into main.

## Why the secrets live in an environment

Repository secrets are handed to every workflow run, including runs for pull request branches. A pull request can change a workflow file, and for a branch in this repository that changed workflow runs with the repository's secrets. So any branch that Codex pushes could, in principle, read `CLAUDE_CODE_OAUTH_TOKEN` and `AGENT_PAT`.

That is why both secrets live only in the GitHub environment `agents`. Its deployment branch policy allows only main. A job gets the secrets only if it declares `environment: agents` and runs on main. Jobs that start from `workflow_run` (the Claude review) or from issue events (`codex-start.yml`) run on main, so they get them. A job for a pull request runs on the pull request's merge ref, so GitHub refuses it the environment, even if the pull request edits a workflow to ask for it. For the same reason, the repository must keep no repository-level copies of these secrets.

The work is split the same way. `review-prepare.yml` runs pull request code, with no secrets and a read-only token. `claude-review.yml` holds the secrets and never runs pull request code. The job that runs Claude can read GitHub but not write to it. Only the post job can write, and it runs only the post script from main.

| File | Role |
| --- | --- |
| `.github/workflows/codex-start.yml` | Asks Codex to implement an issue labeled `codex-ready` |
| `.github/workflows/review-prepare.yml` | Runs the checks on the pull request's code and uploads the review input |
| `.github/workflows/claude-review.yml` | Runs Claude on the review input from main, posts the review, and asks Codex for fixes |
| `.github/workflows/ci.yml` | Runs ruff and pytest |
| `.github/scripts/prepare-review-input.sh` | Writes the review input (diff, changed files and check results) to the runner's temp folder, outside the checkout, so pytest and ruff never see the copies |
| `.github/scripts/gather-review-context.sh` | Checks the review input and writes the review context to `_review/` |
| `.github/scripts/post-review.sh` | Submits the review on the reviewed commit, then asks Codex to fix (only when `CODEX_AUTOFIX` is `true`) or adds `needs-human` |
| `tests/test_post_review.py` | Runs `post-review.sh` against a fake `gh`: the `CODEX_AUTOFIX` switch, approvals, round 3, a moved head, and which token each follow-up uses |
| `.github/prompts/claude-review.md` | The review procedure Claude follows |
| `.github/ISSUE_TEMPLATE/task.md` | The Task issue template |
| `AGENTS.md` | Commands and rules for Codex |
| `CLAUDE.md` | Pointers for Claude |

## One-time setup

Do these once, in this order. The automation needs two secrets and nothing else, `CLAUDE_CODE_OAUTH_TOKEN` and `AGENT_PAT`, and both go in the `agents` environment. It also reads one repository variable, `CODEX_AUTOFIX`, which is not a secret.

1. **Connect Codex to GitHub.** In Codex on chatgpt.com, connect your GitHub account and give Codex access to this repository. Create a Codex environment for the repository, so that @codex comments on its issues and pull requests reach Codex. If the environment has a setup script, let it install uv and run `uv sync`.
2. **Create the environment.** Create the GitHub environment `agents` (Settings, Environments). Set its deployment branches to selected branches, with main as the only one.
3. **Create the Claude token.** On your own computer, with Claude Code installed and signed in to your Claude subscription, run `claude setup-token`. Store the token as the environment secret: `gh secret set CLAUDE_CODE_OAUTH_TOKEN --env agents`.
4. **Create AGENT_PAT.** In your GitHub settings, create a fine-grained personal access token for this repository only, with read and write access to Issues and Pull requests and nothing else. Store it with `gh secret set AGENT_PAT --env agents`. It is only used to post the @codex comments.
5. **Remove repository-level copies.** `gh secret list` must not show either secret. Delete any copy with `gh secret delete <name>`.
6. **Let Actions approve.** In Settings, Actions, General, under Workflow permissions, turn on "Allow GitHub Actions to create and approve pull requests". Without it, approving reviews fail.
7. **Check the labels.** The labels `codex-ready` and `needs-human` must exist.
8. **Protect main.** Add a branch rule for main that requires the CI check `test` to pass before a merge. The check can be picked once `ci.yml` has run once.
9. **Check the Codex bot.** The Claude action refuses runs started by a bot unless the bot is listed in `allowed_bots` in `.github/workflows/claude-review.yml`. It lists `chatgpt-codex-connector[bot]`, the account Codex uses on GitHub: it reacts to `@codex` comments and posts Codex's reviews. If Codex's first pull request shows a different bot as its author, add that login there too.
10. **Set the automatic fix switch.** Create the repository variable with `gh variable set CODEX_AUTOFIX --body false`. Leave it `false` until `@codex` comments start Codex tasks on this repository; see Day-to-day use to turn it on.

## Day-to-day use

- Add `codex-ready` only when the issue is final: Codex starts as soon as the label appears.
- Treat Claude's verdict as advice. Check the code next to the review before you merge.
- To let Codex fix change requests on its own, run `gh variable set CODEX_AUTOFIX --body true`. To stop it, set it back to `false`. The switch is read when the post job runs, so it applies from the next review on.
- A pull request labeled `needs-human` is yours: fix it and merge it by hand, or close it and start the issue again.
- To redo an issue, close its pull request and delete the branch, then take `codex-ready` off the issue and put it back on.
- Codex runs count against the ChatGPT plan, reviews against the Claude subscription, and every job uses GitHub Actions minutes.
