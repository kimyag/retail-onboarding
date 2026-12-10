import asyncio

from server import __version__
from server.main import mcp


def test_ping_is_registered_and_returns_ok():
    tools = asyncio.run(mcp.list_tools())
    assert "ping" in [tool.name for tool in tools]

    _, result = asyncio.run(mcp.call_tool("ping", {}))
    assert result == {"status": "ok", "version": __version__}
