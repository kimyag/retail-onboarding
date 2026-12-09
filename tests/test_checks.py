import asyncio
import json

import pytest

from server.main import mcp
from server.tools import checks


def write(path, name, text):
    (path / name).write_text(text, encoding="utf-8")


@pytest.fixture
def raw(tmp_path, monkeypatch):
    write(
        tmp_path,
        "sales.csv",
        "store,day,units,item\n"
        "1,2024-01-01,5,a\n"
        "1,2024-01-01,5,a\n"
        "1,2024-01-02,-3,a\n"
        "1,2024-01-20,2.5,b\n"
        "2,2024-01-01,7,a\n"
        "2,2024-01-02,-1,z\n"
        "2,2024-01-03,2,b\n",
    )
    write(tmp_path, "items.csv", "item,name\na,Apple\nb,Bread\n")
    write(
        tmp_path,
        "clean.csv",
        "store,day,units,item\n1,2024-01-01,1,a\n1,2024-01-02,2,b\n2,2024-01-01,3,a\n",
    )
    monkeypatch.setenv("RAW_DATA_DIR", str(tmp_path))
    return tmp_path


def rerun_count(raw, sql):
    from server.db import connect_raw

    connection = connect_raw(raw)
    try:
        return len(connection.execute(sql).fetchall())
    finally:
        connection.close()


def check_core(raw, result, count):
    json.dumps(result)
    assert result["finding_count"] == count
    assert len(result["sample_rows"]) == min(count, 20)
    assert rerun_count(raw, result["sql"]) == count


def test_check_duplicates(raw):
    result = checks.check_duplicates("sales", ["store", "day"])
    check_core(raw, result, 1)
    assert result["sample_rows"] == [
        {"store": 1, "day": "2024-01-01", "repeat_count": 2}
    ]
    assert result["extra_rows"] == 1
    check_core(raw, checks.check_duplicates("clean", ["store", "day"]), 0)


def test_find_negative_sales(raw):
    result = checks.find_negative_sales("sales", "units", "store")
    check_core(raw, result, 2)
    assert result["total_rows"] == 7
    assert result["share"] == pytest.approx(2 / 7)
    assert result["group_counts"] == [
        {"group": 1, "negative_rows": 1},
        {"group": 2, "negative_rows": 1},
    ]
    assert "group_counts" not in checks.find_negative_sales("sales", "units")
    clean = checks.find_negative_sales("clean", "units", "store")
    check_core(raw, clean, 0)
    assert clean["group_counts"] == [] and clean["share"] == 0


def test_find_store_gaps(raw):
    result = checks.find_store_gaps("sales", "day", "store", min_gap_days=7)
    check_core(raw, result, 1)
    assert result["sample_rows"] == [
        {
            "store": 1,
            "gap_start": "2024-01-03",
            "gap_end": "2024-01-19",
            "gap_days": 17,
        }
    ]
    assert result["stores_with_gaps"] == 1
    check_core(raw, checks.find_store_gaps("sales", "day", "store", 100), 0)
    check_core(raw, checks.find_store_gaps("clean", "day", "store"), 0)
    assert "error" in checks.find_store_gaps("sales", "day", "store", -1)
    # a zero threshold must not report consecutive days as a gap
    zero = checks.find_store_gaps("sales", "day", "store", 0)
    check_core(raw, zero, 1)
    assert zero["sample_rows"][0]["gap_days"] == 17
    check_core(raw, checks.find_store_gaps("clean", "day", "store", 0), 0)


def test_check_join_coverage(raw):
    result = checks.check_join_coverage("sales", "items", "item")
    check_core(raw, result, 1)
    assert result["sample_rows"] == [{"missing_key": "z", "child_rows": 1}]
    assert result["child_rows_affected"] == 1
    check_core(raw, checks.check_join_coverage("clean", "items", "item"), 0)


def test_check_units(raw):
    result = checks.check_units("sales", "units", "item")
    check_core(raw, result, 1)
    assert result["sample_rows"][0]["units"] == 2.5
    assert result["item_counts"] == [{"item": "b", "fractional_rows": 1}]
    check_core(raw, checks.check_units("clean", "units"), 0)


def test_sample_is_capped_at_twenty(tmp_path, monkeypatch):
    rows = "".join(f"{i},-1\n" for i in range(30))
    write(tmp_path, "t.csv", "id,units\n" + rows)
    monkeypatch.setenv("RAW_DATA_DIR", str(tmp_path))
    result = checks.find_negative_sales("t", "units")
    assert result["finding_count"] == 30 and len(result["sample_rows"]) == 20


def test_errors(raw):
    assert "Unknown table" in checks.check_duplicates("nope", ["a"])["error"]
    assert "Unknown column" in checks.check_duplicates("sales", ["nope"])["error"]
    assert "error" in checks.check_duplicates("sales", [])
    assert (
        "Unknown column" in checks.find_negative_sales("sales", "units", "x")["error"]
    )
    assert "error" in checks.check_units("sales", "item")


def test_checks_are_registered():
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    names = {
        "check_duplicates",
        "find_negative_sales",
        "find_store_gaps",
        "check_join_coverage",
        "check_units",
    }
    assert names <= set(tools)
    assert "connection" not in tools["check_units"].inputSchema["properties"]
