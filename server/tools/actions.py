"""Tools for applying and validating cleaning plans.

apply_plan applies the column mapping and the fixes, and writes the cleaning
log. It reads the raw folder through
DuckDB and never writes there: output goes under runs/. A bad plan or path gives
{"error": message}.
"""

import os
import shutil
import tempfile
from pathlib import Path

import duckdb

from server.db import literal, quote, read_call
from server.derive import derive_tables
from server.fixes import REMOVING, apply_fixes, write_log
from server.plan import (
    FALSE_BY_DEFAULT,
    STANDARD_TABLES,
    PlanError,
    load_plan,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNS_DIR = REPO_ROOT / "runs"
_PLAN_FILES = ["cleaning_plan.yaml", "cleaning_log.csv"]
_SQL_TYPES = {
    "string": "VARCHAR",
    "integer": "BIGINT",
    "double": "DOUBLE",
    "boolean": "BOOLEAN",
    "date": "DATE",
}


def _expression(table: str, column: str, spec: dict | None) -> str:
    standard = STANDARD_TABLES[table][column]
    if spec is None:
        if column in FALSE_BY_DEFAULT:
            return "false"
        return f"CAST(NULL AS {_SQL_TYPES[standard]})"
    source = f"CAST({quote(spec['from'])} AS VARCHAR)"
    col_type = spec.get("type", standard)
    if col_type == "date":
        if "format" in spec:
            return f"CAST(strptime({source}, {literal(spec['format'])}) AS DATE)"
        return f"CAST({source} AS DATE)"
    if "multiply" in spec:
        # Multiply in DOUBLE, then round to an integer, so 1.5 * 1000 stays 1500.
        scaled = f"(CAST({source} AS DOUBLE) * {float(spec['multiply'])!r})"
        if col_type == "integer":
            return f"CAST(round{scaled} AS BIGINT)"
        return scaled
    return f"CAST({source} AS {_SQL_TYPES[col_type]})"


def repo_path(path: str | Path) -> Path:
    """A relative path starts at the repository root."""
    path = Path(path)
    return path if path.is_absolute() else REPO_ROOT / path


def resolve_raw_dir(plan: dict) -> Path:
    raw_dir = repo_path(plan["raw_dir"])
    if not raw_dir.is_dir():
        raise PlanError(f"raw_dir is not a folder: {raw_dir}")
    return raw_dir.resolve()


def _resolve_output(output_dir, raw_dir: Path, runs_dir: Path) -> Path:
    out = repo_path(output_dir).resolve()
    runs = runs_dir.resolve()
    if out == runs or runs not in out.parents:
        raise PlanError(f"output_dir must be a folder under {runs}, not {out}")
    if out == raw_dir or raw_dir in out.parents or out in raw_dir.parents:
        raise PlanError("output_dir must not overlap the raw data folder")
    return out


def apply_plan(plan_path: str, output_dir: str) -> dict:
    """Apply a cleaning plan; output_dir must be under runs/.

    See apply_plan_in for what it writes.
    """
    return apply_plan_in(plan_path, output_dir, RUNS_DIR)


def apply_plan_in(plan_path: str, output_dir: str, runs_dir: str | Path) -> dict:
    """Apply a cleaning plan (mapping, then fixes) and write the standard tables.

    Writes sales_daily, product, store and calendar as Parquet files in
    output_dir, a copy of the plan as cleaning_plan.yaml, and the raw files the
    plan does not use, unchanged, in output_dir/extras/. Every fix is logged in
    cleaning_log.csv, with the derived columns and the unmapped tables (see
    server/derive.py). output_dir must be under runs/.
    """
    try:
        plan = load_plan(plan_path)
        raw_dir = resolve_raw_dir(plan)
        out = _resolve_output(output_dir, raw_dir, Path(runs_dir))
        for name, file in plan["sources"].items():
            if not (raw_dir / file).is_file():
                raise PlanError(f"sources.{name}: {file} is not in {raw_dir}")
        return _apply(plan, Path(plan_path), raw_dir, out)
    except PlanError as error:
        return {"error": str(error)}
    except duckdb.Error as error:
        return {"error": f"Could not apply the mapping: {error}"}
    except (OSError, UnicodeDecodeError) as error:
        return {"error": f"Could not read or write a file: {error}"}


def _destination(out: Path, *parts: str) -> Path:
    """Return out/parts, refusing a symlink or a path that leaves out."""
    path = out.joinpath(*parts)
    current = out
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise PlanError(f"output path is a symlink: {current}")
    if out not in path.resolve().parents:
        raise PlanError(f"output path leaves output_dir: {path}")
    return path


def mapped_query(connection, plan: dict, raw_dir: Path, table: str) -> str:
    """Return the SQL that maps the raw source of a table to its standard columns.

    A table the plan does not map gives an empty result with the standard columns;
    derive_tables then builds it.
    """
    columns = STANDARD_TABLES[table]
    spec = plan["tables"].get(table)
    if spec is None:
        select = ", ".join(
            f"{_expression(table, c, None)} AS {quote(c)}" for c in columns
        )
        return f"SELECT {select} WHERE false"
    path = str(raw_dir / plan["sources"][spec["source"]])
    options = {"all_varchar": True} if path.lower().endswith(".csv") else {}
    reader = connection.sql(f"SELECT * FROM {read_call(path, **options)}")
    available = reader.columns
    for column, col in spec["columns"].items():
        if col["from"] not in available:
            raise PlanError(
                f"tables.{table}.columns.{column}.from: "
                f"{col['from']!r} is not in {Path(path).name}. "
                f"Columns: {available}"
            )
    select = ", ".join(
        f"{_expression(table, c, spec['columns'].get(c))} AS {quote(c)}"
        for c in columns
    )
    reader.create_view("source_view", replace=True)
    return f"SELECT {select} FROM source_view"


def _apply(plan: dict, plan_path: Path, raw_dir: Path, out: Path) -> dict:
    """Build everything in a staging folder next to out, then move it into out, so
    a failed run leaves out as it was."""
    out = out.resolve()
    final = {
        name: _destination(out, name)
        for name in [*(f"{t}.parquet" for t in STANDARD_TABLES), *_PLAN_FILES]
    }
    extras_dir = _destination(out, "extras")
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
    backup = Path(tempfile.mkdtemp(prefix=f".{out.name}-old-", dir=out.parent))
    try:
        result = _build(plan, plan_path, raw_dir, staging)
        out.mkdir(exist_ok=True)
        _promote(staging, backup, {**final, "extras": extras_dir})
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(backup, ignore_errors=True)
    result["output_dir"] = str(out)
    result["cleaning_log"] = str(final["cleaning_log.csv"])
    return result


def _promote(staging: Path, backup: Path, moves: dict[str, Path]) -> None:
    """Move each staged item to its destination. The old item goes to backup
    first; when any step fails, every change is undone and the error is raised."""
    saved: list[tuple[Path, Path]] = []
    placed: list[Path] = []
    try:
        for name, destination in moves.items():
            if os.path.lexists(destination):
                os.replace(destination, backup / name)
                saved.append((backup / name, destination))
            if (staging / name).exists():
                os.replace(staging / name, destination)
                placed.append(destination)
    except BaseException:
        for destination in reversed(placed):
            if destination.is_dir() and not destination.is_symlink():
                shutil.rmtree(destination, ignore_errors=True)
            else:
                destination.unlink(missing_ok=True)
        for old, destination in reversed(saved):
            os.replace(old, destination)
        raise


def _build(plan: dict, plan_path: Path, raw_dir: Path, out: Path) -> dict:
    """Write the tables, the plan copy, the log and the extras into out."""
    targets = {t: out / f"{t}.parquet" for t in STANDARD_TABLES}
    log_path = out / "cleaning_log.csv"
    connection = duckdb.connect(config={"temp_directory": ""})
    try:
        rows = {}
        for table in STANDARD_TABLES:
            target = targets[table]
            query = mapped_query(connection, plan, raw_dir, table)
            try:
                connection.execute(
                    f"COPY ({query}) TO {literal(str(target))} (FORMAT parquet)"
                ).fetchall()
            except duckdb.ConversionException as error:
                raise PlanError(f"Table {table}: a value does not convert: {error}")
            if table == "sales_daily":
                log = apply_fixes(connection, target, plan)
        log += derive_tables(connection, plan, targets)
        for table, target in targets.items():
            rows[table] = connection.execute(
                f"SELECT count(*) FROM {read_call(target)}"
            ).fetchall()[0][0]
    finally:
        connection.close()
    write_log(log, log_path)

    shutil.copy2(plan_path, out / "cleaning_plan.yaml")
    used = set(plan["sources"][t["source"]] for t in plan["tables"].values())
    extras = []
    for path in sorted(raw_dir.iterdir()):
        if path.is_file() and path.name not in used:
            destination = out / "extras" / path.name
            destination.parent.mkdir(exist_ok=True)
            shutil.copy2(path, destination)
            extras.append(path.name)
    removed = sum(e["rows_affected"] for e in log if e["type"] in REMOVING)
    return {
        "rows": rows,
        "extras": extras,
        "fixes": len(log),
        "rows_removed": removed,
    }
