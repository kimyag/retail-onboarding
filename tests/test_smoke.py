import asyncio

from server import __version__
from server.main import mcp


def test_ping_is_the_only_registered_tool():
    tools = asyncio.run(mcp.list_tools())
    assert [tool.name for tool in tools] == ["ping"]

    _, result = asyncio.run(mcp.call_tool("ping", {}))
    assert result == {"status": "ok", "version": __version__}
