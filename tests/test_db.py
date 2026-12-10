from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from server.db import connect_raw


def test_csv_is_queryable_without_changing_raw_files(tmp_path: Path):
    sales = tmp_path / "daily sales.csv"
    sales.write_text("sku,units\n1,2\n3,4\n", encoding="utf-8")
    notes = tmp_path / "notes.txt"
    notes.write_text("source file notes\n", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    with connect_raw(tmp_path) as connection:
        assert connection.execute("SHOW TABLES").fetchall() == [("daily sales",)]
        assert connection.execute(
            "SELECT table_type FROM information_schema.tables WHERE table_name = ?",
            ["daily sales"],
        ).fetchone() == ("VIEW",)
        assert connection.execute(
            'SELECT sku, units FROM "daily sales" ORDER BY sku'
        ).fetchall() == [(1, 2), (3, 4)]

    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_parquet_is_queryable(tmp_path: Path):
    pq.write_table(pa.table({"sku": [7], "units": [8]}), tmp_path / "sales.parquet")

    with connect_raw(tmp_path) as connection:
        assert connection.execute("SELECT sku, units FROM sales").fetchall() == [(7, 8)]


def test_filename_with_glob_characters_reads_only_that_file(tmp_path: Path):
    (tmp_path / "sales[1].csv").write_text("sku,units\n1,2\n", encoding="utf-8")
    (tmp_path / "sales1.csv").write_text("sku,units\n3,4\n", encoding="utf-8")

    with connect_raw(tmp_path) as connection:
        assert connection.execute('SELECT sku, units FROM "sales[1]"').fetchall() == [
            (1, 2)
        ]


def test_empty_folder_has_no_views(tmp_path: Path):
    with connect_raw(tmp_path) as connection:
        assert connection.execute("SHOW TABLES").fetchall() == []


def test_csv_and_parquet_with_same_name_raise(tmp_path: Path):
    (tmp_path / "sales.csv").write_text("sku,units\n1,2\n", encoding="utf-8")
    pq.write_table(pa.table({"sku": [7], "units": [8]}), tmp_path / "sales.parquet")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    with pytest.raises(ValueError, match=r"sales\.csv.*sales\.parquet.*'sales'"):
        connect_raw(tmp_path)

    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_names_differing_only_in_case_raise(tmp_path: Path):
    (tmp_path / "Sales.csv").write_text("sku,units\n1,2\n", encoding="utf-8")
    pq.write_table(pa.table({"sku": [7], "units": [8]}), tmp_path / "sales.parquet")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    with pytest.raises(ValueError, match=r"Sales\.csv.*sales\.parquet.*'sales'"):
        connect_raw(tmp_path)

    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_read_call_escapes_glob_characters_and_quotes(tmp_path):
    from server.db import read_call

    folder = tmp_path / "a[1]'s"
    folder.mkdir()
    (tmp_path / "a1s").mkdir()
    (folder / "t.csv").write_text("x\n1\n")
    (tmp_path / "a1s" / "t.csv").write_text("x\n1\n2\n")
    connection = duckdb.connect()
    assert connection.execute(
        f"SELECT * FROM {read_call(folder / 't.csv')}"
    ).fetchall() == [(1,)]
    sql = read_call(folder / "t.csv", all_varchar=True)
    assert "all_varchar = true" in sql
    assert connection.execute(f"SELECT * FROM {sql}").fetchall() == [("1",)]
