"""Subscription operations own short account-scoped PostgreSQL transactions."""

import json
from time import time

from sqlalchemy import case, delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert

from assistant import AssistantError
from assistant.database.session import async_session, next_id, session
from assistant.subscriptions.do import ArticleDO as Article
from assistant.subscriptions.do import FeedDO as Feed
from assistant.subscriptions.do import PreferenceDO as Preferences
from assistant.subscriptions.do import ReportDO as Report

_ROWID = Article.row_id
_IDENTITY = (Article.feed, Article.guid, Article.seen)
_ENABLED = Feed.enabled == 1
_VISIBLE = select(*_IDENTITY).join(Feed, Feed.id == Article.feed).where(_ENABLED)


def run(root, operation, *args, **kwargs):
    with session(root) as db:
        return operation(db, *args, **kwargs)


async def run_async(root, operation, *args, **kwargs):
    async with async_session(root) as db:
        return await db.run_sync(operation, *args, **kwargs)


def subscribe(db, key, title, url, items):
    db.execute(
        insert(Feed)
        .values(
            account_id=db.info["account_id"],
            row_id=next_id(db, "feeds"),
            id=key,
            title=title,
            url=url,
            enabled=1,
        )
        .on_conflict_do_update(index_elements=[Feed.account_id, Feed.id], set_={"enabled": 1})
    )
    _record(db, key, items)


def _record(db, key, items):
    now = time()
    if items:
        last = next_id(db, "articles", count=len(items))
        db.execute(
            insert(Article)
            .values(
                [
                    {
                        "account_id": db.info["account_id"],
                        "row_id": n,
                        "feed": key,
                        "guid": g,
                        "title": t,
                        "link": l,
                        "summary": s,
                        "seen": now,
                    }
                    for n, (g, (t, l, s)) in enumerate(items.items(), last - len(items) + 1)
                ]
            )
            .on_conflict_do_nothing(index_elements=[Article.account_id, Article.feed, Article.guid])
        )
    db.execute(update(Feed).where(Feed.id == key).values(checked=now, error=""))
    own = Article.feed == key
    keep = (
        select(_ROWID)
        .select_from(Article)
        .where(own)
        .order_by(Article.seen.desc(), _ROWID)
        .limit(300)
    )
    db.execute(delete(Article).where(own, _ROWID.not_in(keep)))


def list_feeds(db):
    rows = db.execute(
        select(Feed.id, Feed.title, Feed.enabled, Feed.checked, Feed.error)
        .where(Feed.enabled >= 0)
        .order_by(Feed.row_id)
    )
    return [dict(r) for r in rows.mappings()]


def change(db, key, enabled):
    result = db.execute(
        update(Feed).where(Feed.id == key, Feed.enabled >= 0).values(enabled=enabled)
    )
    if not result.rowcount:
        raise AssistantError("订阅不存在")
    if enabled == -1:
        db.execute(delete(Article).where(Article.feed == key))
    return {"id": key, "enabled": enabled}


def schedule(db, enabled, fixed, focus):
    values = {"enabled": int(enabled), "fixed": fixed, "focus": focus}
    db.execute(
        insert(Preferences)
        .values(account_id=db.info["account_id"], id=1, **values)
        .on_conflict_do_update(index_elements=[Preferences.account_id, Preferences.id], set_=values)
    )
    return {"enabled": enabled, "fixed": fixed, "focus": focus}


def preferences(db):
    query = select(
        Preferences.id,
        Preferences.enabled,
        Preferences.fixed,
        Preferences.focus,
        Preferences.selected,
    )
    row = db.execute(query).mappings().one_or_none()
    if row is None:
        db.execute(
            insert(Preferences)
            .values(account_id=db.info["account_id"], id=1)
            .on_conflict_do_nothing()
        )
        row = db.execute(query).mappings().one()
    return dict(row)


def _articles(db, key, unread, limit, *, for_report):
    columns = (
        _ROWID.label("n"),
        Feed.title.label("source"),
        Article.title,
        Article.link,
        func.substr(Article.summary, 1, 220).label("summary"),
    )
    query = _VISIBLE.with_only_columns(*columns, *(_IDENTITY if for_report else ())).select_from(
        Article
    )
    if key:
        query = query.where(Article.feed == key)
    if unread:
        query = query.where(Article.read == 0, Article.seen >= time() - 86400)
    return db.execute(query.order_by(Article.seen.desc(), _ROWID).limit(limit)).mappings().all()


def articles(db, key="", unread=True, limit=10):
    return [dict(r) for r in _articles(db, key, unread, limit, for_report=False)]


def report_items(db, *, unread):
    rows = _articles(db, "", unread, 10, for_report=True)
    items = []
    identities = {}
    for row in rows:
        item = dict(row)
        identities[item["n"]] = tuple(item.pop(c.key) for c in _IDENTITY)
        items.append(item)
    return items, identities


def pending_feeds(db):
    return [
        dict(r)
        for r in db.execute(
            select(Feed.id, Feed.url)
            .where(_ENABLED, Feed.checked < time() - 1800)
            .order_by(Feed.row_id)
        ).mappings()
    ]


def refresh(db, key, items):
    if db.scalar(select(Feed.enabled).where(Feed.id == key, _ENABLED).with_for_update()):
        _record(db, key, items)


def refresh_error(db, key, error):
    db.execute(update(Feed).where(Feed.id == key).values(checked=time(), error=str(error)))


def reported(db, key):
    return db.scalar(select(Report.day).where(Report.day == key)) is not None


def reserve(db, key):
    return (
        db.scalar(
            insert(Report)
            .values(account_id=db.info["account_id"], day=key, status="running")
            .on_conflict_do_nothing()
            .returning(Report.day)
        )
        is not None
    )


def finish_selection(db, key, calls):
    selected = select(Preferences.selected).scalar_subquery()
    db.execute(
        update(Report)
        .where(Report.day == key)
        .values(status=case((selected == 1, "done"), else_="failed"), usage=json.dumps(calls))
    )


def save_selection(db, rows):
    if not db.scalar(select(Preferences.enabled)):
        return []
    if rows:
        last = next_id(db, "feeds", count=len(rows))
        db.execute(
            insert(Feed)
            .values(
                [
                    {
                        "account_id": db.info["account_id"],
                        "row_id": n,
                        "id": k,
                        "title": t,
                        "url": u,
                        "enabled": 1,
                    }
                    for n, (k, t, u) in enumerate(rows, last - len(rows) + 1)
                ]
            )
            .on_conflict_do_nothing(index_elements=[Feed.account_id, Feed.id]),
        )
    db.execute(update(Preferences).values(selected=1))
    return list_feeds(db)


def still_current(db, prefs, articles):
    if prefs != preferences(db):
        return False
    live = db.execute(_VISIBLE.where(tuple_(*_IDENTITY).in_(articles)))
    return set(live) == set(articles)


def complete(db, key, body, calls, mark_read):
    if mark_read:
        db.execute(update(Article).where(tuple_(*_IDENTITY).in_(mark_read)).values(read=1))
    db.execute(
        update(Report)
        .where(Report.day == key)
        .values(status="done", usage=json.dumps(calls), body=body)
    )


def fail_if_running(db, key, calls):
    db.execute(
        update(Report)
        .where(Report.day == key, Report.status == "running")
        .values(status="failed", usage=json.dumps(calls))
    )
