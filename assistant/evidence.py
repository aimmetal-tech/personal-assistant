"""Read a profile's current, attributable evidence without opening a writer."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from assistant.memory import topic_keys
from assistant.retrieval import terms
from assistant.timeline import reader, version

BEIJING = timezone(timedelta(hours=8))
NOISE = {
    "今天",
    "明天",
    "后天",
    "一下",
    "我想",
    "帮我",
    "我的",
    "最近",
    "待办",
    "完成",
    "计划",
    "安排",
    "复习",
    "学习",
    "默认",
    "时间",
    "习惯",
    "准备",
    "笔记",
    "需要",
    "已经",
    "现在",
    "如何",
    "练习",
    "一个",
    "事项",
    "相关",
    "课程",
    "尚未",
    "未完",
    "日程",
    "分钟",
    "记录",
    "录日",
    "日期",
    "通用",
}


@dataclass(frozen=True)
class Evidence:
    key: str
    origin: str
    revision: str
    text: str
    label: str
    until: float | None = None
    event: int | None = None

    def words(self):
        return keywords(self.text)


def keywords(text):
    return {s for s in terms(text).split() if len(s) > 1 and not s.isdecimal()} - NOISE


def connected(left, right):
    return left.origin != right.origin and (
        (left.event is not None and left.event == right.event) or bool(left.words() & right.words())
    )


def available(db, table):
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        is not None
    )


def snapshot(root, now, *, titles=None):
    result = {}
    deadlines = {}
    excluded = set()
    origins = set()

    def put(e):
        if e.until is None or now < e.until:
            if len(e.text) <= 700:
                result[e.key] = e
            else:
                for offset in range(0, len(e.text), 700):
                    part = replace(e, key=f"{e.key}/{offset}", text=e.text[offset : offset + 700])
                    result[part.key] = part

    path = root / "memory.sqlite"
    if path.exists():
        with closing(reader(path)) as db:
            db.row_factory = sqlite3.Row
            if available(db, "exclusions"):
                for row in db.execute("SELECT topics FROM exclusions"):
                    excluded.update(json.loads(row[0]))
            if available(db, "facts"):
                origins = {
                    r[0]
                    for r in db.execute("""SELECT source FROM processed WHERE revoked=1
                    UNION SELECT source FROM facts UNION SELECT source FROM repetitions""")
                }
                if available(db, "source_expiry"):
                    deadlines = dict(db.execute("SELECT source,until FROM source_expiry"))
                if available(db, "task_sources"):
                    origins.update(row[0] for row in db.execute("SELECT source FROM task_sources"))
                expiry = (
                    dict(db.execute("SELECT fact_id,until FROM expiry"))
                    if available(db, "expiry")
                    else {}
                )
                keys = set()
                for r in db.execute("""SELECT id,key,scope,value,source FROM facts
                      WHERE source NOT IN (SELECT source FROM processed WHERE revoked=1) ORDER BY id DESC"""):
                    key = r["key"], r["scope"]
                    if key in keys or (r["id"] in expiry and expiry[r["id"]] <= now):
                        continue
                    keys.add(key)
                    # A newly learned explicit value has its own independent evidence.
                    text, until = " ".join((r["key"], r["scope"], r["value"])), expiry.get(r["id"])
                    if text:
                        put(
                            Evidence(
                                f"fact:{r['id']}",
                                r["source"],
                                version(dict(r)),
                                text,
                                "偏好「" + r["key"] + "」",
                                until,
                            )
                        )
    path = root / "checkpoints.sqlite"
    if path.exists():
        with closing(reader(path)) as db:
            db.row_factory = sqlite3.Row
            if available(db, "web_turns"):
                rows = db.execute("""SELECT seq,source,request,day FROM web_turns WHERE status='done'
                    AND source NOT IN (SELECT source FROM web_stale)
                    AND source NOT IN (SELECT source FROM web_objects)
                    AND operations='[]' ORDER BY seq""")
                for r in rows:
                    raw = r["request"]
                    if r["source"] in origins or not raw or excluded & topic_keys(raw):
                        continue
                    text, until = f"记录日期 {r['day']}。{raw}", deadlines.get(r["source"])
                    if text:
                        put(
                            Evidence(
                                f"web:{r['seq']}",
                                r["source"],
                                version(dict(r)),
                                text,
                                r["day"] + " 对话",
                                until,
                            )
                        )
    path = root / "tools.sqlite"
    if not path.exists():
        return result
    with closing(reader(path)) as db:
        db.row_factory = sqlite3.Row
        if not available(db, "events"):
            return result
        for r in db.execute("SELECT * FROM events ORDER BY id"):
            if titles is not None:
                titles[f"events:{r['id']}"] = r["title"]
            if excluded & topic_keys(r["title"]):
                continue
            key = f"events:{r['id']}"
            start = datetime.fromisoformat(r["day"] + "T" + r["start"]).replace(tzinfo=BEIJING)
            label = f"{r['day']} 日程「{r['title']}」"
            put(
                Evidence(
                    key,
                    key,
                    version(dict(r)),
                    f"{label} {r['start']}，{r['minutes']} 分钟",
                    label,
                    (start + timedelta(minutes=r["minutes"])).timestamp(),
                    r["id"],
                )
            )
        for r in db.execute(
            "SELECT * FROM todos WHERE done=0 OR ? ORDER BY id", (titles is not None,)
        ):
            if titles is not None:
                titles[f"todos:{r['id']}"] = r["title"]
            if r["done"] or excluded & topic_keys(r["title"]):
                continue
            key = f"todos:{r['id']}"
            label = f"待办「{r['title']}」"
            put(
                Evidence(
                    key, key, version(dict(r)), f"{label} 尚未完成", label, event=r["event_id"]
                )
            )
        for r in db.execute("SELECT * FROM notes ORDER BY id"):
            if titles is not None:
                titles[f"notes:{r['id']}"] = r["title"]
            if excluded & topic_keys(r["title"] + " " + r["body"]):
                continue
            origin = f"notes:{r['id']}"
            label = f"笔记「{r['title']}」"
            rev = version(dict(r))
            for offset in range(0, len(r["body"]), 450):
                text, until = label + " " + r["body"][offset : offset + 450], None
                if text:
                    put(Evidence(f"{origin}:{offset}", origin, rev, text, label, until))
    return result
