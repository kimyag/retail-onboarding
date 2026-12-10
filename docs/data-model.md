## Standard data model

Every client's data is converted into four tables. The model stays small on purpose: it holds what a forecast needs and nothing more. Client files that do not fit, such as Favorita's oil price, are copied unchanged to an extras folder.

| Table | Key | Columns | Notes |
| --- | --- | --- | --- |
| sales_daily | date, store_id, sku_id | units_sold, units_returned, on_promo, is_filled_zero, stockout_suspect | Returns get their own column and are not deleted. is_filled_zero marks rows added for missing days. stockout_suspect marks likely stockouts but does not change the numbers. |
| product | sku_id | category, subcategory, sales_unit (each or kg), perishable, is_added | sales_unit explains fractional quantities. is_added is true for an item that apply_plan added because sales_daily has it and the product table lacks it. |
| store | store_id | city, region, store_type, cluster, first_sale_date, last_sale_date, is_added | The sale dates show when a store opened or closed. is_added is true for a store that apply_plan added because sales_daily has it and the store table lacks it. |
| calendar | date | day_of_week, is_holiday, holiday_name, event_name, all_stores_closed | One row per date in the data range. |

Two rules apply to every table. First, flag, don't erase: a suspect value gets a flag, and only clear errors are removed. Second, every fix appears in the cleaning log with its reason, the number of rows it affected and the units it removed or changed.
