"""Load and validate a cleaning plan (see docs/cleaning-plan.md)."""

from pathlib import Path

import yaml

# Standard tables: column -> default type. The order is the output column order.
STANDARD_TABLES: dict[str, dict[str, str]] = {
    "sales_daily": {
        "date": "date",
        "store_id": "string",
        "sku_id": "string",
        "units_sold": "double",
        "units_returned": "double",
        "on_promo": "boolean",
        "is_filled_zero": "boolean",
        "stockout_suspect": "boolean",
    },
    "product": {
        "sku_id": "string",
        "category": "string",
        "subcategory": "string",
        "sales_unit": "string",
        "perishable": "boolean",
        "is_added": "boolean",
    },
    "store": {
        "store_id": "string",
        "city": "string",
        "region": "string",
        "store_type": "string",
        "cluster": "string",
        "first_sale_date": "date",
        "last_sale_date": "date",
        "is_added": "boolean",
    },
    "calendar": {
        "date": "date",
        "day_of_week": "integer",
        "is_holiday": "boolean",
        "holiday_name": "string",
        "event_name": "string",
        "all_stores_closed": "boolean",
    },
}
# Key columns must be mapped when a table is present.
KEYS = {
    "sales_daily": ["date", "store_id", "sku_id"],
    "product": ["sku_id"],
    "store": ["store_id"],
    "calendar": ["date"],
}
# Flag columns that are false when the plan does not map them.
FALSE_BY_DEFAULT = {"is_filled_zero", "stockout_suspect", "is_added"}
# Columns that only apply_plan derives: a plan cannot map them.
DERIVED_ONLY = {"is_added"}
TYPES = {"string", "integer", "double", "boolean", "date"}

_TOP = {"version", "dataset", "raw_dir", "sources", "tables", "fixes", "options"}
_COLUMN = {"from", "type", "format", "multiply"}
_OPTIONS = {"fill_missing_days_with_zero"}
# The fix types, each with the extra keys it takes. The list is fixed.
FIX_TYPES: dict[str, set[str]] = {
    "drop_duplicates": {"keys"},
    "recode_key": {"column", "mapping"},
    "split_returns": set(),
    "set_flag": {"flag", "value"},
    "fill_missing_days": set(),
    "fix_date_format": set(),
    "scale_value": {"column", "factor"},
    "drop_rows": set(),
}
_FIX_COMMON = {"id", "type", "where", "reason", "check"}
# is_filled_zero is set only by fill_missing_days.
_FLAGS = ("on_promo", "stockout_suspect")


class PlanError(Exception):
    """The plan is not valid; the message says what to change."""


def _check_keys(where: str, found: dict, allowed: set[str]) -> None:
    unknown = sorted(set(found) - allowed)
    if unknown:
        raise PlanError(f"{where}: unknown keys {unknown}. Allowed: {sorted(allowed)}")


def _mapping(where: str, value) -> dict:
    if not isinstance(value, dict):
        raise PlanError(f"{where} must be a mapping")
    return value


def load_plan(plan_path: str | Path) -> dict:
    """Read a plan file, validate it and return it with defaults filled in."""
    path = Path(plan_path)
    if not path.is_file():
        raise PlanError(f"Plan file not found: {path}")
    try:
        plan = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as error:
        raise PlanError(f"Plan is not valid YAML: {error}") from error
    return validate_plan(plan)


def _text(where: str, fix: dict, key: str) -> str:
    value = fix.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PlanError(f"{where}.{key}: required, a non-empty text")
    return value


def _validate_fix(index: int, fix: dict) -> dict:
    """Check one fix and return it with its defaults filled in."""
    where = f"fixes[{index}]"
    fix_type = fix.get("type")
    if fix_type not in FIX_TYPES:
        raise PlanError(f"{where}.type: use one of {sorted(FIX_TYPES)}")
    _check_keys(where, fix, _FIX_COMMON | FIX_TYPES[fix_type])
    for key in ("id", "reason", "check"):
        _text(where, fix, key)
    if "where" in fix:
        _text(where, fix, "where")
    elif fix_type == "drop_rows":
        raise PlanError(f"{where}.where: drop_rows needs a filter for the rows")
    fix = {**fix}
    if fix_type == "drop_duplicates":
        keys = fix.get("keys", KEYS["sales_daily"])
        if (
            not isinstance(keys, list)
            or not keys
            or not all(k in STANDARD_TABLES["sales_daily"] for k in keys)
        ):
            raise PlanError(f"{where}.keys: a list of sales_daily columns")
        fix["keys"] = keys
    elif fix_type == "recode_key":
        if fix.get("column") not in ("store_id", "sku_id"):
            raise PlanError(f"{where}.column: store_id or sku_id")
        mapping = fix.get("mapping")
        if not isinstance(mapping, dict) or not mapping:
            raise PlanError(f"{where}.mapping: old key -> new key")
        if not all(isinstance(v, str | int) for v in [*mapping, *mapping.values()]):
            raise PlanError(f"{where}.mapping: keys and values are text or numbers")
    elif fix_type == "set_flag":
        if fix.get("flag") not in _FLAGS:
            raise PlanError(f"{where}.flag: use one of {list(_FLAGS)}")
        fix["value"] = fix.get("value", True)
        if not isinstance(fix["value"], bool):
            raise PlanError(f"{where}.value: true or false")
    elif fix_type == "scale_value":
        if fix.get("column") not in ("units_sold", "units_returned"):
            raise PlanError(f"{where}.column: units_sold or units_returned")
        factor = fix.get("factor")
        if isinstance(factor, bool) or not isinstance(factor, int | float):
            raise PlanError(f"{where}.factor: a number")
    return fix


def validate_plan(plan) -> dict:
    plan = _mapping("The plan", plan)
    _check_keys("plan", plan, _TOP)
    if plan.get("version") != 1:
        raise PlanError("plan: version must be 1")
    raw_dir = plan.get("raw_dir")
    if not isinstance(raw_dir, str) or not raw_dir:
        raise PlanError("plan: raw_dir must be the path of the raw data folder")

    sources = _mapping("sources", plan.get("sources"))
    for name, file in sources.items():
        if not isinstance(file, str) or not file or Path(file).name != file:
            raise PlanError(f"sources.{name}: must be a file name in raw_dir")
        if Path(file).suffix.lower() not in (".csv", ".parquet"):
            raise PlanError(f"sources.{name}: {file} must be a .csv or .parquet file")

    tables = _mapping("tables", plan.get("tables"))
    if "sales_daily" not in tables:
        raise PlanError("tables: sales_daily is required")
    for table, spec in tables.items():
        if table not in STANDARD_TABLES:
            raise PlanError(
                f"tables.{table}: unknown table. Use {sorted(STANDARD_TABLES)}"
            )
        spec = _mapping(f"tables.{table}", spec)
        _check_keys(f"tables.{table}", spec, {"source", "columns"})
        if not isinstance(spec.get("source"), str):
            raise PlanError(f"tables.{table}.source: must be a source name")
        if spec["source"] not in sources:
            raise PlanError(
                f"tables.{table}.source: {spec.get('source')!r} is not in sources "
                f"{sorted(sources)}"
            )
        columns = _mapping(f"tables.{table}.columns", spec.get("columns"))
        for column, col in columns.items():
            where = f"tables.{table}.columns.{column}"
            if column not in STANDARD_TABLES[table]:
                raise PlanError(
                    f"{where}: not a column of {table}. "
                    f"Columns: {list(STANDARD_TABLES[table])}"
                )
            if column in DERIVED_ONLY:
                raise PlanError(
                    f"{where}: {column} is always derived by apply_plan; "
                    "remove it from the plan"
                )
            col = _mapping(where, col)
            _check_keys(where, col, _COLUMN)
            if not isinstance(col.get("from"), str) or not col["from"]:
                raise PlanError(f"{where}.from: the source column name is required")
            col_type = col.get("type", STANDARD_TABLES[table][column])
            if not isinstance(col_type, str):
                raise PlanError(f"{where}.type: must be text, one of {sorted(TYPES)}")
            if col_type not in TYPES:
                raise PlanError(f"{where}.type: {col_type!r} is not in {sorted(TYPES)}")
            if "format" in col:
                if col_type != "date" or not isinstance(col["format"], str):
                    raise PlanError(f"{where}.format: only a text format for a date")
            multiply = col.get("multiply")
            if "multiply" in col and (
                isinstance(multiply, bool)
                or not isinstance(multiply, int | float)
                or col_type not in ("integer", "double")
            ):
                raise PlanError(f"{where}.multiply: needs a number and a numeric type")
        missing = [key for key in KEYS[table] if key not in columns]
        if missing:
            raise PlanError(f"tables.{table}.columns: key columns {missing} are needed")

    fixes = plan.get("fixes", [])
    if not isinstance(fixes, list) or not all(isinstance(f, dict) for f in fixes):
        raise PlanError("fixes must be a list of mappings")
    fixes = [_validate_fix(i, fix) for i, fix in enumerate(fixes)]
    ids = [fix["id"] for fix in fixes]
    for fix_id in sorted({i for i in ids if ids.count(i) > 1}):
        raise PlanError(f"fixes: id {fix_id!r} is used twice; ids must be unique")
    options = _mapping("options", plan.get("options", {}))
    _check_keys("options", options, _OPTIONS)
    fill = options.get("fill_missing_days_with_zero", False)
    if not isinstance(fill, bool):
        raise PlanError("options.fill_missing_days_with_zero must be true or false")

    return {**plan, "fixes": fixes, "options": {"fill_missing_days_with_zero": fill}}
