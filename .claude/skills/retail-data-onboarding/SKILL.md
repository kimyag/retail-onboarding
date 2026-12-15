---
name: retail-data-onboarding
description: Use when a retailer's raw sales data (a folder of CSV or Parquet files) must be onboarded into the standard dataset for forecasting. Runs the whole job with the retail-onboarding MCP server's tools - inventory, mapping, checks, cleaning plan, apply, validate, gap report and client questions.
---

# Retail data onboarding

You run one onboarding job from start to end. The server's tools do all the data work. You decide what to run, judge the results and write the cleaning plan and the reports. You never touch data rows yourself.

## What you may read

Read only these:

- the raw data folder, `RAW_DATA_DIR`, and only through the server's tools;
- your own files under `.claude/skills/retail-data-onboarding/`;
- the run folder you create for this job.

Never open another run folder, `eval/` (the scoring keys and `eval.json`) or an answer key, and never search the repository or the folders around `RAW_DATA_DIR` for one. Only the scoring step reads a key.

## Rules

1. Never edit data rows. Change data only through the cleaning plan, which `apply_plan` applies.
2. Flag, don't erase. A suspect value gets a flag. Only a clear error is removed, and the removal is logged.
3. Never guess on unclear data. Add a client question instead.
4. Every fix names the check that found the problem (the `check` key of the fix, and the `check` of its finding).

## The run folder

The dataset name is the name of the `RAW_DATA_DIR` folder. Create `runs/<dataset>/<time of run>/` once, with the time as `YYYYMMDDTHHMMSS` (UTC), and write every output there:

- the four standard tables, `sales_daily.parquet`, `product.parquet`, `store.parquet` and `calendar.parquet`, with `extras/` (the raw files no table uses, copied unchanged): written by `apply_plan`;
- `cleaning_plan.yaml`, `cleaning_log.csv`: written by `apply_plan`;
- `gap_report.md`, `client_questions.md`: you write them (step 8);
- `findings.json`: you write it (see "findings.json");
- `eval.json` is written by the scoring step, never by you.

Write your plan as `plan.yaml` in the run folder (`apply_plan` copies it to `cleaning_plan.yaml`), then call `apply_plan(plan_path, output_dir)` with `output_dir` set to the run folder. `apply_plan` writes the tables straight into `output_dir`; never write or move a table by hand.

## Steps

Keep a list of findings as you go (see "findings.json"). Each check result gives its count, up to 20 sample rows and its SQL: keep all three.

1. **Inventory.** Call `list_tables`, then `profile_table` for every table. Every raw file is in the list, including files no standard table uses (a price file, a traffic file). Note each file and what it holds. Profile every file, not only the sales file: for each column its type, nulls, distinct count and range; for each date column its formats (one format in all rows?), `date_coverage` and any gap; for each key column whether the codes are consistent across files.
2. **Map.** Search past mappings when `search_mappings` is available (it may not be yet). Then propose a mapping from the client's columns to the standard model in `reference/data-model.md`. Give every mapped column its type, a date its `format`, and a unit conversion its `multiply`. Where a column is unclear, add a client question, don't guess.
3. **Check.** Run the fact and retail checks in the order and with the thresholds of `reference/retail-checks.md`. Run them on the raw tables, before the fixes, and also on the files no table uses. Record a finding for every check with a count above 0, and also for every problem you see in the profiles.
4. **Judge.** Rank the findings by their effect on forecasting. Split them into "fix by rule" (a clear rule fixes it and a plan fix type exists) and "needs a client answer" (flag it, add a client question). Set each finding's severity: `high`, `medium` or `low`.
5. **Plan.** Write the cleaning plan from `templates/cleaning-plan.yaml`: the mapping, then each fix with its `id`, `where`, `reason` and `check`. Use only the fix types in the template.
6. **Apply.** Call `apply_plan`.
7. **Validate.** Call `validate_clean` on the same folder. If a check fails, correct the plan and apply again, up to three times in all. If it still fails, stop, say which checks fail, and report that in the gap report. Read the information it gives on added stores and items: each is a finding (see step 8).
8. **Report.** Write `gap_report.md` from `templates/gap-report.md`, `client_questions.md` and `findings.json`.

## What cleaning cannot fix

Put each of these in the gap report and in `findings.json` with the action `flagged` or `client question`, with the store, the dates and the evidence:

- every store and item `apply_plan` added because its table lacked it (`is_added` true in `store.parquet` and `product.parquet`, and the counts in `validate_clean`). The client must send the missing records;
- every problem in a file no table uses, such as nulls in a key column or mixed formats. Such a file is copied to `extras/` unchanged, so only the report can show the problem;
- every gap in a store's dates that `find_store_gaps` shows and no rule explains;
- any other finding with no plan fix type.

## findings.json

One JSON list, one entry per finding, no finding left out. Fields:

| Field | Meaning |
| --- | --- |
| id | `FND-1`, `FND-2`, and so on |
| check | The tool or query that found it, such as `find_store_gaps` |
| file | The raw file (or standard table) it is in |
| rows | The count of affected rows, or `filter`: a SQL condition that picks them |
| severity | `high`, `medium` or `low` |
| action | `fixed`, `flagged` or `client question` |
| fix_id | For `fixed`: the id of the fix in the cleaning plan. Leave it out otherwise |
| store | Where it applies: the store the finding covers, or null |
| item | Where it applies: the list of items it covers, or null |
| date_from, date_to | Where it applies: the first and last date it covers (`YYYY-MM-DD`), or null |
| evidence | `count`, `sample_rows` (a few rows) and `sql` (the SQL of the check) |

Use the store, items and dates as the data shows them, in the same form as the data (store id as text). The examples in `templates/gap-report.md` and `reference/retail-checks.md` show one entry of each kind.

## Finish

Say what you wrote and where, how many findings there are by action, whether `validate_clean` passed and after how many rounds, and the list of client questions.
