"""Build the derived columns and the tables a plan does not map.

See docs/cleaning-plan.md, "Derived columns". It runs after the mapping and the
fixes, on the Parquet files apply_plan wrote, and rewrites the product, store
and calendar files. Each step returns a cleaning log entry. A day "has sales"
when some row of it has units_sold above 0.
"""

from pathlib import Path

import duckdb

from server.db import literal, read_call
from server.plan import STANDARD_TABLES

_SALES = "derive_sales"
_JOIN_COVERAGE = "check_join_coverage"


def _write(connection, table: str, path: Path) -> None:
    columns = ", ".join(STANDARD_TABLES[table])
    connection.execute(
        f"COPY (SELECT {columns} FROM derive_{table}) TO {literal(str(path))} "
        "(FORMAT parquet)"
    )


def _entry(fix_id: str, kind: str, rows: int, reason: str, check: str) -> dict:
    return {
        "fix_id": fix_id,
        "table": fix_id.split("-")[1],
        "type": kind,
        "rows_affected": rows,
        "units_removed": 0.0,
        "units_changed": 0.0,
        "reason": reason,
        "source_check": check,
    }


def _load(connection, table: str, path: Path) -> None:
    connection.execute(
        f"CREATE OR REPLACE TABLE derive_{table} AS SELECT * FROM {read_call(path)}"
    )


def _add_missing(connection, plan: dict, table: str, key: str) -> dict:
    """Add the keys of sales_daily that the table lacks, with empty values and
    is_added true. An unmapped table is built from the keys of sales_daily, so
    every row of it is added.
    """
    mapped = table in plan["tables"]
    before = connection.execute(f"SELECT count(*) FROM derive_{table}").fetchone()[0]
    connection.execute(
        f"INSERT INTO derive_{table} ({key}, is_added) "
        f"SELECT DISTINCT {key}, true FROM {_SALES} "
        f"WHERE {key} IS NOT NULL AND {key} NOT IN "
        f"(SELECT {key} FROM derive_{table} WHERE {key} IS NOT NULL) ORDER BY {key}"
    )
    added = (
        connection.execute(f"SELECT count(*) FROM derive_{table}").fetchone()[0]
        - before
    )
    if mapped:
        return _entry(
            f"derive-{table}-missing-keys",
            "add_missing_keys",
            added,
            f"{key} values in sales_daily that the {table} table lacks, "
            "added with empty values.",
            _JOIN_COVERAGE,
        )
    return _entry(
        f"derive-{table}-build",
        "build_table",
        added,
        f"The plan does not map {table}: built from the {key} values in sales_daily.",
        _JOIN_COVERAGE,
    )


def _product(connection, plan: dict, path: Path) -> list[dict]:
    _load(connection, "product", path)
    log = [_add_missing(connection, plan, "product", "sku_id")]
    mapped = plan["tables"].get("product", {}).get("columns", {})
    if "sales_unit" not in mapped:
        connection.execute(
            "UPDATE derive_product SET sales_unit = CASE WHEN sku_id IN ("
            f"SELECT sku_id FROM {_SALES} WHERE units_sold <> floor(units_sold) "
            "OR units_returned <> floor(units_returned)) THEN 'kg' ELSE 'each' END"
        )
        rows = connection.execute("SELECT count(*) FROM derive_product").fetchone()[0]
        log.append(
            _entry(
                "derive-product-sales_unit",
                "derive_column",
                rows,
                "sales_unit is kg for an item with fractional quantities, "
                "each otherwise.",
                "check_units",
            )
        )
    _write(connection, "product", path)
    return log


def _store(connection, plan: dict, path: Path) -> list[dict]:
    _load(connection, "store", path)
    log = [_add_missing(connection, plan, "store", "store_id")]
    connection.execute(
        "UPDATE derive_store SET first_sale_date = NULL, last_sale_date = NULL"
    )
    connection.execute(
        "UPDATE derive_store SET first_sale_date = s.first, last_sale_date = s.last "
        f"FROM (SELECT store_id, min(date) AS first, max(date) AS last "
        f"FROM {_SALES} WHERE units_sold > 0 GROUP BY store_id) s "
        "WHERE derive_store.store_id = s.store_id"
    )
    rows = connection.execute(
        "SELECT count(*) FROM derive_store WHERE first_sale_date IS NOT NULL"
    ).fetchone()[0]
    log.append(
        _entry(
            "derive-store-sale_dates",
            "derive_column",
            rows,
            "first_sale_date and last_sale_date are the first and last date "
            "with sales in sales_daily.",
            "find_store_gaps",
        )
    )
    _write(connection, "store", path)
    return log


def _calendar(connection, plan: dict, path: Path) -> list[dict]:
    spec = plan["tables"].get("calendar")
    columns = spec["columns"] if spec else {}
    _load(connection, "calendar", path)
    first, last = connection.execute(
        f"SELECT min(date), max(date) FROM {_SALES}"
    ).fetchone()
    if spec is None:
        holiday = "NULL::BOOLEAN"
        names = "NULL::VARCHAR AS holiday_name, NULL::VARCHAR AS event_name"
    else:
        if "is_holiday" in columns:
            holiday = "coalesce(h.is_holiday, false)"
        else:
            holiday = "(h.holiday_name IS NOT NULL)"
        names = "h.holiday_name, h.event_name"
    days = (
        f"SELECT CAST(d AS DATE) AS date FROM generate_series("
        f"CAST('{first}' AS DATE), CAST('{last}' AS DATE), INTERVAL 1 DAY) AS t(d)"
        if first is not None
        else "SELECT NULL::DATE AS date WHERE false"
    )
    # Several source rows of one day become one row.
    joined = (
        "SELECT date, bool_or(is_holiday) AS is_holiday, "
        "string_agg(DISTINCT holiday_name, '; ' ORDER BY holiday_name) "
        "AS holiday_name, "
        "string_agg(DISTINCT event_name, '; ' ORDER BY event_name) AS event_name "
        "FROM derive_calendar WHERE date IS NOT NULL GROUP BY date"
    )
    connection.execute(
        f"CREATE OR REPLACE TABLE derive_calendar_out AS "
        f"WITH days AS ({days}), h AS ({joined}) "
        f"SELECT days.date AS date, "
        f"CAST(isodow(days.date) AS BIGINT) AS day_of_week, "
        f"{holiday} AS is_holiday, {names}, "
        f"NOT EXISTS (SELECT 1 FROM {_SALES} s "
        f"WHERE s.date = days.date AND s.units_sold > 0) AS all_stores_closed "
        f"FROM days LEFT JOIN h ON h.date = days.date ORDER BY days.date"
    )
    connection.execute("DROP TABLE derive_calendar")
    connection.execute("ALTER TABLE derive_calendar_out RENAME TO derive_calendar")
    count = lambda where: connection.execute(  # noqa: E731
        f"SELECT count(*) FROM derive_calendar WHERE {where}"
    ).fetchone()[0]
    log = [
        _entry(
            "derive-calendar-build",
            "build_table",
            count("true"),
            "One row for each date from the first to the last date in "
            "sales_daily, with day_of_week (1 Monday to 7 Sunday).",
            "date_coverage",
        ),
        _entry(
            "derive-calendar-holidays",
            "derive_column",
            count("is_holiday OR holiday_name IS NOT NULL OR event_name IS NOT NULL"),
            "is_holiday, holiday_name and event_name come from the holiday "
            "source, with several events on one day joined."
            if spec
            else "The plan has no holiday source: they are empty.",
            "date_coverage",
        ),
        _entry(
            "derive-calendar-all_stores_closed",
            "derive_column",
            count("all_stores_closed"),
            "all_stores_closed is true on a date when no store has sales.",
            "find_store_gaps",
        ),
    ]
    _write(connection, "calendar", path)
    return log


def derive_tables(
    connection: duckdb.DuckDBPyConnection, plan: dict, targets: dict[str, Path]
) -> list[dict]:
    """Rewrite the product, store and calendar files and return the log entries.

    targets maps each standard table to its Parquet file; sales_daily is final.
    """
    connection.execute(
        f"CREATE OR REPLACE TABLE {_SALES} AS "
        f"SELECT * FROM {read_call(targets['sales_daily'])}"
    )
    log = _product(connection, plan, targets["product"])
    log += _store(connection, plan, targets["store"])
    log += _calendar(connection, plan, targets["calendar"])
    return log
