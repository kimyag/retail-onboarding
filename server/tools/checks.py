"""Retail check tools: clear retail rules that return their evidence.

Every check returns finding_count, sample_rows (at most SAMPLE_LIMIT) and sql, the
exact query that lists all the findings. Running that SQL again gives
finding_count rows. Column names and thresholds are inputs. Checks decide
nothing: they only report what the rule found. Errors come back as
{"error": message}, like the fact tools.
"""

from server.db import quote
from server.tools.facts import (
    require_column,
    table_columns,
    to_json,
    tool,
)

SAMPLE_LIMIT = 20
GROUP_LIMIT = 200


def _count(connection, sql: str) -> int:
    return connection.execute(f"SELECT count(*) FROM ({sql})").fetchone()[0]


def _result(connection, sql: str, **summary) -> dict:
    """The core fields of every check, then the check-specific summary fields."""
    cursor = connection.execute(sql)
    names = [column[0] for column in cursor.description]
    sample = [
        dict(zip(names, to_json(list(row)))) for row in cursor.fetchmany(SAMPLE_LIMIT)
    ]
    return {
        "finding_count": _count(connection, sql),
        "sample_rows": sample,
        "sql": sql,
        **summary,
    }


def _total(connection, table: str) -> int:
    return connection.execute(f"SELECT count(*) FROM {quote(table)}").fetchone()[0]


def _check_columns(connection, table: str, *names: str | None) -> dict[str, str]:
    columns = table_columns(connection, table)
    for name in names:
        if name is not None:
            require_column(columns, table, name)
    return columns


def _whole_days(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a whole number of days, 0 or more")
    return value


@tool
def check_duplicates(connection, table: str, key_columns: list[str]) -> dict:
    """Repeated keys and how often each repeats."""
    if not key_columns:
        return {"error": "key_columns must name at least one column"}
    _check_columns(connection, table, *key_columns)
    keys = ", ".join(quote(c) for c in key_columns)
    sql = (
        f"SELECT {keys}, count(*) AS repeat_count FROM {quote(table)} "
        f"GROUP BY {keys} HAVING count(*) > 1 ORDER BY repeat_count DESC, {keys}"
    )
    extra = connection.execute(
        f"SELECT coalesce(sum(repeat_count - 1), 0) FROM ({sql})"
    ).fetchone()[0]
    return _result(
        connection,
        sql,
        table=table,
        key_columns=key_columns,
        extra_rows=int(extra),
        total_rows=_total(connection, table),
    )


@tool
def find_negative_sales(
    connection, table: str, quantity_column: str, group_column: str | None = None
) -> dict:
    """Rows with a negative quantity, their share, and a count per group if given."""
    _check_columns(connection, table, quantity_column, group_column)
    source, quantity = quote(table), quote(quantity_column)
    sql = f"SELECT * FROM {source} WHERE {quantity} < 0 ORDER BY {quantity}"
    total = _total(connection, table)
    result = _result(connection, sql, table=table, quantity_column=quantity_column)
    result["total_rows"] = total
    result["share"] = result["finding_count"] / total if total else 0.0
    if group_column is not None:
        group = quote(group_column)
        group_sql = (
            f"SELECT {group}, count(*) AS negative_rows FROM {source} "
            f"WHERE {quantity} < 0 GROUP BY {group} "
            f"ORDER BY negative_rows DESC, {group}"
        )
        rows = connection.execute(group_sql).fetchall()
        result["group_column"] = group_column
        result["group_sql"] = group_sql
        result["group_count"] = len(rows)
        result["group_counts"] = [
            {"group": to_json(key), "negative_rows": n} for key, n in rows[:GROUP_LIMIT]
        ]
    return result


@tool
def find_store_gaps(
    connection,
    table: str,
    date_column: str,
    store_column: str,
    min_gap_days: int = 7,
) -> dict:
    """Stores with a run of at least min_gap_days days between two sales dates."""
    try:
        min_gap_days = _whole_days(min_gap_days, "min_gap_days")
    except ValueError as error:
        return {"error": str(error)}
    _check_columns(connection, table, date_column, store_column)
    date, store = quote(date_column), quote(store_column)
    sql = (
        f"WITH days AS (SELECT DISTINCT {store} AS store, CAST({date} AS DATE) AS day "
        f"FROM {quote(table)} WHERE {store} IS NOT NULL AND {date} IS NOT NULL), "
        "steps AS (SELECT store, day, "
        "lag(day) OVER (PARTITION BY store ORDER BY day) AS previous_day FROM days) "
        "SELECT store, previous_day + 1 AS gap_start, day - 1 AS gap_end, "
        "day - previous_day - 1 AS gap_days FROM steps "
        "WHERE previous_day IS NOT NULL "
        f"AND day - previous_day - 1 >= {max(min_gap_days, 1)} "
        "ORDER BY gap_days DESC, store, gap_start"
    )
    stores = connection.execute(
        f"SELECT count(DISTINCT store) FROM ({sql})"
    ).fetchone()[0]
    return _result(
        connection,
        sql,
        table=table,
        min_gap_days=min_gap_days,
        stores_with_gaps=stores,
    )


@tool
def check_join_coverage(
    connection,
    child_table: str,
    parent_table: str,
    key: str,
    parent_key: str | None = None,
) -> dict:
    """Child keys with no row in the parent table, e.g. sold items with no product."""
    parent_key = parent_key or key
    _check_columns(connection, child_table, key)
    _check_columns(connection, parent_table, parent_key)
    child_key, parent_col = quote(key), quote(parent_key)
    child, parent = quote(child_table), quote(parent_table)
    sql = (
        f"SELECT {child_key} AS missing_key, count(*) AS child_rows FROM {child} "
        f"WHERE {child_key} IS NOT NULL AND {child_key} NOT IN "
        f"(SELECT {parent_col} FROM {parent} WHERE {parent_col} IS NOT NULL) "
        "GROUP BY missing_key ORDER BY child_rows DESC, missing_key"
    )
    affected = connection.execute(
        f"SELECT coalesce(sum(child_rows), 0) FROM ({sql})"
    ).fetchone()[0]
    return _result(
        connection,
        sql,
        child_table=child_table,
        parent_table=parent_table,
        key=key,
        parent_key=parent_key,
        child_rows_affected=int(affected),
        child_rows=_total(connection, child_table),
    )


@tool
def check_units(
    connection, table: str, quantity_column: str, item_column: str | None = None
) -> dict:
    """Rows with a fractional quantity, which suggests sale by weight."""
    _check_columns(connection, table, quantity_column, item_column)
    source, quantity = quote(table), quote(quantity_column)
    fraction = f"{quantity} <> round({quantity})"
    sql = f"SELECT * FROM {source} WHERE {fraction} ORDER BY {quantity}"
    total = _total(connection, table)
    result = _result(connection, sql, table=table, quantity_column=quantity_column)
    result["total_rows"] = total
    result["share"] = result["finding_count"] / total if total else 0.0
    if item_column is not None:
        item = quote(item_column)
        item_sql = (
            f"SELECT {item}, count(*) AS fractional_rows FROM {source} "
            f"WHERE {fraction} GROUP BY {item} ORDER BY fractional_rows DESC, {item}"
        )
        rows = connection.execute(item_sql).fetchall()
        result["item_column"] = item_column
        result["item_sql"] = item_sql
        result["item_count"] = len(rows)
        result["item_counts"] = [
            {"item": to_json(key), "fractional_rows": n}
            for key, n in rows[:GROUP_LIMIT]
        ]
    return result


@tool
def find_stockout_candidates(
    connection,
    table: str,
    store_column: str,
    item_column: str,
    date_column: str,
    quantity_column: str,
    min_zero_days: int = 7,
    min_daily_sales: float = 1.0,
) -> dict:
    """Store and item pairs with a long zero-sale run where the item usually sells.

    A day with no row, or no positive quantity, is a zero-sale day. Only days
    between the pair's first and last sale count, so items not yet launched or
    already dropped are not flagged. The normal rate is the pair's units per day
    over its whole span from first to last sale.
    """
    try:
        min_zero_days = _whole_days(min_zero_days, "min_zero_days")
    except ValueError as error:
        return {"error": str(error)}
    if (
        isinstance(min_daily_sales, bool)
        or not isinstance(min_daily_sales, int | float)
        or min_daily_sales < 0
    ):
        return {"error": "min_daily_sales must be a number, 0 or more"}
    _check_columns(
        connection, table, store_column, item_column, date_column, quantity_column
    )
    store, item = quote(store_column), quote(item_column)
    date, quantity = quote(date_column), quote(quantity_column)
    sql = (
        f"WITH daily AS (SELECT {store} AS store, {item} AS item, "
        f"CAST({date} AS DATE) AS day, sum({quantity}) AS units "
        f"FROM {quote(table)} WHERE {store} IS NOT NULL AND {item} IS NOT NULL "
        f"AND {date} IS NOT NULL GROUP BY ALL), "
        "sold AS (SELECT store, item, day, units FROM daily WHERE units > 0), "
        "span AS (SELECT store, item, min(day) AS first_sale, max(day) AS last_sale, "
        "sum(units) AS total_units FROM sold GROUP BY store, item), "
        "calendar AS (SELECT store, item, total_units, first_sale, last_sale, "
        "CAST(unnest(generate_series(first_sale, last_sale, INTERVAL 1 DAY)) "
        "AS DATE) AS day FROM span), "
        "zero_days AS (SELECT c.store, c.item, c.total_units, c.first_sale, "
        "c.last_sale, c.day, "
        "c.day - CAST(row_number() OVER "
        "(PARTITION BY c.store, c.item ORDER BY c.day) AS INTEGER) AS run_id "
        "FROM calendar c LEFT JOIN sold s ON s.store = c.store AND s.item = c.item "
        "AND s.day = c.day WHERE s.day IS NULL), "
        "runs AS (SELECT store, item, min(day) AS run_start, max(day) AS run_end, "
        "count(*) AS zero_days, any_value(total_units) AS total_units, "
        "any_value(first_sale) AS first_sale, any_value(last_sale) AS last_sale "
        "FROM zero_days GROUP BY store, item, run_id) "
        "SELECT store, item, run_start, run_end, zero_days, "
        "total_units / (last_sale - first_sale + 1) AS normal_daily_sales "
        f"FROM runs WHERE zero_days >= {max(min_zero_days, 1)} "
        f"AND total_units / (last_sale - first_sale + 1) "
        f">= {float(min_daily_sales)!r} "
        "ORDER BY zero_days DESC, store, item, run_start"
    )
    pairs = connection.execute(
        f"SELECT count(DISTINCT (store, item)) FROM ({sql})"
    ).fetchone()[0]
    return _result(
        connection,
        sql,
        table=table,
        min_zero_days=min_zero_days,
        min_daily_sales=min_daily_sales,
        pairs_with_runs=pairs,
    )


@tool
def find_spikes(
    connection,
    table: str,
    group_columns: list[str],
    quantity_column: str,
    factor: float = 10,
) -> dict:
    """Rows whose quantity is above factor times their group's median positive value."""
    if not group_columns:
        return {"error": "group_columns must name at least one column"}
    if isinstance(factor, bool) or not isinstance(factor, int | float) or factor <= 0:
        return {"error": "factor must be a number above 0"}
    _check_columns(connection, table, quantity_column, *group_columns)
    source, quantity = quote(table), quote(quantity_column)
    groups = ", ".join(quote(c) for c in group_columns)
    match = " AND ".join(
        f"t.{quote(c)} IS NOT DISTINCT FROM m.{quote(c)}" for c in group_columns
    )
    sql = (
        f"WITH medians AS (SELECT {groups}, median({quantity}) AS group_median "
        f"FROM {source} WHERE {quantity} > 0 GROUP BY {groups}) "
        "SELECT t.*, m.group_median, "
        f"t.{quantity} / m.group_median AS times_median "
        f"FROM {source} t JOIN medians m ON {match} "
        f"WHERE t.{quantity} > {float(factor)!r} * m.group_median "
        "ORDER BY times_median DESC"
    )
    return _result(
        connection,
        sql,
        table=table,
        group_columns=group_columns,
        quantity_column=quantity_column,
        factor=factor,
    )
