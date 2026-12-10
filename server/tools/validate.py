"""validate_clean: check that the clean tables are consistent and fully logged.

It reads the plan copy and the cleaning log that apply_plan left in the output
folder, and only reports: it never changes a file. Each check returns
{"name", "passed", "count", "samples", "sql"}, with up to 20 sample rows.
"""

import csv
import math
from pathlib import Path

import duckdb

from server.db import literal, read_call
from server.fixes import LOG_COLUMNS, REMOVING, UNITS
from server.plan import KEYS, STANDARD_TABLES, PlanError, load_plan
from server.tools.actions import mapped_query, repo_path, resolve_raw_dir

SAMPLE_LIMIT = 20
# Float totals of the same rows can differ in their last digits.
REL_TOL, ABS_TOL = 1e-9, 1e-6
# A "date_in_calendar" style check: (name, column, parent table, parent column).
_PARENTS = [
    ("sku_in_product", "sku_id", "product", "sku_id"),
    ("store_in_store", "store_id", "store", "store_id"),
    ("date_in_calendar", "date", "calendar", "date"),
]


def _parquet(out: Path, table: str) -> str:
    return read_call(out / f"{table}.parquet")


def _result(connection, name: str, count_sql: str, sample_sql: str) -> dict:
    """Run a query that finds bad rows; the check passes when it finds none."""
    count = connection.execute(count_sql).fetchone()[0]
    cursor = connection.execute(f"{sample_sql} LIMIT {SAMPLE_LIMIT}")
    names = [d[0] for d in cursor.description]
    samples = [dict(zip(names, row)) for row in cursor.fetchall()]
    return {
        "name": name,
        "passed": count == 0,
        "count": count,
        "samples": samples,
        "sql": sample_sql,
    }


def _unique_keys(connection, out: Path) -> dict:
    # One key column for the union: the key values of a row joined with ' / '.
    sql = " UNION ALL ".join(
        f"SELECT '{table}' AS table_name, "
        + " || ' / ' || ".join(f"CAST({k} AS VARCHAR)" for k in keys)
        + f" AS key, count(*) AS rows FROM {_parquet(out, table)} "
        f"GROUP BY {', '.join(keys)} HAVING count(*) > 1"
        for table, keys in KEYS.items()
    )
    return _result(connection, "unique_keys", f"SELECT count(*) FROM ({sql})", sql)


def _parent_check(connection, out: Path, name, column, parent, parent_column) -> dict:
    # A sale with an empty key cannot join to its parent, so it is a finding too.
    sql = (
        f"SELECT DISTINCT s.{column} AS {column}, count(*) OVER "
        f"(PARTITION BY s.{column}) AS rows FROM {_parquet(out, 'sales_daily')} s "
        f"WHERE s.{column} IS NULL OR s.{column} NOT IN "
        f"(SELECT {parent_column} FROM {_parquet(out, parent)} "
        f"WHERE {parent_column} IS NOT NULL)"
    )
    return _result(connection, name, f"SELECT count(*) FROM ({sql})", sql)


def _number(value: float) -> str:
    """A number as SQL text. NaN and infinity are not literals in DuckDB."""
    if math.isfinite(value):
        return repr(value)
    return f"CAST('{value}' AS DOUBLE)"


def _figures(connection, name: str, sql: str, exact: bool = False, **extra) -> dict:
    """Run a query that returns one row, (expected, actual), and compare them."""
    expected, actual = connection.execute(sql).fetchone()
    return _compare(name, expected, actual, sql, exact, **extra)


def _compare(
    name: str, expected: float, actual: float, sql: str, exact: bool = False, **extra
) -> dict:
    if exact:
        ok = expected == actual
    else:
        ok = math.isclose(expected, actual, rel_tol=REL_TOL, abs_tol=ABS_TOL)
    sample = {"expected": expected, "actual": actual, **extra}
    return {
        "name": name,
        "passed": ok,
        "count": 0 if ok else 1,
        "samples": [] if ok else [sample],
        "sql": sql,
    }


# The columns the figures need, and how each one is read.
_LOG_NUMBERS = {"rows_affected": int, "units_removed": float, "units_changed": float}


def _read_log(path: Path) -> list[dict]:
    """Read the log with its numbers converted. Raise PlanError when it is
    malformed: a missing type or number column, or a blank or non-numeric count."""
    try:
        with open(path, newline="", encoding="utf-8") as file:
            reader = csv.DictReader(file)
            header = reader.fieldnames or []
            rows = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise PlanError(f"cleaning_log.csv cannot be read: {error}") from error
    for column in LOG_COLUMNS:
        if column not in header:
            raise PlanError(f"cleaning_log.csv has no {column} column")
    for number, row in enumerate(rows, start=2):
        for column, convert in _LOG_NUMBERS.items():
            try:
                row[column] = convert(row[column])
                if not math.isfinite(row[column]):
                    raise ValueError(row[column])
            except (TypeError, ValueError):
                raise PlanError(
                    f"cleaning_log.csv line {number}: {column} must be a number, "
                    f"not {row[column]!r}"
                ) from None
    return rows


def _expected_steps(plan: dict) -> list[tuple[str, str, str]]:
    """The ordered fix and derive steps that apply_plan writes to the log."""
    steps = [(f["id"], f["type"], "sales_daily") for f in plan["fixes"]]
    if plan["options"]["fill_missing_days_with_zero"] and not any(
        f["type"] == "fill_missing_days" for f in plan["fixes"]
    ):
        steps.append(
            ("option-fill_missing_days_with_zero", "fill_missing_days", "sales_daily")
        )
    for table in ("product", "store"):
        mapped = table in plan["tables"]
        suffix = "missing-keys" if mapped else "build"
        steps.append(
            (
                f"derive-{table}-{suffix}",
                "add_missing_keys" if mapped else "build_table",
                table,
            )
        )
        if table == "product" and "sales_unit" not in plan["tables"].get(table, {}).get(
            "columns", {}
        ):
            steps.append(("derive-product-sales_unit", "derive_column", table))
        if table == "store":
            steps.append(("derive-store-sale_dates", "derive_column", table))
    steps.extend(
        (f"derive-calendar-{suffix}", kind, "calendar")
        for suffix, kind in (
            ("build", "build_table"),
            ("holidays", "derive_column"),
            ("all_stores_closed", "derive_column"),
        )
    )
    return steps


def _log_check(plan: dict, path: Path) -> dict:
    """Compare the ordered log identities and tables with the plan and derive steps."""
    rows = ", ".join(
        f"({i}, {literal(fix_id)}, {literal(kind)}, {literal(table)})"
        for i, (fix_id, kind, table) in enumerate(_expected_steps(plan), 1)
    )
    sql = (
        f"WITH expected(pos, fix_id, type, table_name) AS (VALUES {rows}), "
        f"recorded AS (SELECT row_number() OVER () AS pos, fix_id, type, "
        f'"table" AS table_name FROM {read_call(path, all_varchar=True)}), '
        "differences AS (SELECT coalesce(e.pos, r.pos) AS position, "
        "CASE WHEN r.pos IS NULL THEN 'missing from log' "
        "WHEN e.pos IS NULL THEN 'not in plan' ELSE 'step differs' END AS problem, "
        "e.fix_id AS expected_fix_id, r.fix_id, e.type AS expected_type, "
        "r.type, e.table_name AS expected_table, r.table_name "
        "FROM expected e FULL OUTER JOIN recorded r ON e.pos = r.pos "
        "WHERE e.pos IS NULL OR r.pos IS NULL OR e.fix_id IS DISTINCT FROM r.fix_id "
        "OR e.type IS DISTINCT FROM r.type "
        "OR e.table_name IS DISTINCT FROM r.table_name) "
        "SELECT * FROM differences ORDER BY position"
    )
    with duckdb.connect(config={"temp_directory": ""}) as connection:
        return _result(
            connection, "log_matches_plan", f"SELECT count(*) FROM ({sql})", sql
        )


def _raw_figures(plan: dict, raw_dir: Path) -> tuple[int, float]:
    """Count and sum the mapped raw sales, before any fix."""
    with duckdb.connect(config={"temp_directory": ""}) as connection:
        query = mapped_query(connection, plan, raw_dir, "sales_daily")
        return connection.execute(
            f"SELECT count(*), coalesce(sum({UNITS}), 0) FROM ({query})"
        ).fetchone()


def _added(connection, out: Path) -> dict:
    """Count the stores and items that apply_plan added. Information only."""
    sql = " UNION ALL ".join(
        f"SELECT '{name}' AS table_name, {key} AS key "
        f"FROM {_parquet(out, table)} WHERE is_added"
        for name, table, key in (
            ("store", "store", "store_id"),
            ("product", "product", "sku_id"),
        )
    )
    sql = f"SELECT * FROM ({sql}) ORDER BY table_name DESC, key"
    count = lambda name: connection.execute(  # noqa: E731
        f"SELECT count(*) FROM ({sql}) WHERE table_name = '{name}'"
    ).fetchone()[0]
    stores, items = count("store"), count("product")
    cursor = connection.execute(f"{sql} LIMIT {SAMPLE_LIMIT}")
    names = [d[0] for d in cursor.description]
    samples = [dict(zip(names, row)) for row in cursor.fetchall()]
    return {"stores": stores, "items": items, "samples": samples, "sql": sql}


def validate_clean(output_dir: str) -> dict:
    """Check the clean tables in output_dir; report pass or fail for each check.

    Returns {"passed": bool, "checks": [...], "added": {...}}, or {"error": message}
    when the folder lacks the files apply_plan writes. "added" is information only:
    the counts of added stores and items, up to 20 sample keys and the SQL.
    """
    out = repo_path(output_dir).resolve()
    needed = [f"{t}.parquet" for t in STANDARD_TABLES]
    needed += ["cleaning_plan.yaml", "cleaning_log.csv"]
    missing = [n for n in needed if not (out / n).is_file()]
    if missing:
        return {"error": f"{out} is missing {missing}. Run apply_plan first."}
    try:
        plan = load_plan(out / "cleaning_plan.yaml")
        raw_rows, raw_units = _raw_figures(plan, resolve_raw_dir(plan))
        log = _read_log(out / "cleaning_log.csv")
    except (PlanError, KeyError) as error:
        return {"error": f"Could not read the plan or the log: {error}"}
    except duckdb.Error as error:
        return {"error": f"Could not read the raw data: {error}"}
    except OSError as error:
        return {"error": f"Could not read a file: {error}"}

    removed = sum(e["rows_affected"] for e in log if e["type"] in REMOVING)
    filled = sum(e["rows_affected"] for e in log if e["type"] == "fill_missing_days")
    units_removed = sum(e["units_removed"] for e in log)
    units_changed = sum(e["units_changed"] for e in log)
    sales = _parquet(out, "sales_daily")
    connection = duckdb.connect(config={"temp_directory": ""})
    try:
        checks = [_unique_keys(connection, out)]
        checks += [_parent_check(connection, out, *p) for p in _PARENTS]
        added = _added(connection, out)
        checks.append(
            _figures(
                connection,
                "row_counts",
                f"SELECT {raw_rows} - {removed} + {filled} AS expected, "
                f"count(*) AS actual FROM {sales}",
                exact=True,
                raw_rows=raw_rows,
                logged_removed=removed,
                logged_filled=filled,
            )
        )
        checks.append(
            _figures(
                connection,
                "unit_totals",
                f"SELECT {_number(raw_units)} - {units_removed!r} + {units_changed!r} "
                f"AS expected, coalesce(sum({UNITS}), 0) AS actual FROM {sales}",
                raw_units=raw_units,
                logged_removed=units_removed,
                logged_changed=units_changed,
            )
        )
    finally:
        connection.close()
    checks.append(_log_check(plan, out / "cleaning_log.csv"))
    return {
        "passed": all(c["passed"] for c in checks),
        "checks": checks,
        "added": added,
    }
