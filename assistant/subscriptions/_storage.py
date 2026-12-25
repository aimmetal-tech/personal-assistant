"""Account-local subscription storage. Each operation owns one short transaction."""

import json
import sqlite3
from contextlib import contextmanager
from functools import lru_cache
from time import time

from sqlalchemy import (
    INTEGER,
    REAL,
    TEXT,
    Column,
    case,
    create_engine,
    delete,
    func,
    literal_column,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.sqlite import dialect, insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, registry
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateTable

from assistant import AssistantError

_models = registry()


@_models.mapped
class Feed:
    __tablename__ = "feeds"
    id = Column(TEXT, primary_key=True, nullable=True)
    title = Column(TEXT)
    url = Column(TEXT)
    enabled = Column(INTEGER)
    checked = Column(REAL, server_default=text("0"))
    error = Column(TEXT, server_default="")


@_models.mapped
class Article:
    __tablename__ = "articles"
    feed = Column(TEXT, primary_key=True, nullable=True)
    guid = Column(TEXT, primary_key=True, nullable=True)
    title = Column(TEXT)
    link = Column(TEXT)
    summary = Column(TEXT)
    seen = Column(REAL)
    read = Column(INTEGER, server_default=text("0"))


@_models.mapped
class Preferences:
    __tablename__ = "prefs"
    id = Column(INTEGER, primary_key=True, nullable=True)
    enabled = Column(INTEGER, server_default=text("1"))
    fixed = Column(TEXT, server_default="")
    focus = Column(TEXT, server_default="")
    selected = Column(INTEGER, server_default=text("0"))


@_models.mapped
class Report:
    __tablename__ = "reports"
    day = Column(TEXT, primary_key=True, nullable=True)
    status = Column(TEXT)
    usage = Column(TEXT)
    body = Column(TEXT)


# Preserve legacy nullable keys and bootstrap outside the business transaction.
_SCHEMA = (
    ";".join(
        str(CreateTable(table, if_not_exists=True).compile(dialect=dialect()))
        for table in _models.metadata.tables.values()
    )
    + ";INSERT OR IGNORE INTO prefs(id) VALUES(1);"
)
_ROWID = literal_column("articles.rowid")
_IDENTITY = (Article.feed, Article.guid, Article.seen)
_ENABLED = Feed.enabled == 1
_VISIBLE = select(*_IDENTITY).join(Feed, Feed.id == Article.feed).where(_ENABLED)


def _connect(root):
    return sqlite3.connect(root / "subscriptions.sqlite")


def database(root):
    root.mkdir(parents=True, exist_ok=True)
    db = _connect(root)
    try:
        db.executescript(_SCHEMA)
    except sqlite3.Error:
        db.close()
        raise
    return db


@lru_cache(maxsize=32)
def _engine(root, initialize):
    # Cache statement compilation, never live connections to resettable account files.
    return create_engine(
        "sqlite://",
        creator=lambda: database(root) if initialize else _connect(root),
        poolclass=NullPool,
        hide_parameters=True,
    )


@contextmanager
def _session(root, *, initialize=False):
    try:
        with Session(_engine(root.absolute(), initialize)) as session, session.begin():
            # Acquire before evaluating freshness windows, even when initialization waits for a writer.
            session.connection()
            yield session
    except DBAPIError as exc:
        # Keep the scheduler's existing sqlite3.Error boundary.
        raise exc.orig from None


def subscribe(root, key, title, url, items):
    with _session(root) as db:
        db.execute(
            insert(Feed)
            .values(id=key, title=title, url=url, enabled=1)
            .on_conflict_do_update(index_elements=[Feed.id], set_={"enabled": 1})
        )
        _record(db, key, items)


def _record(db, key, items):
    now = time()
    if items:
        db.execute(
            insert(Article.__table__).prefix_with("OR IGNORE"),
            [
                {"feed": key, "guid": g, "title": t, "link": l, "summary": s, "seen": now}
                for g, (t, l, s) in items.items()
            ],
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
    db.execute(delete(Article.__table__).where(own, _ROWID.not_in(keep)))


def list_feeds(root):
    with _session(root, initialize=True) as db:
        rows = db.execute(
            select(Feed.id, Feed.title, Feed.enabled, Feed.checked, Feed.error).where(
                Feed.enabled >= 0
            )
        )
        return [dict(r) for r in rows.mappings()]


def change(root, key, enabled):
    with _session(root, initialize=True) as db:
        result = db.execute(
            update(Feed).where(Feed.id == key, Feed.enabled >= 0).values(enabled=enabled)
        )
        if not result.rowcount:
            raise AssistantError("订阅不存在")
        if enabled == -1:
            db.execute(delete(Article).where(Article.feed == key))
    return {"id": key, "enabled": enabled}


def schedule(root, enabled, fixed, focus):
    with _session(root, initialize=True) as db:
        db.execute(update(Preferences).values(enabled=enabled, fixed=fixed, focus=focus))
    return {"enabled": enabled, "fixed": fixed, "focus": focus}


def _preferences(db):
    return dict(db.execute(select(Preferences.__table__)).mappings().first())


def preferences(root):
    with _session(root, initialize=True) as db:
        return _preferences(db)


def _articles(root, key, unread, limit, *, for_report):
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
    with _session(root, initialize=True) as db:
        if unread:
            query = query.where(Article.read == 0, Article.seen >= time() - 86400)
        return db.execute(query.order_by(Article.seen.desc(), _ROWID).limit(limit)).mappings().all()


def articles(root, key="", unread=True, limit=10):
    return [dict(r) for r in _articles(root, key, unread, limit, for_report=False)]


def report_items(root, *, unread):
    rows = _articles(root, "", unread, 10, for_report=True)
    items = []
    identities = {}
    for row in rows:
        item = dict(row)
        identities[item["n"]] = tuple(item.pop(c.key) for c in _IDENTITY)
        items.append(item)
    return items, identities


def pending_feeds(root):
    with _session(root) as db:
        return [
            dict(r)
            for r in db.execute(
                select(Feed.id, Feed.url).where(_ENABLED, Feed.checked < time() - 1800)
            ).mappings()
        ]


def refresh(root, key, items):
    with _session(root) as db:
        if db.scalar(select(Feed.enabled).where(Feed.id == key, _ENABLED)):
            _record(db, key, items)


def refresh_error(root, key, error):
    with _session(root) as db:
        db.execute(update(Feed).where(Feed.id == key).values(checked=time(), error=str(error)))


def reported(root, key):
    with _session(root) as db:
        return db.scalar(select(Report.day).where(Report.day == key)) is not None


def reserve(root, key):
    with _session(root) as db:
        return bool(
            db.execute(
                insert(Report.__table__).prefix_with("OR IGNORE").values(day=key, status="running")
            ).rowcount
        )


def finish_selection(root, key, calls):
    selected = select(Preferences.selected).scalar_subquery()
    with _session(root) as db:
        db.execute(
            update(Report)
            .where(Report.day == key)
            .values(status=case((selected == 1, "done"), else_="failed"), usage=json.dumps(calls))
        )


def save_selection(root, rows):
    with _session(root) as db:
        if not db.scalar(select(Preferences.enabled)):
            return []
        if rows:
            db.execute(
                insert(Feed.__table__).prefix_with("OR IGNORE"),
                [{"id": k, "title": t, "url": u, "enabled": 1} for k, t, u in rows],
            )
        db.execute(update(Preferences).values(selected=1))
    return list_feeds(root)


def still_current(root, prefs, articles):
    with _session(root) as db:
        if prefs != _preferences(db):
            return False
        live = db.execute(_VISIBLE.where(tuple_(*_IDENTITY).in_(articles)))
        return set(live) == set(articles)


def complete(root, key, body, calls, mark_read):
    with _session(root) as db:
        if mark_read:
            db.execute(
                update(Article.__table__).where(tuple_(*_IDENTITY).in_(mark_read)).values(read=1)
            )
        db.execute(
            update(Report)
            .where(Report.day == key)
            .values(status="done", usage=json.dumps(calls), body=body)
        )


def fail_if_running(root, key, calls):
    with _session(root) as db:
        db.execute(
            update(Report)
            .where(Report.day == key, Report.status == "running")
            .values(status="failed", usage=json.dumps(calls))
        )
