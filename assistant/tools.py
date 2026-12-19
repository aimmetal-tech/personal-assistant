"""Local MCP transport shared by the CLI and evaluation runner."""

import sys
from contextlib import asynccontextmanager
from pathlib import Path

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools


@asynccontextmanager
async def local_tools(database: Path):
    client = MultiServerMCPClient(
        {
            "personal": {
                "transport": "stdio",
                "command": sys.executable,
                "args": ["-m", "assistant.mcp_server", str(database.resolve())],
                "env": {"PYTHONUTF8": "1"},
            }
        }
    )
    async with client.session("personal") as session:
        yield {tool.name: tool for tool in await load_mcp_tools(session, handle_tool_errors=False)}
