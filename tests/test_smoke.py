import asyncio

from server import __version__
from server.main import mcp


def test_expected_tools_are_registered():
    tools = asyncio.run(mcp.list_tools())
    assert [tool.name for tool in tools] == [
        "ping",
        "list_tables",
        "profile_table",
        "date_coverage",
        "run_sql",
        "check_duplicates",
        "find_negative_sales",
        "find_store_gaps",
        "check_join_coverage",
        "check_units",
    ]

    _, result = asyncio.run(mcp.call_tool("ping", {}))
    assert result == {"status": "ok", "version": __version__}
