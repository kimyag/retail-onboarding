"""Register and run the MCP server."""

from mcp.server.fastmcp import FastMCP

from server import __version__
from server.tools import actions, checks, facts, validate

mcp = FastMCP("retail-onboarding")


@mcp.tool()
def ping() -> dict[str, str]:
    """Report the server status and version."""
    return {"status": "ok", "version": __version__}


mcp.tool()(facts.list_tables)
mcp.tool()(facts.profile_table)
mcp.tool()(facts.date_coverage)
mcp.tool()(facts.run_sql)
mcp.tool()(checks.check_duplicates)
mcp.tool()(checks.find_negative_sales)
mcp.tool()(checks.find_store_gaps)
mcp.tool()(checks.find_stockout_candidates)
mcp.tool()(checks.find_spikes)
mcp.tool()(checks.check_join_coverage)
mcp.tool()(checks.check_units)
mcp.tool()(actions.apply_plan)
mcp.tool()(validate.validate_clean)


if __name__ == "__main__":
    mcp.run(transport="stdio")
