"""Register and run the MCP server."""

from mcp.server.fastmcp import FastMCP

from server import __version__

mcp = FastMCP("retail-onboarding")


@mcp.tool()
def ping() -> dict[str, str]:
    """Report the server status and version."""
    return {"status": "ok", "version": __version__}


if __name__ == "__main__":
    mcp.run(transport="stdio")
