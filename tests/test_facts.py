import json

import pytest

from server.main import mcp
from server.tools import facts


@pytest.fixture
def raw(tmp_path, monkeypatch):
    (tmp_path / "sales.csv").write_text(
        "store,day,units,item\n"
        "1,2024-01-01,5,a\n"
        "1,2024-01-02,3,a\n"
        "1,2024-01-05,4,a\n"
        "1,2024-01-20,,b\n"
        "2,2024-01-01,7,a\n"
        "2,2024-01-02,1,b\n"
        "2,2024-01-03,2,b\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RAW_DATA_DIR", str(tmp_path))
    return tmp_path


def test_list_tables(raw):
    result = facts.list_tables()
    (table,) = result["tables"]
    assert table["table"] == "sales"
    assert table["row_count"] == 7
    assert [c["name"] for c in table["columns"]] == ["store", "day", "units", "item"]
    json.dumps(result)


def test_profile_table(raw):
    result = facts.profile_table("sales")
    json.dumps(result)
    by_name = {c["column"]: c for c in result["columns"]}
    units = by_name["units"]
    assert units["null_count"] == 1
    assert units["null_share"] == pytest.approx(1 / 7)
    assert units["distinct_count"] == 6
    assert (units["min"], units["max"]) == (1, 7)
    assert by_name["day"]["min"] == "2024-01-01"
    assert by_name["day"]["max"] == "2024-01-20"
    assert "min" not in by_name["item"]
    assert by_name["item"]["top_values"] == [
        {"value": "a", "count": 4},
        {"value": "b", "count": 3},
    ]
    assert len(by_name["store"]["top_values"]) == 2
    assert len(result["sample_rows"]) == 5
    assert result["sample_rows"][0]["item"] == "a"


def test_date_coverage_finds_planted_gaps(raw):
    result = facts.date_coverage("sales", "day", "store")
    json.dumps(result)
    groups = {g["group"]: g for g in result["groups"]}
    one = groups[1]
    assert (one["first_date"], one["last_date"]) == ("2024-01-01", "2024-01-20")
    assert one["missing_dates"] == ["2024-01-03", "2024-01-04"]
    assert one["missing_ranges"] == [
        {"start": "2024-01-06", "end": "2024-01-19", "days": 14}
    ]
    assert one["missing_count"] == 16
    assert groups[2]["missing_dates"] == [] and groups[2]["missing_ranges"] == []


def test_date_coverage_without_group(raw):
    result = facts.date_coverage("sales", "day")
    assert result["first_date"] == "2024-01-01"
    assert result["missing_dates"] == ["2024-01-04"]
    assert result["missing_ranges"] == [
        {"start": "2024-01-06", "end": "2024-01-19", "days": 14}
    ]


def test_run_sql_returns_rows_and_limit(raw):
    result = facts.run_sql("SELECT store, units FROM sales ORDER BY day, store;")
    assert result["columns"] == ["store", "units"]
    assert result["total_rows"] == 7 and result["truncated"] is False
    cut = facts.run_sql("WITH s AS (SELECT * FROM sales) SELECT * FROM s", limit=3)
    assert len(cut["rows"]) == 3
    assert cut["total_rows"] == 7 and cut["truncated"] is True
    json.dumps(cut)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO sales VALUES (9, '2024-01-01', 1, 'z')",
        "CREATE TABLE t AS SELECT 1",
        "COPY sales TO 'out.csv'",
        "COPY (SELECT 1) TO 'out.csv'",
        "ATTACH 'other.db'",
        "SELECT 1; SELECT 2",
        "SELECT 1; DROP VIEW sales",
        "not sql",
    ],
)
def test_run_sql_refuses_everything_but_one_select(raw, sql):
    result = facts.run_sql(sql)
    assert "error" in result and "rows" not in result
    assert not (raw / "out.csv").exists()
    assert facts.list_tables()["tables"][0]["row_count"] == 7


def test_unknown_table_and_column_give_errors(raw):
    assert "Unknown table" in facts.profile_table("nope")["error"]
    assert "Unknown column" in facts.date_coverage("sales", "nope")["error"]
    assert "Unknown column" in facts.date_coverage("sales", "day", "nope")["error"]
    assert "error" in facts.date_coverage("sales", "item")
    assert "error" in facts.run_sql("SELECT * FROM nope")


def test_missing_raw_data_dir(monkeypatch):
    monkeypatch.delenv("RAW_DATA_DIR", raising=False)
    assert "RAW_DATA_DIR" in facts.list_tables()["error"]


def test_tools_are_registered():
    import asyncio

    names = {tool.name for tool in asyncio.run(mcp.list_tools())}
    assert {"list_tables", "profile_table", "date_coverage", "run_sql"} <= names


def test_connection_is_not_in_the_mcp_schema():
    import asyncio

    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    assert tools["list_tables"].inputSchema.get("properties", {}) == {}
    assert tools["profile_table"].inputSchema["required"] == ["table"]
    assert tools["date_coverage"].inputSchema["required"] == ["table", "date_column"]
    assert tools["run_sql"].inputSchema["required"] == ["sql"]


def test_tools_work_through_mcp_calls(raw):
    import asyncio

    def call(name, arguments):
        output = asyncio.run(mcp.call_tool(name, arguments))
        # FastMCP returns (content blocks, structured result) when it has
        # structured output, and only the content blocks otherwise.
        if isinstance(output, tuple):
            return output[1]
        return json.loads(output[0].text)

    assert call("list_tables", {})["tables"][0]["table"] == "sales"
    assert call("profile_table", {"table": "sales"})["row_count"] == 7
    coverage = call("date_coverage", {"table": "sales", "date_column": "day"})
    assert coverage["first_date"] == "2024-01-01"
    assert call("run_sql", {"sql": "SELECT 1 AS x"})["rows"] == [[1]]


@pytest.mark.parametrize(
    "sql",
    ["SELECT 1 AS x -- note", "SELECT 1 AS x; -- note", "SELECT 1 AS x;"],
)
def test_run_sql_accepts_trailing_comments(raw, sql):
    result = facts.run_sql(sql)
    assert result["rows"] == [[1]]
    assert result["total_rows"] == 1
