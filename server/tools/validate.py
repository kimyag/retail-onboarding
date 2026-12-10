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
from server.derive import derive_tables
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


def _figures(
    name: str, expected: float, actual: float, sql: str, exact: bool = False, **extra
) -> dict:
    if exact:
        ok = expected == actual
    else:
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


LOG_FIELDS = ["fix_id", "type", "rows_affected", "reason", "source_check"]
_NORMAL = (
    "SELECT coalesce(fix_id, '') AS fix_id, coalesce(type, '') AS type, "
    "TRY_CAST(rows_affected AS BIGINT) AS rows_affected, "
    "coalesce(reason, '') AS reason, coalesce(source_check, '') AS source_check"
)


def _log_columns(path: Path) -> list[str]:
    with open(path, newline="", encoding="utf-8") as file:
        return next(csv.reader(file), [])


def _log_text(value) -> str:
    """A replayed log value as the log writes it: 0 stays "0", only None is empty."""
    return "" if value is None else str(value)


def _log_sql(replayed: list[dict], path: Path) -> str:
    """The query that lists replayed entries the log lacks, and logged entries
    the replay did not make, comparing all five log fields."""
    names = ", ".join(LOG_FIELDS)
    rows = ", ".join(
        "(" + ", ".join(_literal(_log_text(e.get(f))) for f in LOG_FIELDS) + ")"
        for e in replayed
    )
    nulls = ", ".join(["NULL"] * len(LOG_FIELDS))
    values = f"VALUES {rows}" if rows else f"SELECT {nulls} WHERE false"
    return (
        f"WITH replayed AS ({_NORMAL} FROM ({values}) AS r({names})), "
        f"recorded AS ({_NORMAL} FROM read_csv("
        f"{_literal(str(path).translate(_GLOB_ESCAPES))}, "
        f"all_varchar = true)) "
        f"SELECT 'missing from log' AS problem, * FROM "
        f"(SELECT * FROM replayed EXCEPT SELECT * FROM recorded) "
        f"UNION ALL SELECT 'not in plan' AS problem, * FROM "
        f"(SELECT * FROM recorded EXCEPT SELECT * FROM replayed)"
    )


def _log_check(replayed: list[dict], path: Path) -> dict:
    """Pass when the recorded log holds exactly the entries the replay made,
    with the same reason and source check."""
    sql = _log_sql(replayed, path)
    absent = [f for f in LOG_FIELDS if f not in _log_columns(path)]
    if absent:
        return {
            "name": "log_matches_plan",
            "passed": False,
            "count": len(absent),
            "samples": [
                {"problem": "column missing from log", "column": c} for c in absent
            ][:SAMPLE_LIMIT],
            "sql": sql,
        }
    connection = duckdb.connect(config={"temp_directory": ""})
    try:
        return _result(
            connection, "log_matches_plan", f"SELECT count(*) FROM ({sql})", sql
        )
    finally:
        connection.close()


def _raw_figures(plan: dict, raw_dir: Path) -> tuple[int, float, list[dict]]:
    """Return the raw row count, the raw units after the plan's fixes, and the
    log entries the replayed fixes produce.

    The fixes are replayed on the mapped raw sales, so the unit total follows
    the plan, not the output files.
    """
    connection = duckdb.connect(config={"temp_directory": ""})
    try:
        with tempfile.TemporaryDirectory() as folder:
            mapped = Path(folder) / "sales_daily.parquet"
            targets = {t: Path(folder) / f"{t}.parquet" for t in STANDARD_TABLES}
            for table, target in targets.items():
                query = _mapped_query(connection, plan, raw_dir, table)
                connection.execute(f"COPY ({query}) TO {_literal(str(target))}")
            raw_rows = connection.execute(
                f"SELECT count(*) FROM read_parquet({_literal(str(mapped))})"
            ).fetchone()[0]
            replayed = apply_fixes(connection, mapped, plan)
            replayed += derive_tables(connection, plan, targets)
            units = connection.execute(
                f"SELECT coalesce(sum({UNITS}), 0) "
                f"FROM read_parquet({_literal(str(mapped))})"
            ).fetchone()[0]
    finally:
        connection.close()
    return raw_rows, units, replayed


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
        raw_rows, raw_units, replayed = _raw_figures(plan, _resolve_raw_dir(plan))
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
            exact=True,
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
    checks.append(_log_check(replayed, out / "cleaning_log.csv"))
    return {"passed": all(c["passed"] for c in checks), "checks": checks}
