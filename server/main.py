"""Register and run the MCP server."""

from mcp.server.fastmcp import FastMCP

from server import __version__
from server.tools import facts

mcp = FastMCP("retail-onboarding")


@mcp.tool()
def ping() -> dict[str, str]:
    """Report the server status and version."""
    return {"status": "ok", "version": __version__}


mcp.tool()(facts.list_tables)
mcp.tool()(facts.profile_table)
mcp.tool()(facts.date_coverage)
mcp.tool()(facts.run_sql)


if __name__ == "__main__":
    mcp.run(transport="stdio")
