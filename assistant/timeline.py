"""Durable web turns. Graph node snapshots never become the user's transcript."""

import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

import numpy as np
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from assistant import AssistantError, files
from assistant.context.messages import dump
from assistant.forgetting import load_redactions, migrate_legacy_exclusions
from assistant.inspection import traces as inspector
from assistant.memory import topic_keys
from assistant.page import Location, describe, locate, snapshot
from assistant.presentation import present
from assistant.retrieval.indexing import (
    account_lexicon,
    delete_vec_rows,
    get_meta,
    migrate_checkpoints_db,
    set_meta,
    text_version,
    turn_index_payload,
    upsert_vec_row,
)
from assistant.retrieval.lexical import index_text
from assistant.retrieval.ranking import vec_pack


def version(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def business(db, key):
    table, identifier = key.split(":", 1)
    if table not in ("events", "todos", "notes"):
        raise ValueError("未知业务类型")
    if identifier == "*":
        return [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY id")]
    if table == "events" and "-" in identifier:
        return [
            dict(r)
            for r in db.execute("SELECT * FROM events WHERE day=? ORDER BY start", (identifier,))
        ]
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
    return dict(row) if row else None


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
    def __init__(self, root, conversation="main"):
        self.cid = conversation
        self.source = ""
        self.page_context = None
        self.page_snapshot = None
        self.attachments = []
        self.sent_at = time.time()
        self.on_first = None
        self.on_activity = None
        self.activity = "preparing"
        self.day = ""
        self.links = set()
        self.changed = set()
        self.embedding_client = None
        self.reranker = None
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(root / "checkpoints.sqlite")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS conversations(
          id TEXT PRIMARY KEY,title TEXT NOT NULL,title_source TEXT NOT NULL,
          created REAL NOT NULL,updated REAL NOT NULL,revision INTEGER NOT NULL DEFAULT 0,summary TEXT NOT NULL DEFAULT '',
          through_seq INTEGER NOT NULL DEFAULT 0,active TEXT NOT NULL DEFAULT '{}');
        INSERT OR IGNORE INTO conversations(id,title,title_source,created,updated)
          VALUES('main','主对话','fixed',0,0);
        CREATE TABLE IF NOT EXISTS title_usage(conversation TEXT PRIMARY KEY,usage TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS web_turns(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, conversation TEXT NOT NULL DEFAULT 'main', source TEXT UNIQUE NOT NULL, day TEXT NOT NULL,
          request TEXT NOT NULL, reply TEXT, status TEXT NOT NULL, updated REAL NOT NULL,
          operations TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS web_sources(
          source TEXT NOT NULL, dependency TEXT NOT NULL, PRIMARY KEY(source,dependency));
        CREATE INDEX IF NOT EXISTS web_dependents ON web_sources(dependency);
        CREATE TABLE IF NOT EXISTS web_objects(
          source TEXT NOT NULL, object TEXT NOT NULL, version TEXT NOT NULL,
          PRIMARY KEY(source,object));
        CREATE TABLE IF NOT EXISTS web_stale(source TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS web_advice(
          source TEXT NOT NULL,signature TEXT NOT NULL,topics TEXT NOT NULL,boundary INTEGER NOT NULL,PRIMARY KEY(source,signature));
        CREATE TABLE IF NOT EXISTS web_advice_query(
          source TEXT PRIMARY KEY,model TEXT NOT NULL,vector BLOB NOT NULL);
        """)

        if not any(r[1] == "conversation" for r in self.db.execute("PRAGMA table_info(web_turns)")):
            self.db.executescript("""
            BEGIN IMMEDIATE;
            ALTER TABLE web_turns RENAME TO old_turns;
        CREATE TABLE IF NOT EXISTS web_turns(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, conversation TEXT NOT NULL DEFAULT 'main', source TEXT UNIQUE NOT NULL, day TEXT NOT NULL,
          request TEXT NOT NULL, reply TEXT, status TEXT NOT NULL, updated REAL NOT NULL,
          operations TEXT NOT NULL DEFAULT '[]');
            INSERT INTO web_turns SELECT seq,'main',source,day,request,reply,status,updated,operations FROM old_turns;
            DROP TABLE old_turns;
            UPDATE conversations SET (summary,through_seq,active)=(SELECT summary,through_seq,active FROM web_state) WHERE id='main';
            DROP TABLE web_state;
            COMMIT;
            """)
        if not any(r[1] == "sent_at" for r in self.db.execute("PRAGMA table_info(web_turns)")):
            self.db.execute("ALTER TABLE web_turns ADD COLUMN sent_at REAL")
        if not any(r[1] == "attachments" for r in self.db.execute("PRAGMA table_info(web_turns)")):
            self.db.execute(
                "ALTER TABLE web_turns ADD COLUMN attachments TEXT NOT NULL DEFAULT '[]'"
            )
        if not any(r[1] == "presentation" for r in self.db.execute("PRAGMA table_info(web_turns)")):
            self.db.execute(
                "ALTER TABLE web_turns ADD COLUMN presentation TEXT NOT NULL DEFAULT '{}'"
            )
        self.db.executescript("""
        CREATE INDEX IF NOT EXISTS conversation_seq ON web_turns(conversation,seq);
        CREATE TABLE IF NOT EXISTS web_messages(
          id INTEGER PRIMARY KEY AUTOINCREMENT,source TEXT NOT NULL,position INTEGER NOT NULL,
          role TEXT NOT NULL,content TEXT NOT NULL,meta TEXT NOT NULL DEFAULT '{}',
          UNIQUE(source,position));
        CREATE TRIGGER IF NOT EXISTS mirror_new_turn AFTER INSERT ON web_turns BEGIN
          INSERT INTO web_messages(source,position,role,content)
            SELECT NEW.source,0,'human',NEW.request WHERE NEW.request<>'';
          INSERT INTO web_messages(source,position,role,content)
            SELECT NEW.source,1,'ai',NEW.reply WHERE NEW.status='done' AND NEW.reply IS NOT NULL;
        END;
        CREATE TRIGGER IF NOT EXISTS mirror_final AFTER UPDATE OF status ON web_turns
          WHEN NEW.status='done' AND OLD.status='running' BEGIN
          INSERT INTO web_messages(source,position,role,content)
            SELECT NEW.source,coalesce(max(position),0)+1,'ai',NEW.reply FROM web_messages WHERE source=NEW.source;
        END;
        CREATE TRIGGER IF NOT EXISTS erase_turn AFTER DELETE ON web_turns BEGIN
          DELETE FROM web_messages WHERE source=OLD.source;
        END;
        CREATE TABLE IF NOT EXISTS web_migrations(name TEXT PRIMARY KEY);
        """)
        if not self.db.execute("SELECT 1 FROM web_migrations WHERE name='messages'").fetchone():
            with self.db:
                self.db.execute("""INSERT OR IGNORE INTO web_messages(source,position,role,content)
                SELECT source,0,'human',request FROM web_turns WHERE request<>''""")
                self.db.execute("""INSERT OR IGNORE INTO web_messages(source,position,role,content)
                SELECT source,1,'ai',reply FROM web_turns WHERE status='done' AND reply IS NOT NULL""")
                self.db.execute("INSERT OR IGNORE INTO web_migrations VALUES('messages')")
        migrate_checkpoints_db(self.db, lexicon=account_lexicon(self.root))
        migrate_legacy_exclusions(self.root, self.db)
        if not self.db.execute(
            "SELECT 1 FROM conversations WHERE id=?", (conversation,)
        ).fetchone():
            self.close()
            raise Conflict("对话不存在，请刷新列表")

    def _index_turn_fts(self, source: str, presentation: str = "{}") -> None:
        """Index all messages (human, ai, tool, digest entries) of a completed turn into web_messages_fts."""
        lex = account_lexicon(self.root)
        extra_titles = ""
        if presentation and presentation != "{}":
            try:
                pres = json.loads(presentation)
                titles = [
                    f"{e.get('title', '')} {e.get('summary', '')}"
                    for e in pres.get("entries") or []
                    if isinstance(e, dict)
                ]
                if titles:
                    extra_titles = " " + " ".join(titles)
            except ValueError:
                pass
        rows = self.db.execute(
            "SELECT id, content FROM web_messages WHERE source=? ORDER BY position",
            (source,),
        ).fetchall()
        for r in rows:
            body = (r["content"] or "") + extra_titles
            self.db.execute("DELETE FROM web_messages_fts WHERE rowid=?", (r["id"],))
            self.db.execute(
                "INSERT INTO web_messages_fts(rowid, tokens) VALUES(?, ?)",
                (r["id"], index_text(body, lexicon=lex)),
            )

    def store_turn_vector(self, source: str, model_id: str, vector: np.ndarray) -> None:
        """Persist a completed turn's vector into web_turn_vectors and web_turn_vec if still active."""
        row = self.db.execute(
            "SELECT seq, request, reply, presentation FROM web_turns WHERE source=? AND status='done'",
            (source,),
        ).fetchone()
        if not row:
            return
        red = load_redactions(self.root)
        if (
            source in self.revoked()
            or source in red["redacted_turns"]
            or source in red["pending_turns"]
        ):
            return
        payload = turn_index_payload(
            self.db, source, row["request"] or "", row["reply"] or "", row["presentation"] or "{}"
        )
        ver = text_version(payload)
        blob = vec_pack(vector)
        dim = int(vector.size)
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO web_turn_vectors(seq, source, model, dim, version, embedding) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (int(row["seq"]), source, model_id, dim, ver, blob),
            )
            active_model = get_meta(self.db, "active_model")
            active_dim = get_meta(self.db, "active_dim")
            if not active_model:
                set_meta(self.db, "active_model", model_id)
                set_meta(self.db, "active_dim", str(dim))
                active_model, active_dim = model_id, str(dim)
            if active_model == model_id and active_dim == str(dim):
                upsert_vec_row(self.db, "web_turn_vec", dim, int(row["seq"]), blob)

    def set_activity(self, value):
        if self.activity != value:
            self.activity = value
            if self.on_activity:
                self.on_activity(value)

    def create_side(self):
        cid = uuid4().hex
        now = time.time()
        with self.db:
            self.db.execute(
                "INSERT INTO conversations(id,title,title_source,created,updated) VALUES(?,'新旁聊','empty',?,?)",
                (cid, now, now),
            )
        return cid

    def delete_side(self):
        if self.cid == "main":
            raise Conflict("不能删除主对话")
        with self.db:
            seqs = [
                int(r[0])
                for r in self.db.execute(
                    "SELECT seq FROM web_turns WHERE conversation=?", (self.cid,)
                )
            ]
            mids = [
                (int(r[0]),)
                for r in self.db.execute(
                    "SELECT m.id FROM web_messages m JOIN web_turns t USING(source) WHERE t.conversation=?",
                    (self.cid,),
                )
            ]
            if mids:
                self.db.executemany("DELETE FROM web_messages_fts WHERE rowid=?", mids)
            if seqs:
                delete_vec_rows(self.db, "web_turn_vec", seqs)
            for table in (
                "web_sources",
                "web_stale",
                "web_objects",
                "web_advice",
                "web_advice_query",
                "web_turn_vectors",
                "redacted_turns",
            ):
                self.db.execute(
                    f"DELETE FROM {table} WHERE source IN (SELECT source FROM web_turns WHERE conversation=?)",
                    (self.cid,),
                )
            self.db.execute("DELETE FROM web_turns WHERE conversation=?", (self.cid,))
            self.db.execute("DELETE FROM title_usage WHERE conversation=?", (self.cid,))
            self.db.execute("DELETE FROM conversations WHERE id=?", (self.cid,))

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

    def removed_advice(self):
        red = load_redactions(self.root)
        return set(red["redacted_advice"])

    def history(self, before=None, *, after=None, anchor=None, day=None):
        """User-facing transcript: hides confirmed redactions; keeps pending-verification turns browsable."""
        revoked = self.revoked()
        red = load_redactions(self.root)
        # User can still manually browse pending_turns; only confirmed redacted turns/advice are masked.
        affected = self.affected(revoked | red["redacted_turns"] | red["redacted_advice"])
        pending_turns = set(red["pending_turns"])

        generated = files.outputs(self.root, self.cid)

        invalid = None

        def page(cursor, forward):
            nonlocal invalid
            clause = "seq>? ORDER BY seq" if forward else "seq<? ORDER BY seq DESC"
            rows = self.db.execute(
                "SELECT seq,source,request,reply,day,status,attachments,presentation FROM web_turns WHERE conversation=? AND "
                + clause,
                (self.cid, cursor),
            )
            turns = []
            for row in rows:
                if row["source"] in revoked or row["source"] in red["redacted_requests"]:
                    continue
                if len(turns) == 50:
                    return turns, turns[-1]["seq"]
                item = dict(row)
                item["kind"] = (
                    "digest"
                    if row["source"].startswith("digest:")
                    else "greeting"
                    if row["source"].startswith("greeting:")
                    else "chat"
                )
                src = item.pop("source")
                if src in affected:
                    item.update(reply=None, status="hidden")
                elif src in pending_turns:
                    item["pending_forget"] = True
                presentation = json.loads(item.pop("presentation"))
                if presentation.get("quote") and item["status"] == "done":
                    if invalid is None:
                        invalid = self.refresh(day or row["day"])
                    location = Location.model_validate(presentation["quote"])
                    original = locate(self, location, invalid)
                    if original:
                        text = original["request" if location.role == "user" else "reply"]
                        item["quote"] = {**location.model_dump(), "excerpt": text[:100]}
                if item["kind"] == "greeting" and item["status"] == "done":
                    item["choices"] = presentation.get("choices")
                item["attachments"] = [
                    f
                    for f in json.loads(item["attachments"])
                    if f["id"] not in red["redacted_attachments"]
                ]
                item["outputs"] = (
                    generated.get(row["source"], []) if item["status"] != "hidden" else []
                )
                turns.append(item)
            return turns, None

        if anchor is not None:
            older, prev = page(anchor, False)
            newer, nxt = page(anchor - 1, True)
            return {"turns": older[::-1] + newer, "next_before": prev, "next_after": nxt}
        if after is not None:
            turns, nxt = page(after, True)
            return {"turns": turns, "next_after": nxt}
        turns, prev = page(before if before is not None else 2**63 - 1, False)
        return {"turns": turns[::-1], "next_before": prev}

    def add_exchange(self, source, day, request, reply, *, presentation=None):
        pres_json = dump(presentation or {})
        with self.db:
            seq = self.db.execute(
                "INSERT INTO web_turns(conversation,source,day,request,reply,status,updated,presentation) VALUES(?,?,?,?,?,'done',?,?)",
                (self.cid, source, day, request, reply, time.time(), pres_json),
            ).lastrowid
            self._index_turn_fts(source, pres_json)
            return seq

    def sent_times(self, since):
        return (
            stamp
            for (stamp,) in self.db.execute(
                "SELECT sent_at FROM web_turns WHERE sent_at>=? AND request<>''", (since,)
            )
        )

    def digest_blocked(self):
        return bool(
            self.opening()
            or self.db.execute(
                "SELECT 1 FROM web_turns WHERE conversation='main' AND status='running'"
            ).fetchone()
        )

    def opening(self):
        row = self.db.execute(
            "SELECT seq,source,reply FROM web_turns WHERE conversation=? ORDER BY seq DESC LIMIT 1",
            (self.cid,),
        ).fetchone()
        if row and row["source"].startswith("greeting:"):
            return row

    @property
    def quote(self):
        return self.page_context.quoted_message if self.page_context else None

    def receipt(self, source, text):
        row = self.db.execute("SELECT * FROM web_turns WHERE source=?", (source,)).fetchone()
        if row is None:
            return None
        if (
            row["conversation"] != self.cid
            or row["request"] != text
            or json.loads(row["attachments"]) != self.attachments
            or json.loads(row["presentation"]).get("quote")
            != (self.quote.model_dump() if self.quote else None)
        ):
            raise Conflict("同一消息 ID 对应不同内容")
        red = load_redactions(self.root)
        blocked = self.affected(
            self.revoked()
            | red["redacted_turns"]
            | red["pending_turns"]
            | red["redacted_advice"]
            | red["pending_advice"]
        )
        if row["status"] != "done" or source in blocked:
            raise Conflict("消息正在处理、中断或已失效，请核对历史记录")
        return row["reply"]

    def begin(self, source, text, day):
        self.source = source
        if self.page_context:
            self.page_title = self.db.execute(
                "SELECT title FROM conversations WHERE id=?", (self.cid,)
            ).fetchone()[0]
        presentation = {}
        if self.quote:
            if not locate(self, self.quote, self.refresh(day)):
                raise Conflict("引用的消息已失效，请取消引用或重新选择")
            presentation["quote"] = self.quote.model_dump()
        self.advice = {}
        self.objects = {}
        with self.db:
            self.db.execute(
                "INSERT INTO web_turns(conversation,source,day,request,status,updated,sent_at,attachments,presentation) VALUES(?,?,?,?,'running',?,?,?,?)",
                (
                    self.cid,
                    source,
                    day,
                    text,
                    time.time(),
                    self.sent_at,
                    dump(self.attachments),
                    dump(presentation),
                ),
            )
            first = self.db.execute(
                "UPDATE conversations SET title=?,title_source='fallback',updated=? WHERE id=? AND title_source='empty'",
                (" ".join(text.split())[:20], time.time(), self.cid),
            ).rowcount
        if first and self.on_first:
            self.on_first(text)
        return self.restore(text, day)

    def last_advice(self):
        return {
            r[0]
            for r in self.db.execute(
                """SELECT signature FROM web_advice WHERE source=(
               SELECT source FROM web_turns WHERE conversation=? AND status='done' ORDER BY seq DESC LIMIT 1)""",
                (self.cid,),
            )
        }

    def last_advice_vector(self, model, shape):
        row = self.db.execute(
            """SELECT vector FROM web_advice_query WHERE model=? AND source=(
               SELECT source FROM web_turns WHERE conversation=? AND status='done' ORDER BY seq DESC LIMIT 1)
               AND source NOT IN (SELECT source FROM web_stale)""",
            (model, self.cid),
        ).fetchone()
        if row is None or not isinstance(row[0], bytes) or len(row[0]) != shape[0] * 4:
            return None
        vector = np.frombuffer(row[0], dtype=np.float32)
        return vector if np.isfinite(vector).all() else None

    def use_advice(self, item, model, vector):
        self.advice_query = (model, vector.astype(np.float32, copy=False).tobytes())
        self.advice[item.signature] = dump(
            sorted(topic_keys(" ".join(s.text for s in item.sources)))
        )
        for src in item.sources:
            if src.key.startswith(("fact:", "web:")):
                self.links.add(src.origin)
            else:
                self.objects[src.origin] = src.revision

    def observe_tool(self, name, args, value):
        if name == "calendar_list":
            self.calendar_candidates.update({e["id"]: e for e in value["events"]})
            self.objects["events:" + args["day"]] = version(value["events"])
        elif name == "todo_list":
            self.objects["todos:*"] = version(value["todos"])
        elif name == "note_search":
            # Only the note titles and excerpts were visible.
            for note in value["notes"]:
                self.objects[f"notes:{note['id']}"] = ""
        else:
            if name.startswith("calendar_"):
                self.calendar_candidates[value["id"]] = value
            table = {"calendar": "events", "todo": "todos", "note": "notes"}[name.split("_")[0]]
            self.objects[f"{table}:{value['id']}"] = version(value) if name != "note_save" else ""

    def _object_blocked(self, key: str, current) -> bool:
        if current is None:
            return True
        if isinstance(current, list):
            return False
        cur_ver = version(current)
        for mapping in (self.redacted_objects, self.pending_objects):
            vers = mapping.get(key)
            if vers and ("" in vers or cur_ver in vers):
                return True
        return False

    def refresh(self, day):
        """Compute assistant-side blocked turns via persisted tombstones & provenance (zero online topic_keys scans)."""
        revoked = self.revoked()
        red = load_redactions(self.root)
        self.redacted_turns = set(red["redacted_turns"])
        self.pending_turns = set(red["pending_turns"])
        self.redacted_attachments = set(red["redacted_attachments"])
        self.pending_attachments = set(red["pending_attachments"])
        self.redacted_titles = set(red["redacted_titles"])
        self.pending_titles = set(red["pending_titles"])
        self.redacted_objects = dict(red["redacted_objects"])
        self.pending_objects = dict(red["pending_objects"])
        # Keep boundary attribute for web_advice inserts.
        self.boundary = 0
        outdated = set()
        self.changed = set()
        path = self.root / "memory.sqlite"
        if path.exists():
            with closing(reader(path)) as db:
                row = db.execute("SELECT coalesce(max(id),0) FROM exclusions").fetchone()
                self.boundary = int(row[0]) if row else 0
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='expiry'").fetchone():
                    outdated.update(
                        row[0]
                        for row in db.execute(
                            "SELECT source FROM facts JOIN expiry ON id=fact_id WHERE until<=?1 UNION SELECT source FROM repetitions JOIN expiry USING(fact_id) WHERE until<=?1",
                            (time.time(),),
                        )
                    )
                outdated.update(
                    s
                    for (s,) in db.execute(
                        """WITH old AS (SELECT id,source FROM facts WHERE id NOT IN
                        (SELECT max(id) FROM facts GROUP BY key,scope))
                        SELECT source FROM old UNION SELECT source FROM repetitions WHERE fact_id IN (SELECT id FROM old)"""
                    )
                )
        path = self.root / "tools.sqlite"
        if path.exists():
            with closing(reader(path)) as db:
                db.row_factory = sqlite3.Row
                values = {}
                for source, key, fingerprint in self.db.execute(
                    "SELECT source,object,version FROM web_objects WHERE source NOT IN (SELECT source FROM web_stale)"
                ):
                    if key not in values:
                        values[key] = business(db, key)
                    current = values[key]
                    expired = key.startswith("events:") and (
                        key.split(":")[1] < day
                        if isinstance(current, list)
                        else current and current["day"] < day
                    )
                    if self._object_blocked(key, current):
                        if current is not None and version(current) in self.pending_objects.get(
                            key, set()
                        ):
                            self.pending_turns.add(source)
                        else:
                            outdated.add(source)
                    elif expired or (fingerprint and version(current) != fingerprint):
                        self.changed.add(source)
        if self.changed:
            outdated.update(
                s for (s,) in self.db.execute("SELECT source FROM web_advice") if s in self.changed
            )
        # Confirmed tombstones become permanently stale in web_stale.
        confirmed_invalid = self.affected(
            revoked | outdated | self.redacted_turns | red["redacted_advice"]
        )
        already = {r[0] for r in self.db.execute("SELECT source FROM web_stale")}
        if confirmed_invalid - already:
            with self.db:
                self.db.executemany(
                    "INSERT OR IGNORE INTO web_stale VALUES(?)",
                    [(s,) for s in confirmed_invalid - already],
                )
                self.db.executemany(
                    "UPDATE conversations SET summary='',revision=revision+1 WHERE id IN (SELECT conversation FROM web_turns WHERE source=?)",
                    [(v,) for v in confirmed_invalid - already],
                )
        # Pending tombstones block assistant references dynamically (WITHOUT writing to web_stale so
        # unrelated items can be cleanly restored once semantic verification finishes!).
        pending_blocked = self.affected(self.pending_turns | red["pending_advice"])
        if pending_blocked:
            with self.db:
                self.db.executemany(
                    "UPDATE conversations SET summary='',revision=revision+1 WHERE summary<>'' AND id IN (SELECT conversation FROM web_turns WHERE source=?)",
                    [(v,) for v in pending_blocked],
                )
        return already | confirmed_invalid | pending_blocked

    def restore(self, text, day):
        invalid = self.refresh(day)
        self.day = day
        self.viewed = []
        self.preview_pages = []
        outputs = files.outputs(self.root, self.cid)
        self.links = set()
        self.calendar_candidates = {}
        state = self.db.execute("SELECT * FROM conversations WHERE id=?", (self.cid,)).fetchone()
        self.revision = state["revision"]
        self.through = state["through_seq"]
        self.window = []
        messages = []
        blocked_att = self.redacted_attachments | self.pending_attachments
        rows = self.db.execute(
            """SELECT * FROM web_turns WHERE conversation=? AND seq>? AND status='done' ORDER BY seq""",
            (self.cid, self.through),
        ).fetchall()
        for row in rows:
            source = row["source"]
            if source in invalid:
                continue
            uploads = json.loads(row["attachments"])
            if any(f.get("id") in blocked_att for f in uploads):
                continue
            self.window.append(row["seq"])
            group = self.sequence(source)
            present(group, row, outputs.get(source), day)
            if row["presentation"] != "{}" and (
                quoted := json.loads(row["presentation"]).get("quote")
            ):
                location = Location.model_validate(quoted)
                if original := locate(self, location, invalid):
                    ref = describe(self, location, original, outputs)
                    group[0].additional_kwargs.setdefault("cards", []).insert(
                        0, {"quoted_message": ref}
                    )
                    group[0].content = "引用消息：" + dump(ref) + "\n" + group[0].text
            if source in self.changed:
                group[0].content = "【历史状态已变化，操作前重新查询】" + group[0].text
                messages.extend(group)
                continue
            for msg in group:
                if (
                    isinstance(msg, ToolMessage)
                    and msg.status == "success"
                    and msg.name in ("calendar_create", "calendar_update", "calendar_list")
                ):
                    value = json.loads(msg.text)
                    for event in value["events"] if msg.name == "calendar_list" else [value]:
                        if event["day"] >= day:
                            self.calendar_candidates[event["id"]] = event
            messages.extend(group)
        if self.page_context:
            self.page_snapshot = snapshot(self, invalid, outputs)
        if any(f["id"] in blocked_att for f in self.attachments):
            raise Conflict("附件已失效或正在核验")
        self.current_files = self.attachments
        active = self.live_objects(day, json.loads(state["active"]))
        return {
            "messages": messages,
            "active": active,
            "summary": state["summary"],
            "through": 0,
        }

    def live_objects(self, day, stored):
        path = self.root / "tools.sqlite"
        if not path.exists():
            return {}
        active = {}
        with closing(reader(path)) as db:
            db.row_factory = sqlite3.Row
            for kind, table in (("calendar", "events"), ("todo", "todos"), ("note", "notes")):
                if kind not in stored:
                    continue
                key = f"{table}:{stored[kind]['id']}"
                obj = business(db, key)
                if (
                    obj
                    and not self._object_blocked(key, obj)
                    and (kind != "calendar" or obj["day"] >= day)
                ):
                    active[kind] = {k: v for k, v in obj.items() if k != "body"}
        if "calendar" in active:
            self.calendar_candidates[active["calendar"]["id"]] = active["calendar"]
        return active

    def record_operation(self, source, name, op):
        with self.db:
            self.db.execute(
                "UPDATE web_turns SET operations=json_insert(operations,'$[#]',json_array(?,?)) WHERE source=?",
                (name, op, source),
            )

    def record_batch(self, source, reply, results):
        if [c["id"] for c in reply.tool_calls] != [m.tool_call_id for m in results]:
            raise Conflict("工具调用与结果不匹配")
        values = [
            ("ai", inspector.redact(reply.text), {"tool_calls": inspector.redact(reply.tool_calls)})
        ]
        values.extend(
            (
                "tool",
                inspector.redact(r.text),
                {"tool_call_id": r.tool_call_id, "name": r.name, "status": r.status},
            )
            for r in results
        )
        with self.db:
            pos = self.db.execute(
                "SELECT max(position) FROM web_messages JOIN web_turns USING(source) WHERE source=? AND conversation=? AND status='running'",
                (source, self.cid),
            ).fetchone()[0]
            if pos is None:
                raise Conflict("找不到当前对话的运行中请求")
            self.db.executemany(
                "INSERT INTO web_messages VALUES(NULL,?,?,?,?,?)",
                [
                    (source, pos + i, role, content, dump(meta))
                    for i, (role, content, meta) in enumerate(values, 1)
                ],
            )

    def sequence(self, source):
        result = []
        for r in self.db.execute(
            "SELECT m.* FROM web_messages m JOIN web_turns USING(source) WHERE source=? AND conversation=? AND status='done' ORDER BY position",
            (source, self.cid),
        ):
            cls = {"human": HumanMessage, "ai": AIMessage, "tool": ToolMessage}[r["role"]]
            result.append(
                cls(
                    r["content"],
                    id=source if not result else f"msg:{r['id']}",
                    additional_kwargs={"group": source, "message_id": r["id"]},
                    **json.loads(r["meta"]),
                )
            )
        return result

    def finish(self, result):
        source = result["source"]
        through = result["through"]
        last = self.window[through - 1] if through else self.through
        with self.db:
            self.db.execute(
                "UPDATE web_turns SET reply=?,status='done',updated=? WHERE source=?",
                (result["messages"][-1].text, time.time(), source),
            )
            row = self.db.execute(
                "SELECT presentation FROM web_turns WHERE source=?", (source,)
            ).fetchone()
            self._index_turn_fts(source, row[0] if row else "{}")
            self.db.execute(
                "UPDATE conversations SET summary=CASE WHEN revision=? THEN ? ELSE '' END,through_seq=?,active=?,updated=? WHERE id=?",
                (
                    self.revision,
                    result["summary"],
                    last,
                    dump(result["active"]),
                    time.time(),
                    self.cid,
                ),
            )
            self.db.executemany(
                "INSERT OR IGNORE INTO web_sources VALUES(?,?)",
                [
                    (source, s)
                    for s in self.links.union(result["dependencies"].get(source, []))
                    if s != source
                ],
            )
            self.db.executemany(
                "INSERT INTO web_advice VALUES(?,?,?,?)",
                [(source, key, tags, self.boundary) for key, tags in self.advice.items()],
            )
            # Only the last completed turn can be the target of a follow-up.
            self.db.execute(
                "DELETE FROM web_advice_query WHERE source IN (SELECT source FROM web_turns WHERE conversation=?)",
                (self.cid,),
            )
            if self.advice:
                self.db.execute(
                    "INSERT INTO web_advice_query VALUES(?,?,?)", (source, *self.advice_query)
                )
            self.db.executemany(
                "INSERT INTO web_objects VALUES(?,?,?)",
                [(source, key, v) for key, v in self.objects.items()],
            )

    def recover_all(self):
        for (cid,) in self.db.execute(
            "SELECT DISTINCT conversation FROM web_turns WHERE status='running'"
        ).fetchall():
            with closing(Timeline(self.root, cid)) as t:
                t.recover()

    def recover(self):
        for row in self.db.execute(
            "SELECT * FROM web_turns WHERE conversation=? AND status='running'", (self.cid,)
        ).fetchall():
            active = json.loads(
                self.db.execute(
                    "SELECT active FROM conversations WHERE id=?", (self.cid,)
                ).fetchone()[0]
            )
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
                self.db.execute(
                    "UPDATE conversations SET active=? WHERE id=?", (dump(active), self.cid)
                )
