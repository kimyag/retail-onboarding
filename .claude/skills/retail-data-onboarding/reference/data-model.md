# Standard data model

Every client's data is converted into four tables. This guide holds for any dataset. The mapping step picks, for each standard column, the client column that holds the same meaning. Unmapped standard columns are empty (null), except the flag columns, which are false.

## sales_daily

Key: `date`, `store_id`, `sku_id`. One row is the sales of one item in one store on one day.

| Column | Type | Meaning |
| --- | --- | --- |
| date | date | The day of the sales. Give `format` when the source is not ISO text. |
| store_id | string | The store's code. Keep it as text, so `01` stays `01`. |
| sku_id | string | The item's code. |
| units_sold | double | Units sold, zero or more after `split_returns`. A fractional value means sale by weight. |
| units_returned | double | Units returned. Returns are never deleted. |
| on_promo | boolean | The item was on promotion. Empty when the client does not say. |
| is_filled_zero | boolean | Derived: the row was added for a missing day. Never map it. |
| stockout_suspect | boolean | A likely stockout. A flag only, the numbers do not change. |

## product

Key: `sku_id`.

| Column | Type | Meaning |
| --- | --- | --- |
| sku_id | string | The item's code, the same as in sales_daily. |
| category | string | The top group of the item (family, department). |
| subcategory | string | The lower group (class, subclass). |
| sales_unit | string | `each` or `kg`. Derived from fractional quantities unless mapped. |
| perishable | boolean | The item spoils. |
| is_added | boolean | Derived: true when apply_plan added the item because sales_daily has it and the product file lacks it. Never map it. |

## store

Key: `store_id`.

| Column | Type | Meaning |
| --- | --- | --- |
| store_id | string | The store's code, the same as in sales_daily. |
| city, region | string | Where the store is. Region is the state or province. |
| store_type, cluster | string | The client's own store type and store group. |
| first_sale_date, last_sale_date | date | Derived: the first and last day with sales. They show when a store opened or closed. |
| is_added | boolean | Derived: true when apply_plan added the store because sales_daily has it and the store file lacks it. Never map it. |

## calendar

Key: `date`. One row per date from the first to the last date in sales_daily.

| Column | Type | Meaning |
| --- | --- | --- |
| date | date | The day. |
| day_of_week | integer | 1 (Monday) to 7 (Sunday), derived. |
| is_holiday | boolean | A holiday. Mapped, or true when the day has a holiday name. |
| holiday_name, event_name | string | Names from the client's holiday or event file. Empty without one. |
| all_stores_closed | boolean | Derived: no store sold anything that day, for example 25 December. |

## Keys and joins

- `sales_daily.sku_id` must exist in `product.sku_id`, `sales_daily.store_id` in `store.store_id` and `sales_daily.date` in `calendar.date`. `validate_clean` checks all three.
- A key missing from its parent file is added with empty values and `is_added` true. That is a finding for the client, never a fix.
- Files that fit no table (for example an oil price or a transactions file) are copied unchanged to `extras/`. They are still inventoried and checked.
- Different clients name things differently (`store_nbr`, `Store`, `shop_id`). Map by meaning and by sample values, not by name alone.
