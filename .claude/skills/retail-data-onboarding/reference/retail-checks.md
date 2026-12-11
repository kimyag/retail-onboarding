# Retail checks guide

Which check to run in which situation, the default thresholds and what a finding usually means. Run the checks on the raw tables, in this order. Each check returns the count, up to 20 sample rows and its SQL: keep them as evidence. Thresholds are inputs, so tune them to the client and say so in the report.

## Order

| # | Check | Run it when | Default | A finding usually means |
| --- | --- | --- | --- | --- |
| 1 | `list_tables`, `profile_table`, `date_coverage` | Always, on every file, including files no table uses | none | Nulls, a column with mixed types or date formats, a date range shorter than the others, a code that stops or starts. |
| 2 | `check_duplicates` | On the sales table, with the key date, store, item | key columns | The same key twice: a day loaded twice. Fix with `drop_duplicates` when the rows are identical, else ask the client. |
| 3 | `check_join_coverage` | Sales to the item file and to the store file | key columns | Keys with no record in the parent file. Cleaning cannot fix it: apply_plan adds the key with `is_added` true, and the client must send the records. |
| 4 | `find_negative_sales` | On the quantity column | none | Returns. Fix with `split_returns`. A share above 5% needs a client question about the meaning. |
| 5 | `check_units` | On the quantity column, with the item column | none | Fractional quantities: items sold by weight (`sales_unit` kg). Information, not an error. |
| 6 | `find_spikes` | On the quantity column, grouped by store and item | factor 10 | A value far above the item's median: often a x100 or x1000 entry error for one store and day. Check that all of a day's rows are scaled before `scale_value` (factor 0.01); otherwise flag it and ask. |
| 7 | `find_store_gaps` | On the sales table, by date and store | min gap 7 days | A store with no sales for a long run. A closure the calendar explains is normal; otherwise flag it and ask the client (closed, or data lost?). Do not fill it. |
| 8 | `find_stockout_candidates` | On the sales table | min zero days 7, min daily sales 1.0 | An item that usually sells but has a long zero run: a likely stockout. Flag with `set_flag` stockout_suspect. Never change the numbers. |
| 9 | Checks of files no table uses | Every such file | none | Run `profile_table` and `date_coverage` on its date and key columns, and `run_sql` for formats (for example `date NOT LIKE '____-__-__'`). A format that changes partway is a finding: cleaning cannot fix it, so flag it and ask. |

Order matters: duplicates first, so later counts are not inflated; returns before spikes, so negatives do not hide a spike; gaps before stockouts, so a gap is not read as a stockout.

## Judging

- `high`: changes the forecast or breaks a key: duplicates, quantity errors, missing item or store records, a store code that changes.
- `medium`: gaps and stockout suspects.
- `low`: information such as weight items and holidays.
- A store code that stops and a new one that starts on the next day usually means a recode. Recode only when the client confirmed it; else ask.
- Fixable by a rule with a plan fix type: `drop_duplicates`, `recode_key`, `split_returns`, `set_flag`, `fill_missing_days`, `fix_date_format`, `scale_value`, `drop_rows`. Everything else is `flagged` or a `client question`.
- Thresholds that find nothing on a clean dataset are a good sign; a check that finds thousands of rows means the threshold or the mapping is wrong, so look before you report it.

## findings.json examples

One entry of each kind. The values are made up, and the shape is the one to follow.

```json
[
  {
    "id": "FND-1", "check": "check_duplicates", "file": "sales.csv",
    "rows": 120, "severity": "high", "action": "fixed", "fix_id": "dedupe-store-7",
    "store": "7", "item": null, "date_from": "2020-03-04", "date_to": "2020-03-04",
    "evidence": {
      "count": 120,
      "sample_rows": [{"date": "2020-03-04", "store": "7", "item": "1001", "repeat_count": 2}],
      "sql": "SELECT date, store, item, count(*) AS repeat_count FROM sales GROUP BY ALL HAVING count(*) > 1"
    }
  },
  {
    "id": "FND-2", "check": "check_join_coverage", "file": "items.csv",
    "rows": 340, "severity": "high", "action": "client question",
    "store": null, "item": ["1001", "1002", "1003"], "date_from": null, "date_to": null,
    "evidence": {
      "count": 3,
      "sample_rows": [{"missing_key": "1001", "child_rows": 120}],
      "sql": "SELECT item AS missing_key, count(*) AS child_rows FROM sales WHERE item NOT IN (SELECT item FROM items) GROUP BY missing_key"
    }
  },
  {
    "id": "FND-3", "check": "run_sql", "file": "transactions.csv",
    "filter": "date LIKE '__/__/____'", "severity": "medium", "action": "flagged",
    "store": "12", "item": null, "date_from": "2020-06-01", "date_to": "2020-09-30",
    "evidence": {
      "count": 122,
      "sample_rows": [{"date": "01/06/2020", "store": "12", "transactions": 540}],
      "sql": "SELECT * FROM transactions WHERE date LIKE '__/__/____'"
    }
  },
  {
    "id": "FND-4", "check": "find_store_gaps", "file": "sales.csv",
    "rows": 14, "severity": "medium", "action": "client question",
    "store": "44", "item": null, "date_from": "2020-07-27", "date_to": "2020-08-09",
    "evidence": {
      "count": 1,
      "sample_rows": [{"store": "44", "gap_start": "2020-07-27", "gap_end": "2020-08-09", "gap_days": 14}],
      "sql": "the SQL that find_store_gaps returned"
    }
  }
]
```

The four entries are: a fix (FND-1), an added item (FND-2), a problem in a file no table uses (FND-3) and a store gap (FND-4). An added store is the same as FND-2, with `store` set and `item` null.
