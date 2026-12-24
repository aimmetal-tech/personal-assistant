import json
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from langchain_core.messages import AIMessage

from assistant import AssistantError, feeds
from assistant.timeline import Timeline
from assistant.webtools import web_tools


def test_activity(tmp_path):
    now = datetime(2026, 12, 21, 8, tzinfo=feeds.TZ)
    with closing(Timeline(tmp_path)) as t, t.db:
        assert feeds.recommend(t.db, now)["time"] == "12:00"
        for i in [3, 4, 5, 6, 7, 10, 11, 12, 13, 14]:
            d = (now - timedelta(days=i)).replace(hour=20 if i < 8 else 9)
            t.db.execute(
                "INSERT INTO web_turns(source,day,request,status,updated,sent_at) VALUES(?,?,?,'done',0,?)",
                (str(i), "today", "hi", d.timestamp()),
            )
        assert feeds.recommend(t.db, now)["time"] == "20:00"


async def test_feed_tools(tmp_path, monkeypatch):
    async def fetch(url):
        return feeds.parse(
            b"<rss><channel><title>news</title><item><title>test</title><link>https://example.com/a</link></item></channel></rss>",
            url,
        )

    monkeypatch.setattr(feeds, "fetch", fetch)
    with closing(Timeline(tmp_path)) as t, closing(feeds.database(tmp_path)) as db:
        tools = web_tools(t, {})
        for _ in range(2):
            row = json.loads(await tools["rss_subscribe"].ainvoke({"source": "hn"}))
        assert len(feeds.articles(db)) == 1
        feeds.change(db, row["id"], -1)

        class Model:
            calls = ()

            async def ask(self, *args):
                return AIMessage('["hn","langgraph"]')

        await feeds.select_sources(db, {"goals": "coding"}, Model())
        assert [r["title"] for r in feeds.list_feeds(db)] == ["LangGraph Releases"]
        assert not feeds.articles(db)
        with pytest.raises(AssistantError):
            feeds.schedule(db, True, "25:00", "")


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
    from web.digests import report

    class Model:
        def __init__(self):
            self.calls = []

        async def ask(self, stage, messages):
            self.calls.append(stage)
            return AIMessage('[{"n":1,"summary":"新版本修复了问题"}]')

    with closing(Timeline(tmp_path)) as main, closing(feeds.database(tmp_path)) as db:
        feeds.schedule(db, True, "00:00", "")
        usage = Model()
        assert not await report(db, main, usage, {}, False)
        with db:
            db.execute(
                "INSERT INTO feeds(id,title,url,enabled) VALUES('x','test','https://example.org',1)"
            )
            feeds.record(db, "x", {"x": ("news", "https://example.org", "update")})
        assert await report(db, main, usage, {}, False)
        assert not await report(db, main, usage, {}, False)
        assert usage.calls == ["digest"]
        assert not main.opening()
        assert main.history()["turns"][0]["kind"] == "digest"
        assert not feeds.articles(db)
        main.restore("刚才那条", "2026-12-23")
        card = main.restore("展开第二条", "2026-12-23")["messages"][-1].text
        assert "news" in card and "新版本" not in card
        assert "新版本" in main.history()["turns"][0]["reply"]


async def test_no_unrequested_model_selection(tmp_path, monkeypatch):
    from langchain_core.tools import ToolException

    from web import digests

    class Blocked:
        def __init__(self, model):
            self.calls = []

        async def ask(self, *args):
            pytest.fail("unexpected model call")

    monkeypatch.setattr(digests, "Usage", Blocked)
    monkeypatch.setattr(digests, "chat_model", lambda **kw: None)
    with closing(Timeline(tmp_path)) as main, closing(feeds.database(tmp_path)) as db:
        feeds.schedule(db, False, "", "")
        with pytest.raises(ToolException, match="请先"):
            await web_tools(main, {})["time_schedule"].ainvoke({"enabled": True})
        assert not await digests.process(
            tmp_path, {"WEB_PROFILE": {"fields": {"goals": "test"}}}, {}, True, lambda stage: None
        )
