import json
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from langchain_core.messages import AIMessage

from assistant import AssistantError
from assistant.agent.webtools import web_tools
from assistant.conversations.timeline import Timeline
from assistant.subscriptions import _storage
from assistant.subscriptions import catalog as feeds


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

    from assistant.network import outbound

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

    with closing(Timeline(tmp_path)) as main:
        feeds.schedule(tmp_path, True, "00:00", "")
        usage = Model()
        assert not await report(main, usage, {}, False)
        _storage.subscribe(
            tmp_path,
            "x",
            "test",
            "https://example.org",
            {"x": ("news", "https://example.org", "update")},
        )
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
        _storage.subscribe(tmp_path, "y", "B", "url", {})
        _storage.subscribe(
            tmp_path, "x", "A", "url", {"g": ("Title", "https://example.org", "Text")}
        )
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


def test_subscription_storage_legacy_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(_storage, "time", lambda: 1800000000)
    _storage.preferences(tmp_path)
    items = {str(i): (str(i), "link", "中" * 230) for i in range(301)}
    _storage.subscribe(tmp_path, "a", "first", "url", items)
    _storage.change(tmp_path, "a", 0)
    _storage.subscribe(tmp_path, "a", "second", "url2", {"0": ("changed", "", "")})
    rows = _storage.articles(tmp_path, limit=500)
    assert [r["title"] for r in rows] == list(map(str, range(300)))
    assert rows[0]["summary"] == "中" * 220 and rows[0]["source"] == "first"
    assert _storage.pending_feeds(tmp_path) == []
    assert _storage.reserve(tmp_path, "day")
    assert not _storage.reserve(tmp_path, "day")
    _storage.complete(tmp_path, "day", "body", [], [("a", "0", 1800000000)])
    assert _storage.articles(tmp_path)[0]["title"] == "1"
    assert _storage.articles(tmp_path, unread=False)[0]["title"] == "0"
    _storage.change(tmp_path, "a", -1)
    assert _storage.list_feeds(tmp_path) == []


def test_subscription_reservation_race_and_atomic_completion(tmp_path):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor

    _storage.preferences(tmp_path)
    _storage.subscribe(tmp_path, "x", "source", "url", {"g": ("title", "link", "text")})
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(lambda _: _storage.reserve(tmp_path, "day"), range(8))) == 1
    with closing(sqlite3.connect(tmp_path / "subscriptions.sqlite")) as db:
        identity = db.execute("SELECT feed,guid,seen FROM articles").fetchone()
        db.execute(
            "CREATE TRIGGER reject BEFORE UPDATE ON reports BEGIN SELECT RAISE(ABORT,'stop'); END"
        )
        with pytest.raises(sqlite3.IntegrityError):
            _storage.complete(tmp_path, "day", "body", [], [identity])
        assert db.execute("SELECT read FROM articles").fetchone() == (0,)
        assert db.execute("SELECT status FROM reports").fetchone() == ("running",)
    (tmp_path / "subscriptions.sqlite").unlink()
    assert _storage.list_feeds(tmp_path) == []


def test_cutoffs_use_time_after_connection_checkout(tmp_path, monkeypatch):
    now = 1800000000
    monkeypatch.setattr(_storage, "time", lambda: now)
    _storage.preferences(tmp_path)
    _storage.subscribe(tmp_path, "x", "source", "url", {"g": ("item", "", "")})
    connect = _storage._connect

    def delayed(root):
        nonlocal now
        db = connect(root)
        now += 2
        return db

    monkeypatch.setattr(_storage, "_connect", delayed)
    now += 1800
    assert [row["id"] for row in _storage.pending_feeds(tmp_path)] == ["x"]
    now = 1800000000 + 86400
    assert not _storage.articles(tmp_path)


def test_report_selection_and_recheck_use_constant_queries(tmp_path, monkeypatch):
    statements = []
    connect = _storage._connect

    def trace(root):
        db = connect(root)
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(_storage, "_connect", trace)
    prefs = _storage.preferences(tmp_path)
    _storage.subscribe(
        tmp_path, "x", "source", "url", {str(i): ("item", "", "") for i in range(10)}
    )
    statements.clear()
    items, identities = _storage.report_items(tmp_path, unread=True)
    assert len(items) == len(identities) == 10
    assert items == [
        {"n": i, "source": "source", "title": "item", "link": "", "summary": ""}
        for i in range(1, 11)
    ]
    assert _storage.still_current(tmp_path, prefs, list(identities.values()))
    assert len([s for s in statements if s.lstrip().upper().startswith("SELECT")]) == 3


def test_subscription_account_scope_and_error_parameters(tmp_path):
    import sqlite3

    left, right = tmp_path / "left", tmp_path / "right"
    for root in (left, right):
        _storage.preferences(root)
        _storage.subscribe(root, "x", root.name, "url", {"g": (root.name, "", "")})
    assert _storage.articles(left)[0]["title"] == "left"
    assert _storage.articles(right)[0]["title"] == "right"
    with closing(sqlite3.connect(left / "subscriptions.sqlite")) as db:
        db.execute(
            "CREATE TRIGGER reject BEFORE UPDATE ON prefs BEGIN SELECT RAISE(ABORT,'stop'); END"
        )
    with pytest.raises(sqlite3.IntegrityError) as failure:
        _storage.schedule(left, True, "", "synthetic-private-focus")
    assert "synthetic-private-focus" not in str(failure.value)
    assert _storage.preferences(left)["focus"] == ""
    assert _storage.schedule(right, True, "", "science")["focus"] == "science"
