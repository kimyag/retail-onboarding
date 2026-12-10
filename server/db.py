"""Expose raw data files as DuckDB views."""

from pathlib import Path

import duckdb

# DuckDB readers treat paths as glob patterns.
_GLOB_ESCAPES = str.maketrans({"[": "[[]", "*": "[*]", "?": "[?]"})


def quote(name: str) -> str:
    """Return name as a quoted SQL identifier."""
    return '"' + name.replace('"', '""') + '"'


def literal(text: str) -> str:
    """Return text as a quoted SQL string."""
    return "'" + text.replace("'", "''") + "'"


def read_call(path: str | Path, **options) -> str:
    """Return the SQL that reads a .csv or .parquet file: a reader call with the
    path escaped (no glob characters, quotes doubled) and the options such as
    all_varchar=True. Every reader of a file builds its SQL with this."""
    reader = "read_csv" if str(path).lower().endswith(".csv") else "read_parquet"
    escaped = literal(str(path).translate(_GLOB_ESCAPES))
    extra = "".join(
        f", {k} = {str(v).lower() if isinstance(v, bool) else repr(v)}"
        for k, v in options.items()
    )
    return f"{reader}({escaped}{extra})"


def connect_raw(raw_dir: str | Path) -> duckdb.DuckDBPyConnection:
    """Open an in-memory connection with views named after the raw file stems.

    Raises ValueError, before any view is created, when two files share a stem
    ignoring case, because DuckDB view names ignore case.
    """
    paths = [
        path
        for path in sorted(Path(raw_dir).absolute().iterdir())
        if path.suffix.lower() in (".csv", ".parquet") and path.is_file()
    ]

    seen: dict[str, Path] = {}
    for path in paths:
        view_name = path.stem.lower()
        if view_name in seen:
            raise ValueError(
                f"{seen[view_name].name} and {path.name} both map to the view "
                f"name {view_name!r}; rename or remove one of them"
            )
        seen[view_name] = path

    connection = duckdb.connect(config={"temp_directory": ""})
    try:
        for path in paths:
            connection.sql(f"SELECT * FROM {read_call(path)}").create_view(
                path.stem, replace=False
            )
    except Exception:
        connection.close()
        raise

    return connection
