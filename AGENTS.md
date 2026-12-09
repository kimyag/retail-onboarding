# AGENTS.md

Rules and commands for coding agents in this repository. Codex reads this file for every issue and every review fix.

The project is an MCP server and a Claude skill that turn a retailer's raw sales data into a clean dataset in a standard format. The source of truth is docs/retail-data-onboarding.md, with docs/data-model.md and docs/tools.md for the table and tool contracts. Each GitHub issue says which section it implements.

## Commands

These work once pyproject.toml exists (issue "Repository skeleton").

- Install: `uv sync`
- Lint: `uv run ruff check .`
- Test: `uv run pytest`
- Run the MCP server: `uv run python -m server.main`

Code style is whatever ruff accepts with the settings in pyproject.toml. Run ruff and pytest before you finish.

## Codex rules

- Do only the issue.
- Add tests.
- When you change dependencies, run uv lock and commit uv.lock.
- Never edit .github/ or docs/retail-data-onboarding.md unless the issue says so.
- When asked to fix a review, fix every item under Blocking in the latest review and change nothing else.
- Never mention any employer, company or job application anywhere.

## Project rules

From docs/retail-data-onboarding.md:

- The MCP server holds the tools and knows nothing about the process. The skill holds the process and does no data work itself.
- The agent never edits data rows. It writes a cleaning plan, and server code applies and checks that plan.
- Server tools decide nothing. They return facts and rule results, with evidence.
- Every check returns the number of findings, up to 20 sample rows, and the SQL it ran.
- Retail checks take their thresholds as inputs, so they can be tuned per client.
- The raw data is opened read-only. Only the action tools write files.
- Flag, don't erase.
- Never guess on unclear data. Add a client question instead.
- Every fix names the check that found the problem.
- Unit tests use small hand-made tables. Commit no data files and no secrets.

## Notebooks

Notebooks live in notebooks/ as Jupytext percent-format .py files. Edit the .py file, never the .ipynb. Notebooks only call project code; no logic lives in them. Outputs show at most 10 raw data rows.
