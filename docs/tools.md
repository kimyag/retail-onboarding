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
