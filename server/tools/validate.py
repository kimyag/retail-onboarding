"""validate_clean: check that the clean tables are consistent and fully logged.

It reads the plan copy and the cleaning log that apply_plan left in the output
folder, and only reports: it never changes a file. Each check returns
{"name", "passed", "count", "samples", "sql"}, with up to 20 sample rows.
"""

import csv
import math
import tempfile
from pathlib import Path

import duckdb

from server.db import _GLOB_ESCAPES
from server.fixes import REMOVING, apply_fixes
from server.plan import KEYS, STANDARD_TABLES, PlanError, load_plan
from server.tools.actions import _literal, _mapped_query, _resolve_raw_dir

SAMPLE_LIMIT = 20
UNITS = "coalesce(units_sold, 0) - coalesce(units_returned, 0)"
# A "date_in_calendar" style check: (name, column, parent table, parent column).
_PARENTS = [
    ("sku_in_product", "sku_id", "product", "sku_id"),
    ("store_in_store", "store_id", "store", "store_id"),
    ("date_in_calendar", "date", "calendar", "date"),
]


def _parquet(out: Path, table: str) -> str:
    path = str(out / f"{table}.parquet").translate(_GLOB_ESCAPES)
    return f"read_parquet({_literal(path)})"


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
    return _result(
        connection, "unique_keys", f"SELECT count(*) FROM ({sql})", sql
    )


def _parent_check(connection, out: Path, name, column, parent, parent_column) -> dict:
    sql = (
        f"SELECT DISTINCT s.{column} AS {column}, count(*) OVER "
        f"(PARTITION BY s.{column}) AS rows FROM {_parquet(out, 'sales_daily')} s "
        f"WHERE s.{column} IS NOT NULL AND s.{column} NOT IN "
        f"(SELECT {parent_column} FROM {_parquet(out, parent)} "
        f"WHERE {parent_column} IS NOT NULL)"
    )
    return _result(connection, name, f"SELECT count(*) FROM ({sql})", sql)


def _figures(name: str, expected: float, actual: float, sql: str, **extra) -> dict:
    ok = math.isclose(expected, actual, rel_tol=1e-9, abs_tol=1e-6)
    sample = {"expected": expected, "actual": actual, **extra}
    return {
        "name": name,
        "passed": ok,
        "count": 0 if ok else 1,
        "samples": [] if ok else [sample],
        "sql": sql,
    }


def _read_log(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def _raw_figures(plan: dict, raw_dir: Path) -> tuple[int, float]:
    """Return the raw row count and the raw units, after the plan's fixes.

    The fixes are replayed on the mapped raw sales, so the unit total follows
    the plan, not the output files.
    """
    connection = duckdb.connect(config={"temp_directory": ""})
    try:
        with tempfile.TemporaryDirectory() as folder:
            mapped = Path(folder) / "sales_daily.parquet"
            query = _mapped_query(connection, plan, raw_dir, "sales_daily")
            connection.execute(f"COPY ({query}) TO {_literal(str(mapped))}")
            raw_rows = connection.execute(
                f"SELECT count(*) FROM read_parquet({_literal(str(mapped))})"
            ).fetchone()[0]
            apply_fixes(connection, mapped, plan)
            units = connection.execute(
                f"SELECT coalesce(sum({UNITS}), 0) "
                f"FROM read_parquet({_literal(str(mapped))})"
            ).fetchone()[0]
    finally:
        connection.close()
    return raw_rows, units


def validate_clean(output_dir: str) -> dict:
    """Check the clean tables in output_dir; report pass or fail for each check.

    Returns {"passed": bool, "checks": [...]}, or {"error": message} when the
    folder lacks the files apply_plan writes.
    """
    out = Path(output_dir).resolve()
    needed = [f"{t}.parquet" for t in STANDARD_TABLES]
    needed += ["cleaning_plan.yaml", "cleaning_log.csv"]
    missing = [n for n in needed if not (out / n).is_file()]
    if missing:
        return {"error": f"{out} is missing {missing}. Run apply_plan first."}
    try:
        plan = load_plan(out / "cleaning_plan.yaml")
        raw_rows, raw_units = _raw_figures(plan, _resolve_raw_dir(plan))
        log = _read_log(out / "cleaning_log.csv")
    except (PlanError, KeyError) as error:
        return {"error": f"Could not read the plan or the log: {error}"}
    except duckdb.Error as error:
        return {"error": f"Could not replay the plan on the raw data: {error}"}

    removed = sum(int(e["rows_affected"]) for e in log if e["type"] in REMOVING)
    filled = sum(
        int(e["rows_affected"]) for e in log if e["type"] == "fill_missing_days"
    )
    connection = duckdb.connect(config={"temp_directory": ""})
    try:
        checks = [_unique_keys(connection, out)]
        checks += [_parent_check(connection, out, *p) for p in _PARENTS]
        sales = _parquet(out, "sales_daily")
        actual_rows = connection.execute(f"SELECT count(*) FROM {sales}").fetchone()[0]
        actual_units = connection.execute(
            f"SELECT coalesce(sum({UNITS}), 0) FROM {sales}"
        ).fetchone()[0]
    finally:
        connection.close()
    checks.append(
        _figures(
            "row_counts",
            raw_rows - removed + filled,
            actual_rows,
            f"SELECT count(*) FROM {sales}",
            raw_rows=raw_rows,
            logged_removed=removed,
            logged_filled=filled,
        )
    )
    checks.append(
        _figures(
            "unit_totals",
            raw_units,
            actual_units,
            f"SELECT sum({UNITS}) FROM {sales}",
        )
    )
    return {"passed": all(c["passed"] for c in checks), "checks": checks}
