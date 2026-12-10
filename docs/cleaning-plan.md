# Cleaning plan

The cleaning plan is a YAML file. The agent writes it and server code applies it (`apply_plan`). It has four parts: the source files, the column mapping into the standard tables, a list of fixes and options. The code is in `server/plan.py` (loading and validation), `server/fixes.py` (the fixes), `server/derive.py` (the derived columns) and `server/tools/actions.py` (`apply_plan`).

## Format

| Key | Meaning |
| --- | --- |
| version | Always `1`. |
| dataset | A name for the client's dataset. Free text. |
| raw_dir | The raw data folder. A relative path starts at the repository root. |
| sources | A name for each source file used by a table, with its file name in raw_dir (.csv or .parquet). |
| tables | For each standard table to fill (`sales_daily` is required): its `source`, and `columns`, the standard column names, each with the mapping below. Key columns are required. |
| fixes | A list of fixes, applied in order to `sales_daily` after the mapping. See "Fixes". |
| options | `fill_missing_days_with_zero`: true or false, default false. When true and the plan has no `fill_missing_days` fix, one is added for all rows, logged as `option-fill_missing_days_with_zero`. |

A column mapping has these keys:

- `from`: the column name in the source file (required: this is the rename).
- `type`: `string`, `integer`, `double`, `boolean` or `date`. The default is the type in docs/data-model.md: ids are `string`, quantities `double`, flags `boolean`, `day_of_week` `integer`, dates `date`.
- `format`: for a date, the strptime format of the source text, such as `%d/%m/%Y`. Without it, ISO dates are read.
- `multiply`: the unit conversion, a number the value is multiplied by, such as `0.001` for grams to kilograms.

Standard columns that are not mapped are null, except `is_filled_zero` and `stockout_suspect`, which are false. A table that is not in the plan is built from `sales_daily` (see "Derived columns"). A value that does not convert stops the run with an error: nothing is guessed.

## Fixes

Every fix has these keys: `id` (unique), `type`, `where`, `reason` and `check` (the check that found the problem). `where` is a SQL condition on the `sales_daily` columns that picks the rows the fix targets. It is optional, except for `drop_rows`. A condition with a subquery is refused. The type list is fixed:

| Type | Extra keys | Effect |
| --- | --- | --- |
| drop_duplicates | `keys` (default date, store_id, sku_id) | Keeps the first row of each key among the targeted rows, in the order of the file, and removes the others. |
| recode_key | `column` (store_id or sku_id), `mapping` (old: new) | Replaces keys. |
| split_returns | none | Targeted rows with a negative `units_sold` get `units_returned` increased by the amount and `units_sold` set to 0. No row is removed. |
| set_flag | `flag` (on_promo or stockout_suspect), `value` (default true) | Sets a flag. |
| fill_missing_days | none | For each store and SKU with a targeted row, adds a row for each missing date between its first and last date, with zero sales and `is_filled_zero` true. |
| fix_date_format | none | Swaps day and month of the targeted dates, for a d/m date read as m/d. Stops the run if a targeted day is above 12. |
| scale_value | `column` (units_sold or units_returned), `factor` | Multiplies the value. |
| drop_rows | `where` (required) | Removes the targeted rows. |

Flag, don't erase: only `drop_duplicates` and `drop_rows` remove rows. Their removals are in the log with the count and the units removed.

## Derived columns

After the fixes, `apply_plan` fills the columns that no plan maps, from the final `sales_daily`. A date "has sales" when some row of it has `units_sold` above 0. Each step has a line in the cleaning log (`type` `add_missing_keys`, `build_table` or `derive_column`, `fix_id` starting with `derive-`).

- product: `sales_unit` is `kg` for an item with fractional `units_sold` or `units_returned`, and `each` otherwise. A `sales_unit` that the plan maps is kept.
- product and store: `is_added` is true for a row that `apply_plan` adds (see below) and false for every row from the client's file. It is always derived: a plan that maps it is refused. In a table the plan does not map, every row is added, so every row is true.
- store: `first_sale_date` and `last_sale_date` are the first and last date with sales for the store. They are always derived, and empty for a store with no sales.
- calendar: one row for each date from the first to the last date in `sales_daily`. `day_of_week` is 1 (Monday) to 7 (Sunday). `all_stores_closed` is true when no store has sales that day. From the mapped holiday source, `holiday_name` and `event_name` hold the distinct values of the day joined with `; `, so a date has one row. `is_holiday` is the mapped value (true if any row is true), or when it is not mapped, true when the day has a `holiday_name`. Source dates outside the range are dropped. Without a holiday source, these three are empty, not false.

Stores and items in `sales_daily` that are missing from a mapped store or product table are added with empty values and logged (`derive-store-missing-keys`, `derive-product-missing-keys`). A table the plan does not map is built the same way, from the keys in `sales_daily` (`derive-<table>-build`), so no table is written empty. `validate_clean` reports how many stores and items were added (`is_added` true), with up to 20 sample keys and the SQL that counts them. It is information and never fails the run.

## Output

`apply_plan(plan_path, output_dir)` writes into `output_dir`, which must be under `runs/` (a relative path starts at the repository root), and never writes into the raw folder. It builds the files in a temporary folder and moves them in when the run succeeds, so a failed run leaves no partial output, and a rerun replaces the old files and clears `extras/`:

- `sales_daily.parquet`, `product.parquet`, `store.parquet`, `calendar.parquet`, with the columns of docs/data-model.md.
- `cleaning_plan.yaml`, a copy of the plan.
- `cleaning_log.csv`: one line for each fix, in order, then one for each derived step, with `fix_id`, `type`, `rows_affected`, `units_removed`, `units_changed`, `reason`, `source_check` and `table`. Units are `units_sold` minus `units_returned`. `units_removed` is the units of the rows a removing fix (`drop_duplicates`, `drop_rows`) took out, and `units_changed` the change in units that `scale_value` made to the rows it targets, as stored, so an integer column's rounding counts. Both are 0 for the fixes that cannot change units (`recode_key`, `split_returns`, `set_flag`, `fill_missing_days`, `fix_date_format`) and for the derived steps. The units come from the targeted rows, summed exactly, so the same plan logs the same values on every run. `log_matches_plan` checks the ordered fix ids, types and tables and the expected derived steps; it does not replay the plan or compare row or unit values. `row_counts` compares row totals exactly and `unit_totals` compares unit totals within a small tolerance.
- `extras/`: every raw file that no table uses, such as an oil price file, copied unchanged.

A bad plan, or a file that cannot be read or written, gives `{"error": message}` that names the key to change. So does a removing fix or `scale_value` whose targeted rows hold NaN or infinite units, since that change cannot be logged.

## Example

```yaml
version: 1
dataset: favorita
raw_dir: data/raw/favorita
sources:
  sales: train.csv
  items: items.csv
  stores: stores.csv
  holidays: holidays_events.csv
tables:
  sales_daily:
    source: sales
    columns:
      date: {from: date, type: date, format: "%Y-%m-%d"}
      store_id: {from: store_nbr}
      sku_id: {from: item_nbr}
      units_sold: {from: unit_sales, type: double}
      on_promo: {from: onpromotion, type: boolean}
  product:
    source: items
    columns:
      sku_id: {from: item_nbr}
      category: {from: family}
      subcategory: {from: class}
      perishable: {from: perishable, type: boolean}
  store:
    source: stores
    columns:
      store_id: {from: store_nbr}
      city: {from: city}
      region: {from: state}
      store_type: {from: type}
      cluster: {from: cluster}
  calendar:
    source: holidays
    columns:
      date: {from: date, type: date}
      holiday_name: {from: description}
      event_name: {from: type}
fixes:
  - id: negatives-as-returns
    type: split_returns
    check: find_negative_sales
    reason: Negative unit_sales are returns.
options:
  fill_missing_days_with_zero: false
```

The oil price file (oil.csv) is in raw_dir but in no table, so it is copied to `extras/`.
