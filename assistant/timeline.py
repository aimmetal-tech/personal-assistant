"""Durable web turns. Graph node snapshots never become the user's transcript."""

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from assistant import AssistantError
from assistant.context import dump


class Conflict(AssistantError):
    """The client must reconcile this request with the timeline."""


@contextmanager
def exclusive(root: Path, role: str):
    # A separate lock database avoids holding a lock on user data during inference.
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / f"{role}.lock.sqlite", timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                raise AssistantError(f"{role} 已在当前资料目录运行") from error
            raise
        yield


def reader(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


class Timeline:
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(root / "checkpoints.sqlite")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS web_turns(
          seq INTEGER PRIMARY KEY, source TEXT UNIQUE NOT NULL, day TEXT NOT NULL,
          request TEXT NOT NULL, reply TEXT, status TEXT NOT NULL, updated REAL NOT NULL,
          operations TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS web_state(
          id INTEGER PRIMARY KEY CHECK(id=1), summary TEXT NOT NULL,
          through_seq INTEGER NOT NULL, active TEXT NOT NULL);
        INSERT OR IGNORE INTO web_state VALUES(1,'',0,'{}');
        CREATE TABLE IF NOT EXISTS web_sources(
          source TEXT NOT NULL, dependency TEXT NOT NULL, PRIMARY KEY(source,dependency));
        CREATE INDEX IF NOT EXISTS web_dependents ON web_sources(dependency);
        """)

    def close(self):
        self.db.close()

    def revoked(self):
        path = self.root / "memory.sqlite"
        if not path.exists():
            return set()
        with closing(reader(path)) as db:
            return {r[0] for r in db.execute("SELECT source FROM processed WHERE revoked=1")}

    def affected(self, revoked):
        affected = set(revoked)
        pending = list(revoked)
        while pending:
            for (source,) in self.db.execute(
                "SELECT source FROM web_sources WHERE dependency=?", (pending.pop(),)
            ):
                if source not in affected:
                    affected.add(source)
                    pending.append(source)
        return affected

    def history(self, before=None):
        revoked = self.revoked()
        affected = self.affected(revoked)
        rows = self.db.execute(
            "SELECT seq,source,request,reply,day,status FROM web_turns WHERE seq<? ORDER BY seq DESC",
            (before if before is not None else 2**63 - 1,),
        )
        turns = []
        for row in rows:
            if row["source"] in revoked:
                continue
            if len(turns) == 50:
                return {"turns": turns[::-1], "next_before": turns[-1]["seq"]}
            item = dict(row)
            if item.pop("source") in affected:
                item.update(reply=None, status="hidden")
            turns.append(item)
        return {"turns": turns[::-1], "next_before": None}

    def receipt(self, source, text):
        row = self.db.execute("SELECT * FROM web_turns WHERE source=?", (source,)).fetchone()
        if row is None:
            return None
        if row["request"] != text:
            raise Conflict("同一消息 ID 对应不同内容")
        if row["status"] != "done" or source in self.affected(self.revoked()):
            raise Conflict("消息正在处理、中断或已失效，请核对历史记录")
        return row["reply"]

    def begin(self, source, text, day):
        revoked = self.revoked()
        affected = self.affected(revoked)
        state = self.db.execute("SELECT * FROM web_state").fetchone()
        self.through = state["through_seq"]
        self.window = []
        messages = []
        for row in self.db.execute(
            "SELECT * FROM web_turns WHERE seq>? AND status='done' ORDER BY seq", (self.through,)
        ):
            if row["source"] in affected:
                continue
            self.window.append(row["seq"])
            messages.extend(
                [HumanMessage(row["request"], id=row["source"]), AIMessage(row["reply"])]
            )
        with self.db:
            self.db.execute(
                "INSERT INTO web_turns(source,day,request,status,updated) VALUES(?,?,?,'running',?)",
                (source, day, text, time.time()),
            )
        return {
            "messages": messages,
            "active": json.loads(state["active"]),
            "summary": state["summary"],
            "through": 0,
        }

    def record_operation(self, source, name, op):
        with self.db:
            self.db.execute(
                "UPDATE web_turns SET operations=json_insert(operations,'$[#]',json_array(?,?)) WHERE source=?",
                (name, op, source),
            )

    def finish(self, result):
        source = result["source"]
        through = result["through"]
        last = self.window[through - 1] if through else self.through
        with self.db:
            self.db.execute(
                "UPDATE web_turns SET reply=?,status='done',updated=? WHERE source=?",
                (result["messages"][-1].text, time.time(), source),
            )
            self.db.execute(
                "UPDATE web_state SET summary=?,through_seq=?,active=?",
                (result["summary"], last, dump(result["active"])),
            )
            self.db.executemany(
                "INSERT OR IGNORE INTO web_sources VALUES(?,?)",
                [(source, s) for s in result["dependencies"].get(source, [])],
            )

    def recover(self):
        for row in self.db.execute("SELECT * FROM web_turns WHERE status='running'").fetchall():
            active = json.loads(self.db.execute("SELECT active FROM web_state").fetchone()[0])
            done = []
            ops = json.loads(row["operations"])
            if ops:
                with closing(reader(self.root / "tools.sqlite")) as db:
                    for name, key in dict.fromkeys(map(tuple, ops)):
                        receipt = db.execute(
                            "SELECT result FROM operations WHERE operation_id=?", (key,)
                        ).fetchone()
                        if receipt:
                            record = json.loads(receipt[0])
                            done.append(f"{name} #{record['id']}")
                            active[name.split("_")[0]] = record
            reply = "本轮已中断，请核对记录后再继续。"
            if done:
                reply += "已确认写入 " + "、".join(done) + "。请只补未完成的步骤。"
            with self.db:
                self.db.execute(
                    "UPDATE web_turns SET reply=?,status='interrupted',updated=? WHERE seq=?",
                    (reply, time.time(), row["seq"]),
                )
                self.db.execute("UPDATE web_state SET active=?", (dump(active),))
