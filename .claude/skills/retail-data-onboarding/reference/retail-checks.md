# Retail checks guide

Which check to run in which situation, the default thresholds and what a finding usually means. Run the checks on the raw tables, in this order. Each check returns the count, up to 20 sample rows and its SQL: keep them as evidence. Thresholds are inputs, so tune them to the client and say so in the report.

## Order

| # | Check | Run it when | Default | A finding usually means |
| --- | --- | --- | --- | --- |
| 1 | `list_tables`, `profile_table`, `date_coverage` | Always, on every file, including files no table uses | none | Nulls, a column with mixed types or date formats, a date range shorter than the others, a code that stops or starts. Profile every file the same way (see step 1 of SKILL.md). |
| 2 | `check_duplicates` | On the sales table, with the key date, store, item | key columns | The same key twice. Fix with `drop_duplicates` when the rows are identical, else ask the client. |
| 3 | `check_join_coverage` | Sales to the item file and to the store file | key columns | Keys with no record in the parent file. Cleaning cannot fix it: apply_plan adds the key with `is_added` true, and the client must send the records. |
| 4 | `find_negative_sales` | On the quantity column | none | Returns. Fix with `split_returns`. A share above 5% needs a client question about the meaning. |
| 5 | `check_units` | On the quantity column, with the item column | none | Fractional quantities: items sold by weight (`sales_unit` kg). Information, not an error. |
| 6 | `find_spikes` | On the quantity column, grouped by store and item | factor 10 | A value far above the item's median: possibly an entry error with a multiplier (x10, x100, x1000). Establish the multiplier from the data first: check that all of a day's rows for the store are scaled by the same factor. Fix with `scale_value`, whose `factor` is 1 divided by the confirmed multiplier (0.01 for x100, 0.001 for x1000). If the data does not make the multiplier clear, flag it and ask the client. |
| 7 | `find_store_gaps` | On the sales table, by date and store | min gap 7 days | A store with no sales for a long run. A closure the calendar explains is normal; otherwise flag it and ask the client (closed, or data lost?). Do not fill it. |
| 8 | `find_stockout_candidates` | On the sales table | min zero days 7, min daily sales 1.0 | An item that usually sells but has a long zero run: a likely stockout. Flag with `set_flag` stockout_suspect. Never change the numbers. |
| 9 | Checks of files no table uses | Every such file | none | Profile it like any table: `profile_table` and `date_coverage` on its date and key columns, and `run_sql` for anything the profile shows. A problem here is a finding: cleaning cannot fix it, so flag it and ask. |

Order matters: duplicates first, so later counts are not inflated; returns before spikes, so negatives do not hide a spike; gaps before stockouts, so a gap is not read as a stockout.

## Judging

- `high`: changes the forecast or breaks a key: duplicates, quantity errors, missing item or store records, a store code that changes.
- `medium`: gaps and stockout suspects.
- `low`: information such as weight items and holidays.
- A store code that stops while a new one starts may be a recode. Recode only when the client confirmed it; else ask.
- Fixable by a rule with a plan fix type: `drop_duplicates`, `recode_key`, `split_returns`, `set_flag`, `fill_missing_days`, `fix_date_format`, `scale_value`, `drop_rows`. Everything else is `flagged` or a `client question`.
- Thresholds that find nothing on a clean dataset are a good sign; a check that finds thousands of rows means the threshold or the mapping is wrong, so look before you report it.

## findings.json examples

One entry of each kind. The values are made up, and the shape is the one to follow.

```json
[
  {
    "id": "FND-1", "check": "find_negative_sales", "file": "sales.csv",
    "rows": 85, "severity": "medium", "action": "fixed", "fix_id": "split-returns",
    "store": null, "item": null, "date_from": "2019-02-01", "date_to": "2019-02-28",
    "evidence": {
      "count": 85,
      "sample_rows": [{"date": "2019-02-03", "store": "5", "item": "2001", "quantity": -2}],
      "sql": "SELECT * FROM sales WHERE quantity < 0"
    }
  },
  {
    "id": "FND-2", "check": "check_join_coverage", "file": "stores.csv",
    "rows": 260, "severity": "high", "action": "client question",
    "store": "17", "item": null, "date_from": null, "date_to": null,
    "evidence": {
      "count": 1,
      "sample_rows": [{"missing_key": "17", "child_rows": 260}],
      "sql": "SELECT store AS missing_key, count(*) AS child_rows FROM sales WHERE store NOT IN (SELECT store FROM stores) GROUP BY missing_key"
    }
  },
  {
    "id": "FND-3", "check": "run_sql", "file": "prices.csv",
    "filter": "item IS NULL", "severity": "medium", "action": "flagged",
    "store": null, "item": null, "date_from": "2019-05-01", "date_to": "2019-05-31",
    "evidence": {
      "count": 38,
      "sample_rows": [{"date": "2019-05-06", "item": null, "price": 3.2}],
      "sql": "SELECT * FROM prices WHERE item IS NULL"
    }
  },
  {
    "id": "FND-4", "check": "find_store_gaps", "file": "sales.csv",
    "rows": 9, "severity": "medium", "action": "client question",
    "store": "8", "item": null, "date_from": "2019-12-10", "date_to": "2019-12-18",
    "evidence": {
      "count": 1,
      "sample_rows": [{"store": "8", "gap_start": "2019-12-10", "gap_end": "2019-12-18", "gap_days": 9}],
      "sql": "the SQL that find_store_gaps returned"
    }
  }
]
```

The four entries are: a fix (FND-1), an added store (FND-2), a problem in a file no table uses (FND-3) and a store gap (FND-4). An added item is the same as FND-2, with `item` set (a list) and `store` null.
