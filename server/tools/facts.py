"""Fact tools for describing raw retail data.

The tools return facts only, as plain JSON-ready data. They read through
connect_raw, so the raw data is opened read-only. The data folder comes from the
environment variable RAW_DATA_DIR. A bad table, column or query gives
{"error": message} instead of an exception.
"""

import datetime
import inspect
import os
import re
from decimal import Decimal
from functools import wraps
from pathlib import Path

import duckdb

from server.db import connect_raw

DEFAULT_ROW_LIMIT = 200
TOP_VALUES = 5
SAMPLE_ROWS = 5
# A run of missing dates at least this long is returned as a range.
RANGE_MIN_DAYS = 7

_NUMBER_OR_DATE = re.compile(
    r"^(U?(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT)|FLOAT|DOUBLE|DECIMAL.*"
    r"|DATE|TIME.*)$"
)


class FactError(Exception):
    """A problem the agent can read and act on."""


def _json(value):
    """Turn a DuckDB value into plain JSON-ready data."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, bytes | bytearray):
        return value.hex()
    if isinstance(value, list | tuple):
        return [_json(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json(item) for key, item in value.items()}
    return str(value)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _open() -> duckdb.DuckDBPyConnection:
    raw_dir = os.environ.get("RAW_DATA_DIR")
    if not raw_dir:
        raise FactError("RAW_DATA_DIR is not set: it must point at one dataset folder")
    if not Path(raw_dir).is_dir():
        raise FactError(f"RAW_DATA_DIR is not a folder: {raw_dir}")
    return connect_raw(raw_dir)


def _columns(connection, table: str) -> dict[str, str]:
    """Column names and types of a table; raise FactError if it does not exist."""
    tables = [row[0] for row in connection.execute("SHOW TABLES").fetchall()]
    if table not in tables:
        raise FactError(f"Unknown table {table!r}. Tables: {sorted(tables)}")
    rows = connection.execute(f"DESCRIBE {_quote(table)}").fetchall()
    return {row[0]: row[1] for row in rows}


def _require_column(columns: dict[str, str], table: str, column: str) -> None:
    if column not in columns:
        raise FactError(
            f"Unknown column {column!r} in table {table!r}. Columns: {list(columns)}"
        )


def _tool(function):
    """Give the function a connection and turn errors into {"error": message}."""

    @wraps(function)
    def wrapper(*args, **kwargs):
        try:
            connection = _open()
        except FactError as error:
            return {"error": str(error)}
        try:
            return function(connection, *args, **kwargs)
        except FactError as error:
            return {"error": str(error)}
        except duckdb.Error as error:
            return {"error": f"SQL error: {error}"}
        finally:
            connection.close()

    # The connection is injected, so it is not part of the public signature.
    signature = inspect.signature(function)
    parameters = list(signature.parameters.values())[1:]
    wrapper.__signature__ = signature.replace(parameters=parameters)
    return wrapper


@_tool
def list_tables(connection) -> dict:
    """Each table with its row count, columns and types."""
    tables = []
    for (name,) in connection.execute("SHOW TABLES").fetchall():
        columns = _columns(connection, name)
        count = connection.execute(f"SELECT count(*) FROM {_quote(name)}").fetchone()[0]
        tables.append(
            {
                "table": name,
                "row_count": count,
                "columns": [{"name": c, "type": t} for c, t in columns.items()],
            }
        )
    return {"tables": tables}


@_tool
def profile_table(connection, table: str) -> dict:
    """Per column: type, nulls, distinct, min, max, top values; plus sample rows."""
    columns = _columns(connection, table)
    source = _quote(table)
    total = connection.execute(f"SELECT count(*) FROM {source}").fetchone()[0]
    profiles = []
    for name, type_ in columns.items():
        col = _quote(name)
        nulls, distinct = connection.execute(
            f"SELECT count(*) - count({col}), count(DISTINCT {col}) FROM {source}"
        ).fetchone()
        profile = {
            "column": name,
            "type": type_,
            "null_count": nulls,
            "null_share": nulls / total if total else 0.0,
            "distinct_count": distinct,
        }
        if _NUMBER_OR_DATE.match(type_):
            low, high = connection.execute(
                f"SELECT min({col}), max({col}) FROM {source}"
            ).fetchone()
            profile["min"] = _json(low)
            profile["max"] = _json(high)
        top = connection.execute(
            f"SELECT {col}, count(*) AS n FROM {source} WHERE {col} IS NOT NULL "
            f"GROUP BY {col} ORDER BY n DESC, {col} LIMIT {TOP_VALUES}"
        ).fetchall()
        profile["top_values"] = [{"value": _json(v), "count": n} for v, n in top]
        profiles.append(profile)
    cursor = connection.execute(f"SELECT * FROM {source} LIMIT {SAMPLE_ROWS}")
    sample = [dict(zip(columns, _json(list(row)))) for row in cursor.fetchall()]
    return {
        "table": table,
        "row_count": total,
        "columns": profiles,
        "sample_rows": sample,
    }


def _coverage(dates: list[datetime.date]) -> dict:
    """First and last date and the missing dates of a sorted list of distinct dates."""
    one_day = datetime.timedelta(days=1)
    singles, ranges = [], []
    for before, after in zip(dates, dates[1:]):
        days = (after - before).days - 1
        if days < 1:
            continue
        start, end = before + one_day, after - one_day
        if days >= RANGE_MIN_DAYS:
            ranges.append(
                {"start": start.isoformat(), "end": end.isoformat(), "days": days}
            )
        else:
            singles.extend(
                (start + datetime.timedelta(days=i)).isoformat() for i in range(days)
            )
    return {
        "first_date": dates[0].isoformat() if dates else None,
        "last_date": dates[-1].isoformat() if dates else None,
        "missing_dates": singles,
        "missing_ranges": ranges,
        "missing_count": len(singles) + sum(r["days"] for r in ranges),
    }


@_tool
def date_coverage(
    connection, table: str, date_column: str, group_column: str | None = None
) -> dict:
    """First and last date and the missing dates, per group if a group column is given.

    Runs of RANGE_MIN_DAYS or more missing dates come back as ranges in
    missing_ranges; shorter runs are listed in missing_dates.
    """
    columns = _columns(connection, table)
    _require_column(columns, table, date_column)
    if group_column is not None:
        _require_column(columns, table, group_column)
    date = _quote(date_column)
    group = _quote(group_column) if group_column else "NULL"
    try:
        rows = connection.execute(
            f"SELECT DISTINCT {group}, CAST({date} AS DATE) AS d FROM {_quote(table)} "
            f"WHERE {date} IS NOT NULL ORDER BY 1, 2"
        ).fetchall()
    except duckdb.ConversionException as error:
        raise FactError(
            f"Column {date_column!r} cannot be read as dates: {error}"
        ) from error
    by_group: dict = {}
    for key, day in rows:
        by_group.setdefault(key, []).append(day)
    if group_column is None:
        return {
            "table": table,
            "date_column": date_column,
            **_coverage(by_group.get(None, [])),
        }
    return {
        "table": table,
        "date_column": date_column,
        "group_column": group_column,
        "groups": [
            {"group": _json(key), **_coverage(days)} for key, days in by_group.items()
        ],
    }


@_tool
def run_sql(connection, sql: str, limit: int = DEFAULT_ROW_LIMIT) -> dict:
    """Run one SELECT or WITH statement and return at most `limit` rows."""
    if limit < 1:
        raise FactError("limit must be at least 1")
    try:
        statements = connection.extract_statements(sql)
    except duckdb.Error as error:
        raise FactError(f"SQL error: {error}") from error
    if len(statements) != 1:
        raise FactError("Only one SQL statement is allowed")
    if statements[0].type != duckdb.StatementType.SELECT:
        raise FactError("Only a single SELECT or WITH statement is allowed")
    # The statement runs as written, so trailing comments and semicolons are
    # fine. The rows past the limit are counted in chunks, not kept.
    cursor = connection.execute(sql)
    names = [column[0] for column in cursor.description]
    rows = cursor.fetchmany(limit)
    total = len(rows)
    while chunk := cursor.fetchmany(1000):
        total += len(chunk)
    return {
        "columns": names,
        "rows": [_json(list(row)) for row in rows],
        "total_rows": total,
        "truncated": total > len(rows),
    }
