# Retail Data Onboarding

Dec 8, 2026 · @kimya

## Goal

The project turns a retailer's raw sales data into a clean dataset in a standard format, ready for forecasting. It finds the data's quality problems, fixes what clear rules can fix, flags what it cannot, and writes a gap report and a list of questions for the client.

In retail planning work, the first step with every new client is onboarding their raw data, so this is a real and repeated task.

The project shows three things:

- Retail data judgment: the tool knows what a stockout, a return or a store gap looks like in sales data.
- Reusable AI tooling: the same server and skill work on a new dataset with no code changes.
- Checked output: every fix is logged with a reason, and the results are scored against a known answer key.

## Key terms

This document uses these terms in the meanings below.

| Term | Meaning |
| --- | --- |
| Agent | An AI model that works in steps. It reads a result, picks the next tool, and stops when the goal is met. |
| Cleaning plan | A YAML file that lists the column mapping and every fix, each with its reason. The agent writes it. Server code applies it. |
| Client questions | Problems the data alone cannot settle, written as questions for the client. |
| Codex | OpenAI's coding agent. In this project it reviews each pull request. |
| DuckDB | A database that runs inside the Python process and reads CSV and Parquet files directly. It needs no database server. |
| Gap report | A document that lists every data problem found, how serious it is, and what was done about it. |
| GitHub Actions | GitHub's automation service. It runs a job when an event happens, such as a new label on an issue. |
| MCP (Model Context Protocol) | An open standard that lets an AI application call outside tools in a fixed way. |
| MCP server | A program that offers tools over MCP. Here it is a Python program that runs data checks with DuckDB. |
| Onboarding | The first step with a new client: receive their raw data, find its problems, and convert it to the company's own format. |
| Parquet | A column-based file format for tables. pandas, Spark and Databricks read it directly. |
| Planted faults | Errors added on purpose to a copy of the data, at known places. They form the answer key for testing. |
| Pull request (PR) | A proposed code change on GitHub. It is reviewed before it joins the main branch. |
| RAG (retrieval-augmented generation) | The model first looks up stored material, then answers with it. |
| Skill | A folder of instructions (a SKILL.md file plus reference files) that an agent such as Claude Code loads when a task matches. It holds the method, not the code. |
| SKU | Stock keeping unit: one sellable product, such as one size of one drink. Retail data is usually counted per SKU, per store, per day. |
| Standard data model | The fixed set of tables and columns that every client's data is converted into. |
| Stockout | A period when a product is out of stock in a store. Sales show zero, but demand was not zero. |

## Data

The main dataset is Favorita, a grocery chain in Ecuador, published on Kaggle for a 2017 sales forecasting competition. It plays the "new client." It is counted per SKU, per store, per day, like most retail planning data, and it arrives as several files, like a real client delivery.

**Files:** sales (date, store, item, unit sales, promo flag), items, stores, transactions, oil price, and holidays and events. It covers 54 stores, about 4,000 items and January 2013 to August 2017, with about 125 million sales rows. The project uses a sample: five stores from January 2014 to June 2016. This window covers the real problems listed below.

**Real problems already in the data:**

- Rows with zero sales are left out. A missing row could mean zero sales or lost data, and the data does not show whether the item was in stock.
- Negative unit sales are returns.
- Some items sell by weight, so unit sales can be fractions (kilograms).
- The promo flag is empty for the early dates.
- Some dates are missing for every store, such as 25 December, when stores close.
- Some stores open partway through the period.
- An earthquake on 16 April 2016 changed demand for several weeks.

**Planted faults:** copy the sample and add 6 to 8 faults at known places. Examples: one store's day repeated twice, a store code that changes partway, one day's quantities multiplied by 100, a block of item codes missing from the items table, a date column in a different format, and a two-week gap for one store. An answer key file records each fault: its type, table and rows.

**Reuse test:** run the same server and skill, with no changes, on a sample of M5, with two stores from different states. M5 is Walmart data from another Kaggle competition: 3,049 products, 10 stores and 1,941 days. It has a different shape, with one column per day and separate calendar and price files. If the run works on both datasets, the skill is reusable.

## Standard data model

Every client's data is converted into four tables. The model stays small on purpose: it holds what a forecast needs and nothing more. Client files that do not fit, such as Favorita's oil price, are copied unchanged to an extras folder.

| Table | Key | Columns | Notes |
| --- | --- | --- | --- |
| sales_daily | date, store_id, sku_id | units_sold, units_returned, on_promo, is_filled_zero, stockout_suspect | Returns get their own column and are not deleted. is_filled_zero marks rows added for missing days. stockout_suspect marks likely stockouts but does not change the numbers. |
| product | sku_id | category, subcategory, sales_unit (each or kg), perishable, is_added | sales_unit explains fractional quantities. is_added is true for an item that apply_plan added because sales_daily has it and the product table lacks it. |
| store | store_id | city, region, store_type, cluster, first_sale_date, last_sale_date, is_added | The sale dates show when a store opened or closed. is_added is true for a store that apply_plan added because sales_daily has it and the store table lacks it. |
| calendar | date | day_of_week, is_holiday, holiday_name, event_name, all_stores_closed | One row per date in the data range. |

Two rules apply to every table. First, flag, don't erase: a suspect value gets a flag, and only clear errors are removed. Second, every fix appears in the cleaning log with its reason, the number of rows it affected and the units it removed or changed.

## Outputs

Each run writes its results to `runs/<dataset>/<time of run>/`:

- clean/: the four standard tables as Parquet files.
- cleaning_plan.yaml: the mapping and fixes. When the client sends next month's data, the same plan runs again.
- cleaning_log.csv: every change, the rows it touched, and the reason.
- gap_report.md: every problem found, how serious it is, and what was done.
- client_questions.md: what the data cannot settle.
- findings.json: every finding in machine-readable form (id, check, file, rows or filter, severity, action). The evaluation reads this file.
- eval.json: scores against the answer key, when one exists.

## Evaluation

The project is scored against three keys: the planted faults in the Favorita copy, the real problems already in the data (eval/keys/favorita_real.yaml), and a hand-made mapping key for Favorita and M5 (eval/keys/favorita.yaml and m5.yaml). Each check tool also has unit tests on small hand-made tables.

`eval/run_eval.py --run <run folder>` scores a run and writes eval.json into it. A planted fault counts as found when an entry in findings.json points at the same file and overlaps its rows (store, item, date range). Each fault is `fixed` (a matching finding whose action is `fixed`, with its fix in cleaning_log.csv), `flagged` (a match that the cleaning does not fix, such as an added item, a problem in a file no table uses or a store's gap) or `missed`; fault recall counts fixed and flagged. The report lists planted faults found and missed, real problems found and missed (entries marked `context_only` are listed but never count as missed), and the findings that match neither, which a person reviews.

The planted answer key is in `../retail-onboarding-keys/answer_key.json`, a folder next to the repository, so no folder the skill reads holds it. `scripts/plant_faults.py` writes it, `eval/run_eval.py` is the only code that reads it, and both refuse a key path inside the repository. A second, held-out set is planted with `plant_faults.py --config`: other stores and dates, a x1000 quantity spike and fault types the skill never mentions (a store copied from another store, a future-dated row). Its config and key are in the same outside folder. `run_eval.py --heldout-run` scores a run on both sets and shows them side by side; a large drop on the held-out set means the skill learned the current set.

| Metric | How it is measured |
| --- | --- |
| Fault recall | Planted faults found, divided by planted faults |
| False flags | Findings outside the answer key that a manual review rejects |
| Mapping accuracy | Correct column mappings, divided by all mappings, on each dataset |
| Validation passes | Whether validate_clean passes on the first try, or after how many critic rounds |
| Memory effect | Mapping accuracy on M5 with the mapping memory, compared with no memory |

The README shows these results in one table, plus a short "what I checked by hand" section: a manual review of a sample of findings and fixes.

## Architecture

The project is built as an MCP server and a Claude skill, used by AI agents. These are the design that reaches the goal above, not the goal itself.

### How the work is split

The MCP server holds the tools and knows nothing about the process. The skill holds the process and does no data work itself. One rule joins them: the agent never edits data rows. It writes a cleaning plan, and server code applies and checks that plan.

| | MCP server | Skill |
| --- | --- | --- |
| Role | The hands: runs code on the data | The playbook: tells the agent what to do and in what order |
| Contains | Python tools over DuckDB | SKILL.md, the data model reference, the check guide, templates |
| Decides | Nothing. It returns facts and rule results, with evidence | Which checks to run, what matters for this client, when to ask the client |
| Changes when | A new kind of check is needed | The onboarding method improves |
| Tested by | Unit tests on small hand-made tables | Full runs scored against the answer key |
| Reused by | Any MCP client: Claude Code, Claude Desktop, Cursor | Any agent run on a new client dataset |

### Overview

The architecture has three agents and four tool groups. The profiler runs the inventory and the checks, the mapper writes the mapping and the cleaning plan, and the critic tests the plan. All three follow the skill and call the MCP server, whose tools fall into four groups: fact, retail check, action and memory.

The critic sends a failed plan back to the mapper, up to three times. Only the action tools write files, and the raw data stays read-only.

## MCP server tools

The server is written in Python with the official MCP SDK and DuckDB. It has four tool groups. Fact tools describe the data with no opinion. Retail check tools apply retail rules, with thresholds as inputs, so the agent can tune them per client. Action tools are the only tools that write files. Memory tools store and search past mapping decisions.

| Tool | Group | Inputs | Returns |
| --- | --- | --- | --- |
| list_tables | Fact | none | Each table with its row count, columns and types |
| profile_table | Fact | table | For each column: type, nulls, distinct values, min and max, top values, sample rows |
| date_coverage | Fact | table, date column, optional group column | First and last date, and the missing dates for each group |
| run_sql | Fact | SQL query | Query result, read-only, with a row limit |
| check_duplicates | Retail check | table, key columns | Repeated keys and how often each repeats |
| find_negative_sales | Retail check | table, quantity column | Negative rows, their share, and a count per store |
| find_store_gaps | Retail check | table, minimum gap in days | Stores with gaps longer than the minimum |
| find_stockout_candidates | Retail check | table, minimum zero days, minimum normal daily sales | SKU and store pairs with long zero or missing runs where the item usually sells |
| find_spikes | Retail check | table, quantity column, factor | Values far above the item's normal level, such as a ×100 error |
| check_join_coverage | Retail check | child table, parent table, key | Keys in one table that are missing from the other, such as sold items with no product record |
| check_units | Retail check | table, quantity column | Items with fractional quantities, which suggests sale by weight |
| apply_plan | Action | plan_path (the cleaning plan file), output_dir (a new folder under runs/) | The four standard tables as Parquet files (with the derived columns, and any table the plan does not map built from sales_daily), cleaning_plan.yaml, cleaning_log.csv and an extras/ folder for unused raw files. Returns the row counts, or {"error"} naming the key to change |
| validate_clean | Action | output_dir (the folder apply_plan wrote) | Pass or fail for each check: unique_keys, sku_in_product, store_in_store, date_in_calendar (every key present in its parent table), row_counts that reconcile, unit_totals equal to the raw total minus the logged removals plus the logged scale changes (row_counts and unit_totals report the expected and actual values), and log_matches_plan (one log line per plan fix in order, with the same fix id, type and table, followed by the expected derived steps; it does not compare row or unit values, which row_counts and unit_totals check against the data). It also reports, as information that never fails the run, how many stores and items apply_plan added (`is_added` true): the two counts, up to 20 sample keys and the SQL that counts them. A malformed cleaning_log.csv gives {"error"} |
| save_mapping | Memory | client column, sample values, target column, reason | Confirmation |
| search_mappings | Memory | client column, sample values | The closest past mappings, with their reasons |

Every check returns three things: the number of findings, up to 20 sample rows, and the SQL it ran. A person can run that SQL again to confirm the finding. The raw data is opened read-only, so no tool can change it.

## The skill

The skill is named retail-data-onboarding. It lives in the repository under .claude/skills/, so anyone who clones the repository and opens it in Claude Code gets the skill and the server together.

**Files in the skill:**

- SKILL.md: the steps of a run and the rules.
- reference/data-model.md: the four standard tables, what each column means, and the keys.
- reference/retail-checks.md: which check to run in which situation, default thresholds, and what each finding usually means.
- templates/cleaning-plan.yaml: the plan format.
- templates/gap-report.md: the report format.

**Steps of one onboarding run:**

1. Inventory: list the tables and profile each one.
2. Map: search past mappings, then propose a mapping from client columns to the standard model.
3. Check: run the fact and retail checks in the order the check guide gives.
4. Judge: rank the findings by their effect on forecasting. Split them into "fix by rule" and "needs a client answer."
5. Plan: write the cleaning plan, with the mapping, each fix and its reason.
6. Apply: call apply_plan.
7. Validate: call validate_clean. If a check fails, correct the plan and apply again, up to three times.
8. Report: write the gap report and the client questions.

**Rules the skill enforces:**

- Never edit data rows. Change data only through the cleaning plan.
- Flag, don't erase.
- Never guess on unclear data. Add a client question instead.
- Every fix names the check that found the problem.

## Agents and AI usage

The project uses AI at three levels, each built on the one before it. A basic version uses only the first level. The other two are added after it works.

| Level | In this project | What it shows |
| --- | --- | --- |
| Workflow | One command starts the run. Each step's output starts the next step, with no manual handoff. | An end-to-end automated sequence |
| Custom build with own data | A mapping memory: approved mappings (client column, sample values, target column, reason) stored with the data model notes and searched by similarity. The mapper searches it before it proposes a mapping. It grows with each client. | A RAG system on data no one else has |
| Multi-agent system | Three agents. The profiler runs the inventory and the checks. The mapper writes the mapping and the cleaning plan. The critic tests the plan with validate_clean and the check guide, and sends it back with reasons when it fails, up to three times. | AI that checks and corrects other AI |

The main Claude Code session runs the skill and acts as the orchestrator: it starts each agent and passes results between them. The three agents are defined as Claude Code subagents in .claude/agents/.

## Repository layout

```text
retail-onboarding/
  README.md
  AGENTS.md                  # rules for Claude, review guidelines for Codex
  CLAUDE.md                  # pointers for Claude, and working rules for local sessions
  .mcp.json                  # registers the MCP server for Claude Code
  pyproject.toml
  docs/
    retail-data-onboarding.md  # this document
    automation.md            # issue-to-PR automation and its setup
    data-model.md
    tools.md                 # input and output contract of each tool
  server/
    main.py                  # MCP server and tool registration
    db.py                    # DuckDB connection, raw data read-only
    tools/
      facts.py  checks.py  actions.py  memory.py
  .claude/
    skills/retail-data-onboarding/
      SKILL.md  reference/  templates/
    agents/
      profiler.md  mapper.md  critic.md
  .github/
    ISSUE_TEMPLATE/task.md   # the Task issue template
    scripts/
      agentloop.py           # the loop's steps: detect, plan-fix, finish, publish-pr, push-fix, queue, merge
    workflows/
      claude-implement.yml   # implement-ready label: Claude implements, a second job opens the PR
      review-detect.yml      # each submitted review: notices Codex findings, no secrets
      claude-fix.yml         # from main: Claude fixes Codex's findings in rounds 1 and 2 if AUTO_FIX is "true"
      queue.yml              # after CI passes on main: implement-ready on the next ready issue if AUTO_QUEUE is "true"; pauses after each phase
      merge.yml              # merges Claude's PRs that Codex and every check passed, if AUTO_MERGE is "true"
      ci.yml                 # ruff and pytest
  data/
    raw/favorita_sample/  raw/m5_sample/
    planted/favorita_planted/  planted/favorita_heldout/
  ../retail-onboarding-keys/   # outside the repository: answer_key.json, heldout_key.json, heldout_config.yaml
  scripts/
    make_sample.py  plant_faults.py
  eval/
    run_eval.py  keys/       # keys/: favorita.yaml, m5.yaml (mapping), favorita_real.yaml
  tests/
    test_checks.py  test_actions.py  test_agentloop.py  test_agentloop_publish.py
  runs/
```

## Build order

Steps 1 to 6 give a complete project that can be shown on its own. Steps 7 and 8 add the advanced AI levels. Each step becomes one or more GitHub issues (see Build workflow).

1. Data: sample Favorita and M5, plant the faults, and write the answer key.
2. Server core: the DuckDB loader and the fact tools. Test them with Claude Code.
3. Retail checks, each with unit tests on small hand-made tables.
4. Standard data model, apply_plan and validate_clean.
5. Skill, first version: SKILL.md, the references and the templates. One full run on Favorita with a single agent.
6. Evaluation script: scores against the answer key and the mapping key.
7. Mapping memory: save_mapping, search_mappings, and the mapping step that uses them.
8. Three agents with the critic loop.
9. Reuse run on M5 with no code changes, and record the results.
10. README: the problem, a demo run, the results table, what was checked by hand, and how to run it.

Each step is tracked as GitHub issues, grouped by milestone.

## Build workflow

Claude writes the code, Codex reviews it, and a workflow merges what passed. The project owner writes the issues and reviews what the loop hands back. GitHub issues and pull requests connect the three. Tests and a written review checklist decide whether a change passes, not the agents' own opinion.

Claude runs through the Claude Code GitHub Action, on the owner's Claude subscription. Codex reviews through its GitHub integration, on the owner's ChatGPT plan. There is no OpenAI API key.

The build loop runs from issue to merge. The queue adds implement-ready to the next ready issue, Claude writes the change, the workflow opens a PR, CI runs the tests, and Codex reviews the PR. When Codex finds nothing and every check passes, merge.yml merges the PR, unless it needs a person's review.

When Codex reports findings, Claude fixes them if the repository variable AUTO_FIX is "true"; otherwise the owner fixes them. After two rounds of fixes, a third review with findings stops the loop and the owner steps in.

### Steps

1. Define the docs: docs/retail-data-onboarding.md, docs/data-model.md and docs/tools.md. They are the source of truth for every issue and review.
2. Open the issues: one issue per build step, from the Task issue template, with a "Depends on" line of issue numbers or "None". The owner reads each issue. After each merge, queue.yml adds the label implement-ready to the first open issue, opened by the owner or a collaborator, whose dependencies are all closed, in milestone order, when no other issue is in progress, CI on main passed, and the repository variable AUTO_QUEUE is "true". It skips issues labeled needs-human or manual. When the last open issue of a milestone closes, the queue sets AUTO_QUEUE to "false" and comments on that phase's last PR, so the owner reviews each phase before the next one starts. If it cannot set AUTO_QUEUE, it fails closed: it adds manual to the next phase's open issues, says why on that PR from github-actions[bot], listing the issues it marked, and fails the run. If CI fails on main, it starts nothing and comments on the last merged PR. The owner can also add the label by hand. The label starts the automation.
3. Claude implements: claude-implement.yml checks out main and runs the Claude Code GitHub Action (anthropics/claude-code-action). Claude reads the issue as data, follows AGENTS.md, writes the change and its tests, runs ruff and pytest, deletes its scratch files, and commits. It can only read, edit and delete files and run uv and a few git commands, and its job cannot push. The workflow then drops everything Claude did not commit and lists those files in the PR, runs uv lock, ruff and pytest itself, refuses any change under .github/ or to AGENTS.md and CLAUDE.md, and saves the commits as a patch.
4. The PR opens: a second job applies the patch, pushes the branch claude/issue-<n>-<short-title> and opens a PR that closes the issue, with the check results in its body. It comments "@codex review" and removes implement-ready. It does all of this with AGENT_PAT, from the owner's account, and never runs code from the repository.
5. CI runs: ci.yml runs ruff and pytest on every PR and on every push to main.
6. Codex reviews the PR against the "Review guidelines" in AGENTS.md. It flags only serious problems (P0 and P1), as inline findings in a review. If it finds nothing, it says so in a comment.
7. Fix, in two workflows:
   - review-detect.yml runs on every submitted review, with no secrets. When the reviewer is Codex and the review has inline findings, it saves the PR number, the review id and the reviewed commit.
   - claude-fix.yml then runs from main. It checks those pointers against the GitHub API, stops if the PR's head has moved, and counts the round: earlier Codex reviews with findings on this PR, plus one.
   - In rounds 1 and 2, if AUTO_FIX is "true", Claude fixes the findings with the same limits as in step 3. A separate job pushes the fix and comments "@codex review" with AGENT_PAT, and step 6 runs again. Otherwise the owner fixes them.
8. Stop or merge: if Codex still reports findings in round 3, the PR gets the label needs-human and a comment from github-actions[bot], so the owner is notified, and the loop stops. When Codex's clean comment names the PR's head commit and every check on it passed, merge.yml squash-merges the PR with AGENT_PAT, if the repository variable AUTO_MERGE is "true". It never merges a PR labeled needs-human or hold, or one whose issue is; a PR that changes pyproject.toml or uv.lock gets needs-human and a comment from github-actions[bot] instead, so the owner is notified, reviews it and merges it by hand. The merge closes the issue, and the queue starts the next one.

### Issue template

Each issue has six parts: the goal in one sentence, a link to the doc section it implements, acceptance criteria as a checklist, the tests that must exist and pass, what is out of scope, and the issues it depends on.

### Files that guide each agent

| File | Read by | Contains |
| --- | --- | --- |
| AGENTS.md | Claude, Codex | Commands, the project rules, the rules for implementing an issue and fixing a review, and the review guidelines Codex follows |
| CLAUDE.md | Claude | Pointers to AGENTS.md, the project document and docs/automation.md, and the owner's working rules for local Claude Code sessions |

### Setup rules

- Claude runs on the owner's Claude subscription, through CLAUDE_CODE_OAUTH_TOKEN. The jobs that run Claude have a read-only GitHub token and cannot push.
- Codex reviews through its GitHub integration, on the owner's ChatGPT plan. There is no OpenAI API key. Code review must be turned on for the repository in the Codex settings.
- AGENT_PAT is a fine-grained personal access token for this repository only, with read and write access to Contents, Issues, Pull requests and Variables. It pushes Claude's branches, opens the PRs, posts every "@codex review" comment, merges the PRs that passed and pauses the queue after each phase, so all of it comes from the owner's account and CI and the queue start on each push. No job that holds it runs code from the repository.
- The workflow refuses any change under .github/, to .claude/settings*.json, or to any AGENTS.md or CLAUDE.md, and Codex treats any unrequested change under .github/ as a P1, so the agents cannot change the workflows that run them or the rules they follow. The owner changes those files by hand.
- Secrets: CLAUDE_CODE_OAUTH_TOKEN and AGENT_PAT only. Both live in the GitHub environment agents, which releases them only to jobs running on main, so no PR branch can read them, even by editing a workflow. Runs use the Claude subscription, the ChatGPT plan and GitHub Actions minutes.
- Variables: AUTO_FIX, AUTO_QUEUE and AUTO_MERGE. When each is "true", Claude fixes Codex's findings on its own, the queue starts the next issue, and merge.yml merges the PRs that passed.
- Labels: implement-ready, needs-human, manual and hold.
- Protect the main branch: require CI to pass before a merge.
- docs/automation.md in the repository holds the full setup steps.

Sources: [Claude Code GitHub Actions](https://code.claude.com/docs/en/github-actions) · [anthropics/claude-code-action](https://github.com/anthropics/claude-code-action) · [Codex code review in GitHub](https://developers.openai.com/codex/integrations/github)

## Open decisions

Each open decision has a default, so work can start before it is settled.

| Decision | Options | Default |
| --- | --- | --- |
| Unclear fixes during a run | Stop and ask the user, or apply the safest choice and list it | Apply the safest choice, flag it, and add it to the client questions |
| Agent runtime | Claude Code subagents, or the Claude Agent SDK in Python | Claude Code subagents, so the skill, agents and server live in one repository |
| Which agent implements and which reviews | Codex implements and Claude reviews, or Claude implements and Codex reviews | Claude implements through the Claude Code GitHub Action, and Codex reviews when asked with "@codex review", on the ChatGPT plan, so no OpenAI API key is needed |
| Final merge | The owner merges, or the PR merges itself after approval | The PR merges itself when Codex passed its head commit and every check passed, unless it is labeled needs-human or hold or changes the dependencies |
