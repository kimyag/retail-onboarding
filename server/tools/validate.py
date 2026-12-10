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

from server.db import literal, read_call
from server.derive import derive_tables
from server.fixes import LOG_COLUMNS, REMOVING, UNITS, apply_fixes
from server.plan import KEYS, STANDARD_TABLES, PlanError, load_plan
from server.tools.actions import mapped_query, repo_path, resolve_raw_dir

SAMPLE_LIMIT = 20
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
        ok = math.isclose(expected, actual, rel_tol=1e-9, abs_tol=1e-6)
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
    for column in ["type", *_LOG_NUMBERS]:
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


LOG_FIELDS = LOG_COLUMNS
_NORMAL = (
    "SELECT coalesce(fix_id, '') AS fix_id, coalesce(type, '') AS type, "
    "TRY_CAST(rows_affected AS BIGINT) AS rows_affected, "
    "TRY_CAST(units_removed AS DOUBLE) AS units_removed, "
    "TRY_CAST(units_changed AS DOUBLE) AS units_changed, "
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
    the replay did not make, comparing all the log fields and counting repeats."""
    names = ", ".join(LOG_FIELDS)
    rows = ", ".join(
        "(" + ", ".join(literal(_log_text(e.get(f))) for f in LOG_FIELDS) + ")"
        for e in replayed
    )
    nulls = ", ".join(["NULL"] * len(LOG_FIELDS))
    values = f"VALUES {rows}" if rows else f"SELECT {nulls} WHERE false"
    # Count each line: +1 for each time the replay makes it, -1 for each time the
    # log holds it. A line whose count is not 0 is missing, or extra, that many
    # times. EXCEPT would drop repeats, so it is not used.
    fields = ", ".join(LOG_FIELDS)
    return (
        f"WITH replayed AS ({_NORMAL} FROM ({values}) AS r({names})), "
        f"recorded AS ({_NORMAL} FROM {read_call(path, all_varchar=True)}), "
        f"counted AS (SELECT {fields}, sum(n) AS n FROM ("
        f"SELECT {fields}, 1 AS n FROM replayed UNION ALL "
        f"SELECT {fields}, -1 AS n FROM recorded) GROUP BY {fields}) "
        f"SELECT CASE WHEN n > 0 THEN 'missing from log' ELSE 'not in plan' END "
        f"AS problem, abs(n) AS copies, {fields} FROM counted WHERE n <> 0"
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
    """Return the raw row count, the raw units (before any fix) and the log
    entries a replay of the plan produces.

    The raw figures come from the mapped raw sales before the fixes, so they do
    not depend on the replay.
    """
    connection = duckdb.connect(config={"temp_directory": ""})
    try:
        with tempfile.TemporaryDirectory() as folder:
            mapped = Path(folder) / "sales_daily.parquet"
            targets = {t: Path(folder) / f"{t}.parquet" for t in STANDARD_TABLES}
            for table, target in targets.items():
                query = mapped_query(connection, plan, raw_dir, table)
                connection.execute(f"COPY ({query}) TO {literal(str(target))}")
            raw_rows = connection.execute(
                f"SELECT count(*) FROM {read_call(mapped)}"
            ).fetchone()[0]
            units = connection.execute(
                f"SELECT coalesce(sum({UNITS}), 0) FROM {read_call(mapped)}"
            ).fetchone()[0]
            replayed = apply_fixes(connection, mapped, plan)
            replayed += derive_tables(connection, plan, targets)
    finally:
        connection.close()
    return raw_rows, units, replayed


def validate_clean(output_dir: str) -> dict:
    """Check the clean tables in output_dir; report pass or fail for each check.

    Returns {"passed": bool, "checks": [...]}, or {"error": message} when the
    folder lacks the files apply_plan writes.
    """
    out = repo_path(output_dir).resolve()
    needed = [f"{t}.parquet" for t in STANDARD_TABLES]
    needed += ["cleaning_plan.yaml", "cleaning_log.csv"]
    missing = [n for n in needed if not (out / n).is_file()]
    if missing:
        return {"error": f"{out} is missing {missing}. Run apply_plan first."}
    try:
        plan = load_plan(out / "cleaning_plan.yaml")
        raw_rows, raw_units, replayed = _raw_figures(plan, resolve_raw_dir(plan))
        log = _read_log(out / "cleaning_log.csv")
    except (PlanError, KeyError) as error:
        return {"error": f"Could not read the plan or the log: {error}"}
    except duckdb.Error as error:
        return {"error": f"Could not replay the plan on the raw data: {error}"}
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
    checks.append(_log_check(replayed, out / "cleaning_log.csv"))
    return {"passed": all(c["passed"] for c in checks), "checks": checks}
