"""Expose raw data files as DuckDB views."""

from pathlib import Path

import duckdb

# DuckDB readers treat paths as glob patterns.
_GLOB_ESCAPES = str.maketrans({"[": "[[]", "*": "[*]", "?": "[?]"})


def connect_raw(raw_dir: str | Path) -> duckdb.DuckDBPyConnection:
    """Open an in-memory connection with views named after the raw file stems."""
    connection = duckdb.connect(config={"temp_directory": ""})
    readers = {".csv": connection.read_csv, ".parquet": connection.read_parquet}

    try:
        for path in sorted(Path(raw_dir).absolute().iterdir()):
            reader = readers.get(path.suffix.lower())
            if reader is not None and path.is_file():
                reader(str(path).translate(_GLOB_ESCAPES)).create_view(
                    path.stem, replace=False
                )
    except Exception:
        connection.close()
        raise

    return connection
