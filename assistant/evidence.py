"""Read a profile's current, attributable evidence without opening a writer."""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone

from assistant.memory import task_only, topic_keys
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


def dated(text, day):
    """Resolve relative times only with a known source day."""
    match = re.search(r"\d{4}-\d{2}-\d{2}|今天|今晚|明天|明早|明晚|后天|昨天|下周|本周", text)
    if not match:
        return text, None
    word = match[0]
    if word[0].isdecimal():
        try:
            target = date.fromisoformat(word)
        except ValueError:
            return None, None
    elif day is None:
        return None, None
    else:
        base = date.fromisoformat(day)
        days = {
            "今天": 0,
            "今晚": 0,
            "明天": 1,
            "明早": 1,
            "明晚": 1,
            "后天": 2,
            "昨天": -1,
            "下周": 13 - base.weekday(),
            "本周": 6 - base.weekday(),
        }
        offset = days[word]
        weekday = text[match.end() : match.end() + 1]
        if word in ("下周", "本周") and weekday and weekday in "一二三四五六日天":
            offset -= 6 - min(6, "一二三四五六日天".index(weekday))
        target = base + timedelta(days=offset)
    end = datetime.combine(target + timedelta(days=1), datetime.min.time(), BEIJING)
    return (f"记录日期 {day}。{text}" if day else text), end.timestamp()


def available(db, table):
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        is not None
    )


def snapshot(root, now, *, titles=None):
    result = {}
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
                for r in db.execute("""SELECT id,key,scope,value,source FROM facts
                      WHERE id IN (SELECT max(id) FROM facts GROUP BY key,scope)
                      AND source NOT IN (SELECT source FROM processed WHERE revoked=1)"""):
                    # A newly learned explicit value has its own independent evidence.
                    text, until = dated(" ".join((r["key"], r["scope"], r["value"])), None)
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
                    if r["source"] in origins or task_only(raw) or excluded & topic_keys(raw):
                        continue
                    text, until = dated(raw, r["day"])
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
                text, until = dated(label + " " + r["body"][offset : offset + 450], None)
                if text:
                    put(Evidence(f"{origin}:{offset}", origin, rev, text, label, until))
    return result
