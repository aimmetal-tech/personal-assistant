"""Public contracts captured on 83d5d9e, independent of package locations."""

import ast
import asyncio
import hashlib
import json
from contextlib import closing
from pathlib import Path

import httpx

from assistant.agent.webtools import web_tools
from assistant.conversations.timeline import Timeline
from assistant.mcp_server.server import make_server
from web.application import app as server

ROOT = Path(__file__).parents[1]


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


async def test_routes_and_tool_schemas(tmp_path):
    app = server.create_app("localhost")
    expected = json.loads((ROOT / "tests/http_contract.json").read_text(encoding="utf8"))
    schema = app.openapi()["paths"]
    operations = {
        path: sorted(method.upper() for method in methods)
        for path, methods in schema.items()
        if path.startswith("/api/") and path != "/api/auth/me"
    }
    assert operations == {
        path.replace(":int", ""): [m for m in methods if m != "HEAD"]
        for path, methods in expected.items()
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        for path, methods in expected.items():
            if "HEAD" in methods:
                url = path.replace("{trace_id:int}", "1").replace("{fid}", "file")
                assert (await client.head(url)).status_code == 403, path
    tools = await make_server(tmp_path / "tools.sqlite", settings={}).list_tools()
    with closing(Timeline(tmp_path)) as t:
        specs = {k: v.args for k, v in web_tools(t, {"TAVILY_DISABLED": True}).items()}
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
            if (
                path.name in {"do.py", "dao.py", "_storage.py"}
                or path.parent == ROOT / "assistant/database"
            ):
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
                if isinstance(node, ast.ImportFrom):
                    assert not (node.module or "").startswith("sqlalchemy"), path
                elif isinstance(node, ast.Import):
                    assert not any(n.name.startswith("sqlalchemy") for n in node.names), path


async def test_event_queue_is_per_instance_and_resyncs_after_overflow(tmp_path, monkeypatch):
    from web.accounts import account

    monkeypatch.setattr(account, "PROFILE", tmp_path)
    app = server.create_app("localhost")
    other = server.create_app("localhost")
    frames = asyncio.Queue()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "path": "/api/events",
        "method": "GET",
        "headers": [(b"host", b"localhost"), (b"x-assistant", b"web")],
        "query_string": b"",
    }

    async def receive():
        await asyncio.Event().wait()

    async def send(msg):
        if msg["type"] == "http.response.start":
            assert msg["status"] == 200
            assert dict(msg["headers"])[b"content-type"].startswith(b"text/event-stream")
        elif msg["type"] == "http.response.body" and msg.get("body"):
            frames.put_nowait(msg["body"])

    async def event():
        frame = (await asyncio.wait_for(frames.get(), 3)).decode()
        assert frame.startswith("data: ") and frame.endswith("\n\n")
        return json.loads(frame[6:])

    stream = asyncio.create_task(app(scope, receive, send))
    initial = await event()
    assert initial == {
        "type": "sync",
        "history": "*",
        "rows": [
            {"id": "main", "title": "主对话", "pending": False, "activity": None, "titling": False}
        ],
    }
    other.state.events.publish(tmp_path, {"type": "reset"})
    app.state.events.publish(tmp_path, {"type": "phase", "id": "main", "activity": "thinking"})
    assert await event() == {"type": "phase", "id": "main", "activity": "thinking"}
    for i in range(65):
        app.state.events.publish(tmp_path, {"type": "index", "i": i})
    assert await event() == initial
    assert await event() == {"type": "index", "i": 64}
    app.state.events.publish(tmp_path, {"type": "reset"})
    assert await event() == {"type": "reset"}
    await asyncio.wait_for(stream, 3)
    assert frames.empty()
    assert not app.state.events.listeners


def test_feature_dependencies():
    from graphlib import TopologicalSorter
    from importlib.util import resolve_name

    roots = {"assistant": {"__init__.py", "__main__.py"}, "web": {"__init__.py"}}
    graph = TopologicalSorter()
    for package, allowed in roots.items():
        root = ROOT / package
        assert {p.name for p in root.glob("*.py")} == allowed
        for path in root.rglob("*.py"):
            parts = path.relative_to(ROOT).parts
            feature = ".".join(parts[:2]) if len(parts) > 2 else package
            for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
                if isinstance(node, ast.Import):
                    targets = [item.name for item in node.names]
                elif isinstance(node, ast.ImportFrom):
                    parent = ".".join(parts[:-1])
                    module = resolve_name("." * node.level + (node.module or ""), parent)
                    targets = [module + "." + item.name for item in node.names]
                else:
                    continue
                for target in targets:
                    top, _, rest = target.partition(".")
                    if top not in roots:
                        continue
                    assert not (package == "assistant" and top == "web"), (path, target)
                    if feature != "assistant.subscriptions":
                        assert target.split(".")[:3] != [
                            "assistant",
                            "subscriptions",
                            "_storage",
                        ], (path, target)
                    if not rest or target in {"assistant.AssistantError"}:
                        continue
                    dep = rest.split(".")[0]
                    assert (ROOT / top / dep / "__init__.py").exists(), (path, target)
                    dest = f"{top}.{dep}"
                    assert "__main__" not in target.split("."), (path, target)
                    if (
                        len(target.split(".")) > 2
                        and target.split(".")[2] == "do"
                        and dest != feature
                    ):
                        assert path.name == "dao.py", (path, target)
                        graph.add(feature, dest + ".do")
                        continue
                    if dest == feature:
                        continue
                    if feature not in roots:
                        assert dest not in {"assistant.cli", "web.application"}, (path, target)
                        graph.add(feature, dest)
    graph.prepare()


def test_cli_and_web_entrypoints():
    import tomllib
    from importlib import import_module

    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf8"))["project"][
        "scripts"
    ]
    for name in ("web", "web-production", "memory-worker"):
        module, func = scripts[name].split(":")
        assert callable(getattr(import_module(module), func))
    for name in ("assistant", "assistant.mcp_server", "web.accounts"):
        assert (ROOT.joinpath(*name.split(".")) / "__main__.py").is_file()
