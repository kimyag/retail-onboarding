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
        "find_stockout_candidates",
        "find_spikes",
    }
    assert names <= set(tools)
    assert "connection" not in tools["check_units"].inputSchema["properties"]


@pytest.fixture
def series(tmp_path, monkeypatch):
    def days(start, n):
        return [f"2024-01-{d:02d}" for d in range(start, start + n)]

    lines = ["store,item,day,units"]
    # steady: sells 5 a day for 20 days
    lines += [f"1,steady,{d},5" for d in days(1, 20)]
    # gap: sells 5 a day, then nothing for days 8..16 (9 days, missing rows)
    lines += [f"1,gap,{d},5" for d in days(1, 7) + days(17, 4)]
    # zero rows rather than missing rows, and a x100 value
    lines += [f"1,zeros,{d},0" for d in days(8, 8)]
    lines += [f"1,zeros,{d},4" for d in days(1, 7) + days(16, 5)]
    # slow seller: 1 unit every 10 days, below min_daily_sales
    lines += ["1,slow,2024-01-01,1", "1,slow,2024-01-30,1"]
    # late launch: first sale on day 25, nothing before
    lines += [f"1,late,{d},5" for d in days(25, 5)]
    # spike
    lines += [f"2,spiky,{d},3" for d in days(1, 6)] + ["2,spiky,2024-01-07,300"]
    write(tmp_path, "daily.csv", "\n".join(lines) + "\n")
    monkeypatch.setenv("RAW_DATA_DIR", str(tmp_path))
    return tmp_path


def stockouts(**kw):
    return checks.find_stockout_candidates(
        "daily", "store", "item", "day", "units", **kw
    )


def test_find_stockout_candidates(series):
    result = stockouts()
    check_core(series, result, 2)
    by_item = {r["item"]: r for r in result["sample_rows"]}
    assert set(by_item) == {"gap", "zeros"}
    assert by_item["gap"]["run_start"] == "2024-01-08"
    assert by_item["gap"]["run_end"] == "2024-01-16"
    assert by_item["gap"]["zero_days"] == 9
    assert by_item["gap"]["normal_daily_sales"] == pytest.approx(55 / 20)
    assert by_item["zeros"]["zero_days"] == 8
    assert result["pairs_with_runs"] == 2


def test_stockout_ignores_steady_slow_and_late_items(series):
    result = stockouts(min_zero_days=3)
    items = {r["item"] for r in result["sample_rows"]}
    assert items == {"gap", "zeros"}
    assert not items & {"steady", "slow", "late"}
    low = stockouts(min_daily_sales=0.0)
    assert "slow" in {r["item"] for r in low["sample_rows"]}
    assert "late" not in {r["item"] for r in low["sample_rows"]}
    check_core(series, stockouts(min_zero_days=100), 0)
    assert "error" in stockouts(min_zero_days=-1)
    assert "error" in stockouts(min_daily_sales=-1)


def test_find_spikes(series):
    result = checks.find_spikes("daily", ["store", "item"], "units")
    check_core(series, result, 1)
    row = result["sample_rows"][0]
    assert row["item"] == "spiky" and row["units"] == 300
    assert row["group_median"] == 3 and row["times_median"] == 100
    check_core(series, checks.find_spikes("daily", ["item"], "units", 1000), 0)
    assert "error" in checks.find_spikes("daily", [], "units")
    assert "error" in checks.find_spikes("daily", ["item"], "units", 0)
