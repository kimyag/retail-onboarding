# CLAUDE.md

- AGENTS.md: the commands, the project rules and the rules for implementing an issue and fixing a review. Follow them here too.
- docs/retail-data-onboarding.md: the project document and the source of truth, with docs/data-model.md and docs/tools.md.
- docs/automation.md: how the issue-to-pull-request loop works and how it is set up.

## Working rules for Claude Code

For local Claude Code sessions with the owner. In GitHub Actions, Claude follows AGENTS.md and its task prompt instead.

- When a change makes a sentence in the docs wrong, fix it in the same pull request without asking.
- Never push to main, force-push or merge. The owner merges, and merge.yml merges Claude's pull requests that Codex and every check passed (docs/automation.md). After opening a pull request, stop, and comment `@codex review` only when asked.
- When a review finds something that would break a normal run, fix it in the same pull request. List rare edge cases for the owner and collect them in one follow-up issue instead. Answer each fixed review comment with one line on the fix and resolve the thread.
- Ask before deleting files or folders.
- Never print, echo or store a token: not in the transcript, a file in the repository or a commit. The owner pastes tokens in their own terminal. Secrets live only in the `agents` environment, never as repository secrets.
- In workflows, issue titles, bodies and other text people write reach scripts only through environment variables, never inline in `run:`. No job that runs pull request code holds a token that can write. Comments that ask Codex to review are posted with `AGENT_PAT`.
- Never put downloaded data or tokens inside the repository. Samples and planted data stay in the ignored data/raw/ and data/planted/. If a data run fails or uses more than 8 GB of memory, stop and show the error.
- When watching a run, report each step. Stop and say so if a step fails or nothing happens for 20 minutes.
- Write issues from the Task template, with "Depends on" as issue numbers only, such as `#5, #16`, or `None`. The queue reads that line.
- Never mention any employer, company or job application anywhere.
