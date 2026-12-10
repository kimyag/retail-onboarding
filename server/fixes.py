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

from server.db import _GLOB_ESCAPES
from server.plan import FIX_TYPES, KEYS, PlanError

LOG_COLUMNS = ["fix_id", "type", "rows_affected", "reason", "source_check"]
REMOVING = {"drop_duplicates", "drop_rows"}
_TABLE = "sales"
_COLUMNS = [
    "date", "store_id", "sku_id", "units_sold", "units_returned",
    "on_promo", "is_filled_zero", "stockout_suspect",
]  # fmt: skip


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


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


def _count(connection, condition: str) -> int:
    sql = f"SELECT count(*) FROM {_TABLE} WHERE {condition}"
    return connection.execute(sql).fetchone()[0]


def _drop_duplicates(connection, fix: dict, condition: str) -> int:
    keys = fix.get("keys") or KEYS["sales_daily"]
    group = ", ".join(_quote(k) for k in keys)
    return connection.execute(
        f"DELETE FROM {_TABLE} WHERE _rn IN (SELECT _rn FROM ("
        f"SELECT _rn, row_number() OVER (PARTITION BY {group} ORDER BY _rn) AS n "
        f"FROM {_TABLE} WHERE {condition}) WHERE n > 1)"
    ).fetchone()[0]


def _recode_key(connection, fix: dict, condition: str) -> int:
    column = _quote(fix["column"])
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
        "UPDATE sales SET units_returned = coalesce(units_returned, 0) - units_sold, "
        f"units_sold = 0 WHERE {condition} AND units_sold < 0"
    ).fetchone()[0]


def _set_flag(connection, fix: dict, condition: str) -> int:
    flag = _quote(fix["flag"])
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
               (SELECT coalesce(max(_rn), 0) FROM {_TABLE}) + row_number() OVER ()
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
    column = _quote(fix["column"])
    return connection.execute(
        f"UPDATE {_TABLE} SET {column} = {column} * ? "
        f"WHERE {condition} AND {column} IS NOT NULL",
        [float(fix["factor"])],
    ).fetchone()[0]


def _drop_rows(connection, fix: dict, condition: str) -> int:
    return connection.execute(f"DELETE FROM {_TABLE} WHERE {condition}").fetchone()[0]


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


def apply_fixes(
    connection: duckdb.DuckDBPyConnection, parquet: Path, plan: dict
) -> list[dict]:
    """Apply the plan's fixes to the sales_daily Parquet file and rewrite it.

    Returns one log entry for each fix, in order. The option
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
    path = str(parquet).replace("'", "''")
    read_path = str(parquet).translate(_GLOB_ESCAPES).replace("'", "''")
    cols = ", ".join(_COLUMNS)
    connection.execute(
        f"CREATE OR REPLACE TABLE {_TABLE} AS SELECT {cols}, "
        f"row_number() OVER () AS _rn FROM read_parquet('{read_path}')"
    )
    log = []
    for fix in fixes:
        condition = check_filter(connection, fix.get("where", "true"), fix["id"])
        try:
            affected = _APPLY[fix["type"]](connection, fix, condition)
        except duckdb.Error as error:
            raise PlanError(f"fixes {fix['id']}: {error}") from error
        log.append(
            {
                "fix_id": fix["id"],
                "type": fix["type"],
                "rows_affected": affected,
                "reason": fix["reason"],
                "source_check": fix["check"],
            }
        )
    connection.execute(
        f"COPY (SELECT {cols} FROM {_TABLE} ORDER BY _rn) TO '{path}' (FORMAT parquet)"
    )
    return log


def write_log(log: list[dict], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=LOG_COLUMNS)
        writer.writeheader()
        writer.writerows(log)
