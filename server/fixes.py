"""Apply the fixes of a cleaning plan to sales_daily and log each one.

See docs/cleaning-plan.md. Only drop_duplicates and drop_rows remove rows. The
filter (`where`) is a SQL condition on the sales_daily columns. It is parsed
first and refused when it holds a subquery or more than one statement, so it
cannot read files.
"""

import csv
import json
from pathlib import Path

import duckdb

from server.db import literal, quote, read_call
from server.plan import FIX_TYPES, KEYS, STANDARD_TABLES, PlanError

LOG_COLUMNS = [
    "fix_id", "type", "rows_affected", "units_removed", "units_changed",
    "reason", "source_check", "table",
]  # fmt: skip
# Units are units_sold minus units_returned. split_returns moves units from one to
# the other, so it leaves the total as it was.
UNITS = "coalesce(units_sold, 0) - coalesce(units_returned, 0)"
REMOVING = {"drop_duplicates", "drop_rows"}
# The logged units are summed as exact decimals, so the same rows give the same
# total on every run, in whatever order the threads add them. 16 decimal places
# keep each value well below a float's precision.
_EXACT = "DECIMAL(38, 16)"
_TABLE = "sales"
_COLUMNS = list(STANDARD_TABLES["sales_daily"])
_ROW = "_rn"  # the position of the row in the file, kept through the fixes


def _walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def check_filter(connection, where: str, fix_id: str) -> str:
    """Return the filter as a parenthesised SQL condition, or raise PlanError."""
    condition = f"({where}\n)"
    raw = connection.execute(
        "SELECT json_serialize_sql(?)",
        [f"SELECT 1 FROM {_TABLE} WHERE {condition}"],
    ).fetchone()[0]
    tree = json.loads(raw)
    if tree.get("error"):
        raise PlanError(
            f"fixes {fix_id}: where is not a valid condition: "
            f"{tree.get('error_message', '')}"
        )
    nodes = list(_walk(tree))
    selects = [n for n in nodes if n.get("type") == "SELECT_NODE"]
    if len(selects) != 1 or any(n.get("class") == "SUBQUERY" for n in nodes):
        raise PlanError(f"fixes {fix_id}: where must be one condition, no subquery")
    return condition


def _exact_sum(
    connection, expression: str, condition: str, params, fix_id, source=_TABLE
) -> float:
    """The exact sum of expression over the rows that match condition.

    Raise PlanError when one of the values is NaN or infinite: the units a fix
    removes or changes there cannot be logged, and the run would not reconcile.
    """
    # The CASE keeps NaN and infinity away from the cast, which refuses them.
    total, bad = connection.execute(
        f"SELECT CAST(coalesce(sum(CASE WHEN isfinite(x) THEN CAST(x AS {_EXACT}) "
        f"END), 0) AS DOUBLE), count(*) FILTER (WHERE NOT isfinite(x)) "
        f"FROM (SELECT {expression} AS x FROM {source} WHERE {condition})",
        params,
    ).fetchone()
    if bad:
        raise PlanError(
            f"fixes {fix_id}: {bad} of the rows it removes or changes have NaN or "
            "infinite units, so the change cannot be logged. Leave those rows out "
            "of where, or correct them in the source."
        )
    return total


def _count(connection, condition: str) -> int:
    sql = f"SELECT count(*) FROM {_TABLE} WHERE {condition}"
    return connection.execute(sql).fetchone()[0]


def _duplicates(fix: dict, condition: str) -> str:
    """The condition for the rows drop_duplicates removes: every targeted row
    but the first of its key, in file order."""
    keys = fix.get("keys") or KEYS["sales_daily"]
    group = ", ".join(quote(k) for k in keys)
    return (
        f"{_ROW} IN (SELECT {_ROW} FROM ("
        f"SELECT {_ROW}, row_number() OVER (PARTITION BY {group} ORDER BY {_ROW}) "
        f"AS n FROM {_TABLE} WHERE {condition}) WHERE n > 1)"
    )


def _drop_duplicates(connection, fix: dict, condition: str) -> int:
    return connection.execute(
        f"DELETE FROM {_TABLE} WHERE {_duplicates(fix, condition)}"
    ).fetchone()[0]


def _recode_key(connection, fix: dict, condition: str) -> int:
    column = quote(fix["column"])
    cases = " ".join(
        "WHEN CAST({c} AS VARCHAR) = ? THEN ?".format(c=column) for _ in fix["mapping"]
    )
    params = [str(x) for pair in fix["mapping"].items() for x in pair]
    return connection.execute(
        f"UPDATE {_TABLE} SET {column} = CASE {cases} ELSE {column} END "
        f"WHERE {condition} AND CAST({column} AS VARCHAR) IN "
        f"({', '.join('?' for _ in fix['mapping'])}) "
        f"AND CAST({column} AS VARCHAR) <> CASE {cases} END",
        params + [str(k) for k in fix["mapping"]] + params,
    ).fetchone()[0]


def _split_returns(connection, fix: dict, condition: str) -> int:
    return connection.execute(
        f"UPDATE {_TABLE} SET "
        "units_returned = coalesce(units_returned, 0) - units_sold, "
        f"units_sold = 0 WHERE {condition} AND units_sold < 0"
    ).fetchone()[0]


def _set_flag(connection, fix: dict, condition: str) -> int:
    flag = quote(fix["flag"])
    return connection.execute(
        f"UPDATE {_TABLE} SET {flag} = ? WHERE {condition} "
        f"AND {flag} IS DISTINCT FROM ?",
        [fix["value"], fix["value"]],
    ).fetchone()[0]


def _fill_missing_days(connection, fix: dict, condition: str) -> int:
    return connection.execute(
        f"""INSERT INTO {_TABLE}
        WITH pairs AS (
            SELECT store_id, sku_id, min(date) AS first_day, max(date) AS last_day
            FROM {_TABLE} WHERE {condition}
              AND store_id IS NOT NULL AND sku_id IS NOT NULL GROUP BY ALL
        ), grid AS (
            SELECT store_id, sku_id, CAST(day AS DATE) AS date
            FROM pairs, generate_series(first_day, last_day, INTERVAL 1 DAY) AS t(day)
        )
        SELECT g.date, g.store_id, g.sku_id, 0.0, 0.0, false, true, false,
               (SELECT coalesce(max({_ROW}), 0) FROM {_TABLE})
               + row_number() OVER (ORDER BY g.store_id, g.sku_id, g.date)
        FROM grid g WHERE NOT EXISTS (
            SELECT 1 FROM {_TABLE} s
            WHERE s.store_id = g.store_id AND s.sku_id = g.sku_id AND s.date = g.date
        )"""
    ).fetchone()[0]


def _fix_date_format(connection, fix: dict, condition: str) -> int:
    """Swap day and month for the rows matched: a d/m date read as m/d."""
    bad = _count(connection, f"{condition} AND day(date) > 12")
    if bad:
        raise PlanError(
            f"fixes {fix['id']}: {bad} matched dates have a day above 12, so day "
            "and month cannot be swapped. Narrow where."
        )
    return connection.execute(
        f"UPDATE {_TABLE} SET date = make_date(year(date), day(date), month(date)) "
        f"WHERE {condition} AND date IS NOT NULL"
    ).fetchone()[0]


def _scale_value(connection, fix: dict, condition: str) -> int:
    column = quote(fix["column"])
    return connection.execute(
        f"UPDATE {_TABLE} SET {column} = {column} * ? "
        f"WHERE {condition} AND {column} IS NOT NULL",
        [float(fix["factor"])],
    ).fetchone()[0]


def _drop_rows(connection, fix: dict, condition: str) -> int:
    return connection.execute(f"DELETE FROM {_TABLE} WHERE {condition}").fetchone()[0]


def _unit_effect(connection, fix: dict, condition: str) -> tuple[float, float]:
    """(units_removed, units_changed) for a fix other than scale_value, from the
    rows it targets, before it runs. Only drop_duplicates and drop_rows remove
    units, so every other fix logs 0. scale_value logs the change as stored, in
    _scale_with_effect."""
    kind, fix_id = fix["type"], fix["id"]
    if kind == "drop_rows":
        return _exact_sum(connection, UNITS, condition, [], fix_id), 0.0
    if kind == "drop_duplicates":
        rows = _duplicates(fix, condition)
        return _exact_sum(connection, UNITS, rows, [], fix_id), 0.0
    return 0.0, 0.0


_APPLY = {
    "drop_duplicates": _drop_duplicates,
    "recode_key": _recode_key,
    "split_returns": _split_returns,
    "set_flag": _set_flag,
    "fill_missing_days": _fill_missing_days,
    "fix_date_format": _fix_date_format,
    "scale_value": _scale_value,
    "drop_rows": _drop_rows,
}
assert set(_APPLY) == set(FIX_TYPES)



def _scale_with_effect(connection, fix: dict, condition: str) -> tuple[int, float]:
    """Compare the targeted values before and after DuckDB stores the update."""
    column = quote(fix["column"])
    target = f"{condition} AND {column} IS NOT NULL"
    # Check targeted values before the update; non-finite changes cannot be logged.
    _exact_sum(connection, column, target, [], fix["id"])
    connection.execute(
        f"CREATE OR REPLACE TEMP TABLE scale_before AS "
        f"SELECT {_ROW}, {column} AS value FROM {_TABLE} WHERE {target}"
    )
    affected = _scale_value(connection, fix, condition)
    sign = "-" if fix["column"] == "units_returned" else ""
    source = f"{_TABLE} s JOIN scale_before b ON s.{_ROW} = b.{_ROW}"
    delta = f"{sign}(CAST(s.{column} AS DOUBLE) - CAST(b.value AS DOUBLE))"
    changed = _exact_sum(connection, delta, "true", [], fix["id"], source)
    return affected, changed


def apply_fixes(
    connection: duckdb.DuckDBPyConnection, parquet: Path, plan: dict
) -> list[dict]:
    """Apply the plan's fixes to the sales_daily Parquet file and rewrite it.

    Returns one log entry for each fix, in order, with the units each one
    removed (drop_duplicates, drop_rows) or changed (scale_value), and 0 for the
    fixes that cannot change units. The option
    fill_missing_days_with_zero adds a fix_missing_days entry at the end.
    """
    fixes = list(plan["fixes"])
    if plan["options"]["fill_missing_days_with_zero"] and not any(
        f["type"] == "fill_missing_days" for f in fixes
    ):
        fixes.append(
            {
                "id": "option-fill_missing_days_with_zero",
                "type": "fill_missing_days",
                "reason": "Option fill_missing_days_with_zero is true.",
                "check": "date_coverage",
            }
        )
    if not fixes:
        return []
    cols = ", ".join(_COLUMNS)
    # file_row_number is the order of the rows in the file, the same on every run.
    connection.execute(
        f"CREATE OR REPLACE TABLE {_TABLE} AS SELECT {cols}, "
        f"file_row_number AS {_ROW} FROM {read_call(parquet, file_row_number=True)}"
    )
    log = []
    for fix in fixes:
        condition = check_filter(connection, fix.get("where", "true"), fix["id"])
        try:
            if fix["type"] == "scale_value":
                removed = 0.0
                affected, changed = _scale_with_effect(connection, fix, condition)
            else:
                removed, changed = _unit_effect(connection, fix, condition)
                affected = _APPLY[fix["type"]](connection, fix, condition)
        except duckdb.Error as error:
            raise PlanError(f"fixes {fix['id']}: {error}") from error
        log.append(
            {
                "fix_id": fix["id"],
                "type": fix["type"],
                "rows_affected": affected,
                "units_removed": removed,
                "units_changed": changed,
                "reason": fix["reason"],
                "source_check": fix["check"],
                "table": "sales_daily",
            }
        )
    connection.execute(
        f"COPY (SELECT {cols} FROM {_TABLE} ORDER BY {_ROW}) "
        f"TO {literal(str(parquet))} (FORMAT parquet)"
    )
    return log


def write_log(log: list[dict], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=LOG_COLUMNS)
        writer.writeheader()
        writer.writerows(log)
