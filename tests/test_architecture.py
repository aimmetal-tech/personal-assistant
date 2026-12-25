"""Public contracts captured on 83d5d9e, independent of package locations."""

import ast
import hashlib
import json
from contextlib import closing
from pathlib import Path

from assistant.agent.webtools import web_tools
from assistant.conversations.timeline import Timeline
from assistant.mcp_server.server import make_server
from web import server

ROOT = Path(__file__).parents[1]


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


async def test_routes_and_tool_schemas(tmp_path):
    app = server.create_app("localhost")
    routes = {r.path: sorted(r.methods) for r in app.routes if hasattr(r, "methods")}
    tools = await make_server(tmp_path / "tools.sqlite", settings={}).list_tools()
    with closing(Timeline(tmp_path)) as t:
        specs = {k: v.args for k, v in web_tools(t, {"TAVILY_DISABLED": True}).items()}
    assert (
        len(routes) == 31
        and fingerprint(routes)
        == "90c3273331d80c3d1ba7a0f087ad99a0cc0969d30ccbfc537caa2e910fa43028"
    )
    assert (
        len(tools) == 9
        and fingerprint({t.name: t.inputSchema for t in tools})
        == "70914218b72e91215025d3ff376f9267703510f562dcc1096b380d99379734a2"
    )
    assert (
        len(specs) == 35
        and fingerprint(specs) == "904f6f52253724ab699e4959fe6d61c3bc373f8abca6b87ccbab4444476b9ec2"
    )


def test_storage_scope():
    for package in ("assistant", "web"):
        for path in (ROOT / package).rglob("*.py"):
            if path == ROOT / "assistant/subscriptions/_storage.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
                if isinstance(node, ast.ImportFrom):
                    assert not (node.module or "").startswith("sqlalchemy"), path
                elif isinstance(node, ast.Import):
                    assert not any(n.name.startswith("sqlalchemy") for n in node.names), path
