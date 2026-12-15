# Gap report: <dataset>

Run: <time of run>. Raw data: <RAW_DATA_DIR>. Plan: cleaning_plan.yaml. Validation: <passed or failed, after n rounds>.

## Summary

<3 to 6 lines: what the data is, how many findings there are by action (fixed, flagged, client question), the most serious problems and whether the clean tables are fit for forecasting.>

## Findings

Every finding of findings.json, most serious first. Rows is the count of rows affected.

| Id | Severity | Check | File | Rows | Action |
| --- | --- | --- | --- | --- | --- |
| FND-1 | medium | find_negative_sales | sales.csv | 85 | fixed (fix split-returns) |
| FND-2 | high | check_join_coverage | stores.csv | 260 | client question (store 17 added, is_added) |
| FND-3 | medium | run_sql | prices.csv | 38 | flagged (file copied to extras/) |
| FND-4 | medium | find_store_gaps | sales.csv | 9 | client question |

Below the table, for each finding: the store, the items and the dates it covers, the count, a few sample rows and the SQL that found it, as in findings.json.

## Not fixed

What cleaning could not fix: added stores and items, problems in files no table uses, and store gaps. Each has its store, dates and evidence.

## Client questions

The same questions as client_questions.md, numbered. Each names the finding it comes from.

1. FND-4: Store 8 has no sales from 2019-12-10 to 2019-12-18. Was it closed, or is data missing?
