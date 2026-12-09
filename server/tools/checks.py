"""Retail check tools: clear retail rules that return their evidence.

Every check returns finding_count, sample_rows (at most SAMPLE_LIMIT) and sql, the
exact query that lists all the findings. Running that SQL again gives
finding_count rows. Column names and thresholds are inputs. Checks decide
nothing: they only report what the rule found. Errors come back as
{"error": message}, like the fact tools.
"""

from server.tools.facts import (
    _columns,
    _json,
    _quote,
    _require_column,
    _tool,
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
        dict(zip(names, _json(list(row)))) for row in cursor.fetchmany(SAMPLE_LIMIT)
    ]
    return {
        "finding_count": _count(connection, sql),
        "sample_rows": sample,
        "sql": sql,
        **summary,
    }


def _total(connection, table: str) -> int:
    return connection.execute(f"SELECT count(*) FROM {_quote(table)}").fetchone()[0]


def _check_columns(connection, table: str, *names: str | None) -> dict[str, str]:
    columns = _columns(connection, table)
    for name in names:
        if name is not None:
            _require_column(columns, table, name)
    return columns


def _whole_days(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a whole number of days, 0 or more")
    return value


@_tool
def check_duplicates(connection, table: str, key_columns: list[str]) -> dict:
    """Repeated keys and how often each repeats."""
    if not key_columns:
        return {"error": "key_columns must name at least one column"}
    _check_columns(connection, table, *key_columns)
    keys = ", ".join(_quote(c) for c in key_columns)
    sql = (
        f"SELECT {keys}, count(*) AS repeat_count FROM {_quote(table)} "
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


@_tool
def find_negative_sales(
    connection, table: str, quantity_column: str, group_column: str | None = None
) -> dict:
    """Rows with a negative quantity, their share, and a count per group if given."""
    _check_columns(connection, table, quantity_column, group_column)
    source, quantity = _quote(table), _quote(quantity_column)
    sql = f"SELECT * FROM {source} WHERE {quantity} < 0 ORDER BY {quantity}"
    total = _total(connection, table)
    result = _result(connection, sql, table=table, quantity_column=quantity_column)
    result["total_rows"] = total
    result["share"] = result["finding_count"] / total if total else 0.0
    if group_column is not None:
        group = _quote(group_column)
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
            {"group": _json(key), "negative_rows": n} for key, n in rows[:GROUP_LIMIT]
        ]
    return result


@_tool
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
    date, store = _quote(date_column), _quote(store_column)
    sql = (
        f"WITH days AS (SELECT DISTINCT {store} AS store, CAST({date} AS DATE) AS day "
        f"FROM {_quote(table)} WHERE {store} IS NOT NULL AND {date} IS NOT NULL), "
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


@_tool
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
    child_key, parent_col = _quote(key), _quote(parent_key)
    child, parent = _quote(child_table), _quote(parent_table)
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


@_tool
def check_units(
    connection, table: str, quantity_column: str, item_column: str | None = None
) -> dict:
    """Rows with a fractional quantity, which suggests sale by weight."""
    _check_columns(connection, table, quantity_column, item_column)
    source, quantity = _quote(table), _quote(quantity_column)
    fraction = f"{quantity} <> round({quantity})"
    sql = f"SELECT * FROM {source} WHERE {fraction} ORDER BY {quantity}"
    total = _total(connection, table)
    result = _result(connection, sql, table=table, quantity_column=quantity_column)
    result["total_rows"] = total
    result["share"] = result["finding_count"] / total if total else 0.0
    if item_column is not None:
        item = _quote(item_column)
        item_sql = (
            f"SELECT {item}, count(*) AS fractional_rows FROM {source} "
            f"WHERE {fraction} GROUP BY {item} ORDER BY fractional_rows DESC, {item}"
        )
        rows = connection.execute(item_sql).fetchall()
        result["item_column"] = item_column
        result["item_sql"] = item_sql
        result["item_count"] = len(rows)
        result["item_counts"] = [
            {"item": _json(key), "fractional_rows": n} for key, n in rows[:GROUP_LIMIT]
        ]
    return result
