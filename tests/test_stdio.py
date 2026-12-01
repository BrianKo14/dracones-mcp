"""Launch the real server over stdio, exactly as Claude Code / Codex / Cursor do."""

import os
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

REPO = Path(__file__).resolve().parents[1]


async def test_stdio_roundtrip(tmp_path):
    env = {**os.environ, "DRACONES_DATA_DIR": str(tmp_path)}
    transport = StdioTransport(command=sys.executable, args=["-m", "dracones_mcp.server"], env=env, cwd=str(REPO))
    async with Client(transport) as c:
        tools = {t.name for t in await c.list_tools()}
        assert "find_sources" in tools
        r = await c.call_tool("find_sources", {"topic": "lesswrong", "limit": 1})
        assert "lesswrong" in r.content[0].text.lower()
    assert any(tmp_path.joinpath("logs").glob("*.jsonl"))  # provenance written
