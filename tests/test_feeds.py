import json
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from langchain_core.messages import AIMessage

from assistant import AssistantError
from assistant.subscriptions import _storage
from assistant.subscriptions import catalog as feeds
from assistant.timeline import Timeline
from assistant.webtools import web_tools


def test_activity(tmp_path):
    now = datetime(2026, 12, 21, 8, tzinfo=feeds.TZ)
    with closing(Timeline(tmp_path)) as t, t.db:
        assert feeds.recommend(t, now)["time"] == "12:00"
        for i in [3, 4, 5, 6, 7, 10, 11, 12, 13, 14]:
            d = (now - timedelta(days=i)).replace(hour=20 if i < 8 else 9)
            t.db.execute(
                "INSERT INTO web_turns(source,day,request,status,updated,sent_at) VALUES(?,?,?,'done',0,?)",
                (str(i), "today", "hi", d.timestamp()),
            )
        assert feeds.recommend(t, now)["time"] == "20:00"


async def test_feed_tools(tmp_path, monkeypatch):
    async def fetch(url):
        return feeds.parse(
            b"<rss><channel><title>news</title><item><title>test</title><link>https://example.com/a</link></item></channel></rss>",
            url,
        )

    monkeypatch.setattr(feeds, "fetch", fetch)
    with closing(Timeline(tmp_path)) as t:
        tools = web_tools(t, {})
        for _ in range(2):
            row = json.loads(await tools["rss_subscribe"].ainvoke({"source": "hn"}))
        assert len(feeds.articles(tmp_path)) == 1
        feeds.change(tmp_path, row["id"], -1)

        class Model:
            calls = ()

            async def ask(self, *args):
                return AIMessage('["hn","langgraph"]')

        await feeds.select_sources(tmp_path, {"goals": "coding"}, Model())
        assert [r["title"] for r in feeds.list_feeds(tmp_path)] == ["LangGraph Releases"]
        assert not feeds.articles(tmp_path)
        with pytest.raises(AssistantError):
            feeds.schedule(tmp_path, True, "25:00", "")


def test_atom():
    _, items = feeds.parse(
        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>1</id><link href="https://example.com/post"/></entry></feed>',
        "https://example.com",
    )
    assert len(items) == 1
    with pytest.raises(AssistantError):
        feeds.parse(b"<html/>", "https://example.com")


async def test_feed_query(monkeypatch):
    import httpx

    from assistant import outbound

    async def resolve(url):
        assert not url.query
        return "1.1.1.1"

    async def send(self, request):
        assert request.url.query == b"feed=rss2"
        assert request.url.host == "1.1.1.1"
        return httpx.Response(200, content=b"<rss><channel/></rss>")

    monkeypatch.setattr(outbound, "resolve", resolve)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    assert await feeds.fetch("https://example.org/?feed=rss2") == ("", {})


async def test_digest_is_single_and_not_a_greeting(tmp_path):
    from assistant.subscriptions.delivery import report

    class Model:
        def __init__(self):
            self.calls = []

        async def ask(self, stage, messages):
            self.calls.append(stage)
            return AIMessage('[{"n":1,"summary":"新版本修复了问题"}]')

    with closing(Timeline(tmp_path)) as main, closing(_storage.database(tmp_path)) as db:
        feeds.schedule(tmp_path, True, "00:00", "")
        usage = Model()
        assert not await report(main, usage, {}, False)
        with db:
            db.execute(
                "INSERT INTO feeds(id,title,url,enabled) VALUES('x','test','https://example.org',1)"
            )
            _storage.record(db, "x", {"x": ("news", "https://example.org", "update")})
        assert await report(main, usage, {}, False)
        assert not await report(main, usage, {}, False)
        assert usage.calls == ["digest"]
        assert not main.opening()
        assert main.history()["turns"][0]["kind"] == "digest"
        assert not feeds.articles(tmp_path)
        main.restore("刚才那条", "2026-12-23")
        card = main.restore("展开第二条", "2026-12-23")["messages"][-1].text
        assert "news" in card and "新版本" not in card
        assert "新版本" in main.history()["turns"][0]["reply"]


async def test_no_unrequested_model_selection(tmp_path, monkeypatch):
    from langchain_core.tools import ToolException

    from assistant.subscriptions import delivery as digests

    class Blocked:
        def __init__(self, model):
            self.calls = []

        async def ask(self, *args):
            pytest.fail("unexpected model call")

    monkeypatch.setattr(digests, "Usage", Blocked)
    monkeypatch.setattr(digests, "chat_model", lambda **kw: None)
    with closing(Timeline(tmp_path)) as main:
        feeds.schedule(tmp_path, False, "", "")
        with pytest.raises(ToolException, match="请先"):
            await web_tools(main, {})["time_schedule"].ainvoke({"enabled": True})
        assert not await digests.process(
            tmp_path, {"WEB_PROFILE": {"fields": {"goals": "test"}}}, {}, True, lambda stage: None
        )


@pytest.mark.parametrize(
    "change, publish",
    [
        ("none", True),
        ("pause", False),
        ("cancel", False),
        ("replace", False),
        ("focus", False),
        ("schedule", False),
        ("other", True),
        ("read", True),
        ("manual", True),
        ("failure", False),
        ("cancel_task", False),
    ],
)
async def test_publication_rechecks_after_model(tmp_path, change, publish):
    import asyncio

    from assistant.subscriptions.delivery import report

    class Model:
        calls = ()

        async def ask(self, stage, messages):
            assert stage == "digest"
            assert list(json.loads(messages[-1].text)[2][0]) == [
                "n",
                "source",
                "title",
                "link",
                "summary",
            ]
            with closing(_storage.database(tmp_path)) as other, other:
                assert other.execute("SELECT status FROM reports").fetchone()[0] == "running"
                if change in ("pause", "cancel"):
                    feeds.change(tmp_path, "x", 0 if change == "pause" else -1)
                elif change == "replace":
                    other.execute("UPDATE articles SET seen=seen+1")
                elif change == "focus":
                    feeds.schedule(tmp_path, True, "00:00", "new")
                elif change == "schedule":
                    feeds.schedule(tmp_path, True, "07:00", "")
                elif change == "other":
                    feeds.change(tmp_path, "y", 0)
                elif change == "read":
                    other.execute("UPDATE articles SET read=1")
                elif change == "failure":
                    raise AssistantError("failed")
                elif change == "cancel_task":
                    raise asyncio.CancelledError
            return AIMessage('[{"n":1,"summary":"摘要"}]')

    with closing(Timeline(tmp_path)) as t, closing(_storage.database(tmp_path)) as db:
        feeds.schedule(tmp_path, True, "00:00", "")
        with db:
            db.execute("INSERT INTO feeds(id,title,enabled) VALUES('x','A',1),('y','B',1)")
            _storage.record(db, "x", {"g": ("Title", "https://example.org", "Text")})
        task = report(t, Model(), {}, manual=change == "manual")
        if change in ("failure", "cancel_task"):
            with pytest.raises(AssistantError if change == "failure" else asyncio.CancelledError):
                await task
        else:
            assert await task is publish
        key, status = db.execute("SELECT day,status FROM reports").fetchone()
        assert (len(key) == 32) == (change == "manual")
        assert status == ("done" if publish else "failed")
        assert len(t.history()["turns"]) == int(publish)
        assert [r[0] for r in db.execute("SELECT read FROM articles")] == (
            [] if change == "cancel" else [int(publish and change != "manual")]
        )


async def test_subscribe_opens_store_before_fetch(tmp_path, monkeypatch):
    import sqlite3
    from unittest.mock import AsyncMock

    (tmp_path / "subscriptions.sqlite").mkdir()
    fetch = AsyncMock(return_value=("Title", {}))
    monkeypatch.setattr(feeds, "fetch", fetch)
    with pytest.raises(sqlite3.OperationalError):
        await feeds.subscribe(tmp_path, "hn")
    fetch.assert_not_awaited()


async def test_subscription_connections_close_before_external_wait(tmp_path, monkeypatch):
    import sqlite3

    from assistant.subscriptions import delivery

    connect = _storage._connect
    opened = []

    def track(root):
        db = connect(root)
        opened.append(db)
        return db

    def assert_closed():
        assert opened
        for db in opened:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                db.execute("SELECT 1")

    async def fetch(url):
        assert_closed()
        return "News", {"g": ("Title", "https://example.org", "Text")}

    class Model:
        calls = ()

        async def ask(self, *_):
            assert_closed()
            return AIMessage('[{"n":1,"summary":"摘要"}]')

    monkeypatch.setattr(_storage, "_connect", track)
    monkeypatch.setattr(feeds, "fetch", fetch)
    await feeds.subscribe(tmp_path, "hn")
    with closing(Timeline(tmp_path)) as timeline:
        assert await delivery.report(timeline, Model(), {}, manual=True)
    assert_closed()


def test_subscription_sql_stays_in_storage():
    import ast
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    sql = re.compile(
        r"\b(?:FROM|INTO|UPDATE|JOIN|TABLE(?: IF NOT EXISTS)?)\s+(?:feeds|articles|prefs|reports)\b",
        re.IGNORECASE,
    )
    for folder in ("assistant", "web"):
        for path in (root / folder).rglob("*.py"):
            if path == root / "assistant/subscriptions/_storage.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    assert not sql.search(node.value), (path, node.lineno)
                    assert node.value != "subscriptions.sqlite", (path, node.lineno)
