"""Expose raw data files as DuckDB views."""

from pathlib import Path

import duckdb

# DuckDB readers treat paths as glob patterns.
_GLOB_ESCAPES = str.maketrans({"[": "[[]", "*": "[*]", "?": "[?]"})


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
    readers = {".csv": connection.read_csv, ".parquet": connection.read_parquet}

    try:
        for path in paths:
            readers[path.suffix.lower()](
                str(path).translate(_GLOB_ESCAPES)
            ).create_view(path.stem, replace=False)
    except Exception:
        connection.close()
        raise

    return connection
