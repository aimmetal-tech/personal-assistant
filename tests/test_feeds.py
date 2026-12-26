import json
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import event, select, update
from sqlalchemy.exc import DBAPIError, OperationalError

from assistant import AssistantError
from assistant.checkpoints.do import WebTurnDO
from assistant.database.engine import async_engine, database_url, sync_engine
from assistant.database.session import session
from assistant.subscriptions import catalog as feeds
from assistant.subscriptions import dao
from assistant.subscriptions.do import ArticleDO, ReportDO


def test_activity(tmp_path):
    from assistant.conversations.timeline import Timeline

    now = datetime(2026, 12, 21, 8, tzinfo=feeds.TZ)
    with closing(Timeline(tmp_path)) as t:
        assert feeds.recommend(t, now)["time"] == "12:00"
        for i in [3, 4, 5, 6, 7, 10, 11, 12, 13, 14]:
            d = (now - timedelta(days=i)).replace(hour=20 if i < 8 else 9)
            with session(tmp_path) as db:
                db.add(
                    WebTurnDO(
                        seq=i,
                        source=str(i),
                        day="today",
                        request="hi",
                        status="done",
                        updated=0,
                        sent_at=d.timestamp(),
                    )
                )
        assert feeds.recommend(t, now)["time"] == "20:00"


async def test_feed_tools(tmp_path, monkeypatch):
    from assistant.agent.webtools import web_tools
    from assistant.conversations.timeline import Timeline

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
    from assistant.conversations.timeline import Timeline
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
        dao.run(
            tmp_path,
            dao.subscribe,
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

    from assistant.agent.webtools import web_tools
    from assistant.conversations.timeline import Timeline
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

    from assistant.conversations.timeline import Timeline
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
            with session(tmp_path) as other:
                assert other.scalar(select(ReportDO.status)) == "running"
                if change in ("pause", "cancel"):
                    feeds.change(tmp_path, "x", 0 if change == "pause" else -1)
                elif change == "replace":
                    other.execute(update(ArticleDO).values(seen=ArticleDO.seen + 1))
                elif change == "focus":
                    feeds.schedule(tmp_path, True, "00:00", "new")
                elif change == "schedule":
                    feeds.schedule(tmp_path, True, "07:00", "")
                elif change == "other":
                    feeds.change(tmp_path, "y", 0)
                elif change == "read":
                    other.execute(update(ArticleDO).values(read=1))
                elif change == "failure":
                    raise AssistantError("failed")
                elif change == "cancel_task":
                    raise asyncio.CancelledError
            return AIMessage('[{"n":1,"summary":"摘要"}]')

    with closing(Timeline(tmp_path)) as t:
        feeds.schedule(tmp_path, True, "00:00", "")
        dao.run(tmp_path, dao.subscribe, "y", "B", "url", {})
        dao.run(
            tmp_path,
            dao.subscribe,
            "x",
            "A",
            "url",
            {"g": ("Title", "https://example.org", "Text")},
        )
        task = report(t, Model(), {}, manual=change == "manual")
        if change in ("failure", "cancel_task"):
            with pytest.raises(AssistantError if change == "failure" else asyncio.CancelledError):
                await task
        else:
            assert await task is publish
        with session(tmp_path) as db:
            key, status = db.execute(select(ReportDO.day, ReportDO.status)).one()
            read = db.scalars(select(ArticleDO.read)).all()
        assert (len(key) == 32) == (change == "manual")
        assert status == ("done" if publish else "failed")
        assert len(t.history()["turns"]) == int(publish)
        assert read == ([] if change == "cancel" else [int(publish and change != "manual")])


async def test_final_check_and_publication_do_not_yield(tmp_path, monkeypatch):
    import asyncio

    from assistant.conversations.timeline import Timeline
    from assistant.subscriptions.delivery import report

    class Model:
        calls = ()

        async def ask(self, *args):
            return AIMessage('[{"n":1,"summary":"摘要"}]')

    feeds.schedule(tmp_path, True, "00:00", "")
    dao.run(
        tmp_path, dao.subscribe, "x", "A", "url", {"g": ("Title", "https://example.org", "Text")}
    )
    order = []
    check = dao.still_current

    def cancel():
        feeds.change(tmp_path, "x", -1)
        order.append("cancel")

    def checked(*args):
        assert check(*args)
        asyncio.get_running_loop().call_soon(cancel)
        return True

    with closing(Timeline(tmp_path)) as timeline:
        publish = timeline.add_exchange

        def published(*args, **kwargs):
            order.append("publish")
            return publish(*args, **kwargs)

        monkeypatch.setattr(dao, "still_current", checked)
        monkeypatch.setattr(timeline, "add_exchange", published)
        assert await report(timeline, Model(), {}, main_lock=asyncio.Lock())
        assert order == ["publish", "cancel"]


async def test_subscribe_opens_store_before_fetch(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    def unavailable(_):
        raise OperationalError(None, None, Exception("offline"))

    monkeypatch.setattr(dao, "async_session", unavailable)
    fetch = AsyncMock(return_value=("Title", {}))
    monkeypatch.setattr(feeds, "fetch", fetch)
    with pytest.raises(OperationalError):
        await feeds.subscribe(tmp_path, "hn")
    fetch.assert_not_awaited()


async def test_async_storage_roundtrip(tmp_path, monkeypatch, request):
    engine = async_engine(database_url()).sync_engine
    connections = set()

    def checkout(connection, *_):
        connections.add(connection)

    def checkin(connection, *_):
        connections.remove(connection)

    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)
    request.addfinalizer(lambda: event.remove(engine, "checkout", checkout))
    request.addfinalizer(lambda: event.remove(engine, "checkin", checkin))

    async def fetch(url):
        assert not connections
        return "News", {"g": ("Title", "link", "summary")}

    monkeypatch.setattr(feeds, "fetch", fetch)
    await feeds.subscribe(tmp_path, "hn")
    prefs = await dao.run_async(tmp_path, dao.preferences)
    items, identities = await dao.run_async(tmp_path, dao.report_items, unread=True)
    assert items[0]["title"] == "Title"
    chosen = list(identities.values())
    assert await dao.run_async(tmp_path, dao.still_current, prefs, chosen)
    assert await dao.run_async(tmp_path, dao.reserve, "day")
    await dao.run_async(tmp_path, dao.complete, "day", "ok", [], chosen)

    class Model:
        calls = ()

        async def ask(self, stage, messages):
            assert stage == "subscriptions"
            assert not connections
            return AIMessage('["hn","langgraph"]')

    selected = await feeds.select_sources(tmp_path, {"goals": "coding"}, Model())
    assert len(selected) == 2
    assert not connections
    assert not feeds.articles(tmp_path)
    feed_id = feeds.list_feeds(tmp_path)[0]["id"]
    feeds.change(tmp_path, feed_id, -1)
    await dao.run_async(tmp_path, dao.refresh, feed_id, {"new": ("stale", "", "")})
    with session(tmp_path) as db:
        assert db.scalar(select(ArticleDO)) is None


async def test_subscription_connections_close_before_external_wait(tmp_path, monkeypatch):
    from assistant.conversations.timeline import Timeline
    from assistant.database.base import current_owner
    from assistant.subscriptions import delivery

    def assert_closed():
        assert current_owner.get(None) is None

    async def fetch(url):
        assert_closed()
        return "News", {"g": ("Title", "https://example.org", "Text")}

    class Model:
        calls = ()

        async def ask(self, *_):
            assert_closed()
            return AIMessage('[{"n":1,"summary":"摘要"}]')

    monkeypatch.setattr(feeds, "fetch", fetch)
    await feeds.subscribe(tmp_path, "hn")
    with closing(Timeline(tmp_path)) as timeline:
        assert await delivery.report(timeline, Model(), {}, manual=True)
    assert_closed()


def test_subscription_sql_stays_in_dao():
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
            if path == root / "assistant/subscriptions/dao.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    assert not sql.search(node.value), (path, node.lineno)
                    assert node.value != "subscriptions.sqlite", (path, node.lineno)


def test_subscription_storage_legacy_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(dao, "time", lambda: 1800000000)
    dao.run(tmp_path, dao.preferences)
    items = {str(i): (str(i), "link", "中" * 230) for i in range(301)}
    dao.run(tmp_path, dao.subscribe, "a", "first", "url", items)
    dao.run(tmp_path, dao.change, "a", 0)
    dao.run(tmp_path, dao.subscribe, "a", "second", "url2", {"0": ("changed", "", "")})
    rows = dao.run(tmp_path, dao.articles, limit=500)
    assert [r["title"] for r in rows] == list(map(str, range(300)))
    assert rows[0]["summary"] == "中" * 220 and rows[0]["source"] == "first"
    assert dao.run(tmp_path, dao.pending_feeds) == []
    assert dao.run(tmp_path, dao.reserve, "day")
    assert not dao.run(tmp_path, dao.reserve, "day")
    dao.run(tmp_path, dao.complete, "day", "body", [], [("a", "0", 1800000000)])
    assert dao.run(tmp_path, dao.articles)[0]["title"] == "1"
    assert dao.run(tmp_path, dao.articles, unread=False)[0]["title"] == "0"
    dao.run(tmp_path, dao.change, "a", -1)
    assert dao.run(tmp_path, dao.list_feeds) == []


def test_subscription_reservation_race_and_atomic_completion(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    dao.run(tmp_path, dao.preferences)
    dao.run(tmp_path, dao.subscribe, "x", "source", "url", {"g": ("title", "link", "text")})
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(lambda _: dao.run(tmp_path, dao.reserve, "day"), range(8))) == 1
    with session(tmp_path) as db:
        identity = db.execute(select(ArticleDO.feed, ArticleDO.guid, ArticleDO.seen)).one()
    with pytest.raises(TypeError):
        dao.run(tmp_path, dao.complete, "day", "body", [object()], [identity])
    with session(tmp_path) as db:
        assert db.scalar(select(ArticleDO.read)) == 0
        assert db.scalar(select(ReportDO.status)) == "running"


def test_cutoffs_use_time_after_connection_checkout(tmp_path, monkeypatch):
    now = 1800000000
    monkeypatch.setattr(dao, "time", lambda: now)
    dao.run(tmp_path, dao.preferences)
    dao.run(tmp_path, dao.subscribe, "x", "source", "url", {"g": ("item", "", "")})
    connect = dao.session

    from contextlib import contextmanager

    @contextmanager
    def delayed(root):
        nonlocal now
        with connect(root) as db:
            now += 2
            yield db

    monkeypatch.setattr(dao, "session", delayed)
    now += 1800
    assert [row["id"] for row in dao.run(tmp_path, dao.pending_feeds)] == ["x"]
    now = 1800000000 + 86400
    assert not dao.run(tmp_path, dao.articles)


def test_report_selection_and_recheck_use_constant_queries(tmp_path, request):
    statements = []
    engine = sync_engine(database_url())

    def trace(conn, cursor, statement, *args):
        if statement.startswith("SELECT") and "set_config" not in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", trace)
    request.addfinalizer(lambda: event.remove(engine, "before_cursor_execute", trace))
    prefs = dao.run(tmp_path, dao.preferences)
    dao.run(
        tmp_path, dao.subscribe, "x", "source", "url", {str(i): ("item", "", "") for i in range(10)}
    )
    statements.clear()
    items, identities = dao.run(tmp_path, dao.report_items, unread=True)
    assert len(items) == len(identities) == 10
    assert items == [
        {"n": i, "source": "source", "title": "item", "link": "", "summary": ""}
        for i in range(1, 11)
    ]
    assert dao.run(tmp_path, dao.still_current, prefs, list(identities.values()))
    assert len(statements) == 3


def test_subscription_account_scope_and_error_parameters(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    for root in (left, right):
        dao.run(root, dao.preferences)
        dao.run(root, dao.subscribe, "x", root.name, "url", {"g": (root.name, "", "")})
    assert dao.run(left, dao.articles)[0]["title"] == "left"
    assert dao.run(right, dao.articles)[0]["title"] == "right"
    with pytest.raises(DBAPIError) as failure:
        dao.run(left, dao.schedule, 2**70, "", "synthetic-private-focus")
    assert "synthetic-private-focus" not in str(failure.value)
    assert dao.run(left, dao.preferences)["focus"] == ""
    assert dao.run(right, dao.schedule, True, "", "science")["focus"] == "science"
