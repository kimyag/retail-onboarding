# Cleaning plan

The cleaning plan is a YAML file. The agent writes it and server code applies it (`apply_plan`). It has four parts: the source files, the column mapping into the standard tables, a list of fixes and options. The code is in `server/plan.py` (loading and validation) and `server/tools/actions.py` (`apply_plan`).

## Format

| Key | Meaning |
| --- | --- |
| version | Always `1`. |
| dataset | A name for the client's dataset. Free text. |
| raw_dir | The raw data folder. A relative path starts at the repository root. |
| sources | A name for each source file used by a table, with its file name in raw_dir (.csv or .parquet). |
| tables | For each standard table to fill (`sales_daily` is required): its `source`, and `columns`, the standard column names, each with the mapping below. Key columns are required. |
| fixes | A list of fixes, each with its check and reason. Read and checked as a list, but not applied yet (issue #17). |
| options | `fill_missing_days_with_zero`: true or false, default false. Not applied yet (issue #17). |

A column mapping has these keys:

- `from`: the column name in the source file (required: this is the rename).
- `type`: `string`, `integer`, `double`, `boolean` or `date`. The default is the type in docs/data-model.md: ids are `string`, quantities `double`, flags `boolean`, `day_of_week` `integer`, dates `date`.
- `format`: for a date, the strptime format of the source text, such as `%d/%m/%Y`. Without it, ISO dates are read.
- `multiply`: the unit conversion, a number the value is multiplied by, such as `0.001` for grams to kilograms.

Standard columns that are not mapped are null, except `is_filled_zero` and `stockout_suspect`, which are false. A table that is not in the plan is written empty. A value that does not convert stops the run with an error: nothing is guessed.

## Output

`apply_plan(plan_path, output_dir)` writes into `output_dir`, which must be under `runs/`, and never writes into the raw folder:

- `sales_daily.parquet`, `product.parquet`, `store.parquet`, `calendar.parquet`, with the columns of docs/data-model.md.
- `cleaning_plan.yaml`, a copy of the plan.
- `extras/`: every raw file that no table uses, such as an oil price file, copied unchanged.

A bad plan gives `{"error": message}` that names the key to change. The cleaning log comes with the fixes (issue #17).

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
  - check: find_negative_sales
    action: keep_as_returns
    reason: Negative unit_sales are returns.
options:
  fill_missing_days_with_zero: false
```

The oil price file (oil.csv) is in raw_dir but in no table, so it is copied to `extras/`.
