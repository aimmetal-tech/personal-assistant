"""Local MCP transport shared by the CLI, Web, and evaluation runner."""

import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from assistant.database.engine import database_url
from assistant.models.settings import GROUPS, UserSettings, service


def _mcp_env(settings=None) -> dict[str, str]:
    """Pass only per-account embedding/rerank config via subprocess env (never argv or logs)."""
    env = {"PYTHONUTF8": "1", "DATABASE_URL": database_url().render_as_string(hide_password=False)}
    # Propagate essential Windows/POSIX runtime vars for subprocess startup without leaking host secrets.
    for keep in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "HOME", "USERPROFILE"):
        if keep in os.environ:
            env[keep] = os.environ[keep]
    if isinstance(settings, UserSettings):
        env["MCP_ISOLATED_ACCOUNT"] = "1"
    for group in ("EMBEDDING", "RERANK"):
        values = service(group, saved=settings)
        for key in GROUPS[group]:
            val = values.get(key)
            if isinstance(val, str) and val.strip():
                env[key] = val.strip()
    return env


@asynccontextmanager
async def local_tools(profile: Path, *, settings=None):
    client = MultiServerMCPClient(
        {
            "personal": {
                "transport": "stdio",
                "command": sys.executable,
                "args": ["-m", "assistant.mcp_server", str(profile.resolve())],
                "env": _mcp_env(settings),
            }
        }
    )
    async with client.session("personal") as session:
        yield {tool.name: tool for tool in await load_mcp_tools(session, handle_tool_errors=False)}
