"""Single-profile MCP server. A separate directory owns each user's business data."""

import argparse
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

Text = Annotated[str, Field(min_length=1, max_length=240)]
ObjectId = Annotated[int, Field(strict=True, ge=1)]
Duration = Annotated[int, Field(strict=True, ge=1, le=1440)]


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS events(
      id INTEGER PRIMARY KEY, title TEXT NOT NULL, day TEXT NOT NULL,
      start TEXT NOT NULL, minutes INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS todos(
      id INTEGER PRIMARY KEY, title TEXT NOT NULL, event_id INTEGER REFERENCES events,
      done INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS notes(
      id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS operations(
      operation_id TEXT PRIMARY KEY, request TEXT NOT NULL, result TEXT NOT NULL);
    """)
    db.execute("PRAGMA foreign_keys = ON")
    return db


def item(db, table, row_id):
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
    if row is None:
        raise ValueError(f"{table} 中没有 ID {row_id}")
    return dict(row)


def slot(day, start):
    parsed = datetime.strptime(f"{day} {start}", "%Y-%m-%d %H:%M")
    if parsed.strftime("%Y-%m-%d %H:%M") != f"{day} {start}":
        raise ValueError("时间格式应为 YYYY-MM-DD HH:MM")
    return parsed.hour * 60 + parsed.minute


def make_server(path: Path):
    db = connect(path)
    server = FastMCP("私人助理", log_level="WARNING")

    def write(operation_id, request, mutate):
        payload = json.dumps(request, ensure_ascii=False)
        with db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT * FROM operations WHERE operation_id=?", (operation_id,)
            ).fetchone()
            if prior:
                if prior["request"] != payload:
                    raise ValueError("同一操作 ID 的写入参数不一致")
                return json.loads(prior["result"])
            result = mutate()
            db.execute(
                "INSERT INTO operations VALUES(?,?,?)", (operation_id, payload, json.dumps(result))
            )
            return result

    def schedule(title, day, start, minutes, event_id=None):
        begin = slot(day, start)
        if begin + minutes > 1440:
            raise ValueError("日程不能跨天")
        for other in db.execute("SELECT * FROM events WHERE day=?", (day,)):
            if other["id"] == event_id:
                continue
            when = slot(day, other["start"])
            if begin < when + other["minutes"] and when < begin + minutes:
                raise ValueError(f"日程冲突，{day} {other['start']} 已有安排")
        values = (title, day, start, minutes)
        if event_id is None:
            event_id = db.execute(
                "INSERT INTO events(title,day,start,minutes) VALUES(?,?,?,?)", values
            ).lastrowid
        else:
            db.execute(
                "UPDATE events SET title=?,day=?,start=?,minutes=? WHERE id=?",
                (*values, event_id),
            )
        return item(db, "events", event_id)

    @server.tool()
    async def calendar_list(day: str) -> dict:
        """查询指定日期(YYYY-MM-DD)已占用的时段，空档由其余时间推算。"""
        slot(day, "00:00")
        return {
            "events": [
                dict(row)
                for row in db.execute("SELECT * FROM events WHERE day=? ORDER BY start", (day,))
            ]
        }

    @server.tool()
    async def calendar_create(
        title: Text, day: str, start: str, minutes: Duration, operation_id: Text
    ) -> dict:
        """创建日程。day 格式 YYYY-MM-DD，start 为北京时间 HH:MM，minutes 为分钟。"""
        return write(
            operation_id,
            ["create", title, day, start, minutes],
            lambda: schedule(title, day, start, minutes),
        )

    @server.tool()
    async def calendar_update(
        event_id: ObjectId,
        operation_id: Text,
        day: str | None = None,
        start: str | None = None,
        minutes: Duration | None = None,
        expected_event: dict | None = None,
    ) -> dict:
        """按日程 ID 改期或改时长，仅提供变化的字段，保留原日程。"""

        if day is None and start is None and minutes is None:
            raise ValueError("至少提供一个修改字段")

        def update():
            old = item(db, "events", event_id)
            if expected_event is not None and expected_event != old:
                raise ValueError("日程已变化，请重新查询后确认")
            return schedule(
                old["title"],
                day if day is not None else old["day"],
                start if start is not None else old["start"],
                minutes or old["minutes"],
                event_id,
            )

        return write(operation_id, ["update", event_id, day, start, minutes], update)

    @server.tool()
    async def todo_create(
        title: Text, operation_id: Text, event_id: ObjectId | None = None
    ) -> dict:
        """新建一条待办，可用 event_id 关联已有日程。"""

        def add():
            if event_id is not None:
                item(db, "events", event_id)
            cursor = db.execute("INSERT INTO todos(title,event_id) VALUES(?,?)", (title, event_id))
            return item(db, "todos", cursor.lastrowid)

        return write(operation_id, ["todo", title, event_id], add)

    @server.tool()
    async def todo_complete(todo_id: ObjectId, operation_id: Text) -> dict:
        """将指定待办标记为完成。"""

        def complete():
            db.execute("UPDATE todos SET done=1 WHERE id=?", (todo_id,))
            return item(db, "todos", todo_id)

        return write(operation_id, ["complete", todo_id], complete)

    @server.tool()
    async def todo_list() -> dict:
        """列出待办。done=1 表示完成。"""
        return {"todos": [dict(row) for row in db.execute("SELECT * FROM todos ORDER BY id")]}

    @server.tool()
    async def note_save(title: Text, body: str, operation_id: Text) -> dict:
        """新增笔记，返回已保存的笔记 ID 和标题。"""

        def add():
            cursor = db.execute("INSERT INTO notes(title,body) VALUES(?,?)", (title, body))
            note = item(db, "notes", cursor.lastrowid)
            return {"id": note["id"], "title": note["title"]}

        return write(operation_id, ["note", title, body], add)

    @server.tool()
    async def note_search(query: str = "") -> dict:
        """按标题或正文中的连续关键词查最近 20 条笔记。空字符串查最近笔记。"""
        rows = db.execute(
            """SELECT id,title,substr(body,1,90) AS excerpt FROM notes
               WHERE instr(title,?) OR instr(body,?) ORDER BY id DESC LIMIT 20""",
            (query, query),
        )
        return {"notes": [dict(row) for row in rows]}

    @server.tool()
    async def note_get(note_id: ObjectId) -> dict:
        """读取一条笔记的正文。"""
        return item(db, "notes", note_id)

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    make_server(parser.parse_args().database).run(transport="stdio")
