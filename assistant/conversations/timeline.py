"""Durable web turns. Graph node snapshots never become the user's transcript."""

import hashlib
import json
import time
from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import numpy as np
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from assistant import AssistantError
from assistant.context.messages import dump
from assistant.conversations import dao
from assistant.conversations.dao import save_generated_title
from assistant.conversations.dto import CompletedTurnDTO
from assistant.conversations.page import Location, locate, resolve_references, snapshot
from assistant.conversations.presentation import present
from assistant.database import StorageError
from assistant.database.session import account_id, session
from assistant.documents import dao as documents
from assistant.documents import files
from assistant.inspection import traces as inspector
from assistant.mcp_server import dao as tools
from assistant.memory import dao as memory
from assistant.memory.facts import topic_keys
from assistant.memory.visibility import (
    dependent_sources,
    empty_visibility,
    load_redactions,
    visibility,
)

__all__ = ["Conflict", "Timeline", "save_generated_title", "today", "version"]


def today():
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def version(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def business_objects(db, keys):
    grouped = defaultdict(set)
    for key in keys:
        table, identifier = key.split(":", 1)
        if table not in ("events", "todos", "notes"):
            raise ValueError("未知业务类型")
        grouped[table].add(identifier)
    result = {}
    for table, identifiers in grouped.items():
        days = {day: [] for day in identifiers if table == "events" and "-" in day}
        ids = identifiers - days.keys() - {"*"}
        rows = tools.linked_items(
            db, table, [int(i) for i in ids], days, all_rows="*" in identifiers
        )
        if "*" in identifiers:
            result[f"{table}:*"] = rows
        if ids:
            by_id = {row["id"]: row for row in rows}
            for identifier in ids:
                result[f"{table}:{identifier}"] = by_id.get(int(identifier))
        if days:
            for row in rows:
                if row["day"] in days:
                    days[row["day"]].append(row)
            for day, events in days.items():
                result[f"events:{day}"] = sorted(events, key=lambda r: r["start"])
    return result


class Conflict(AssistantError):
    """The client must reconcile this request with the timeline."""


@dataclass(frozen=True, slots=True)
class _LinkedVersion:
    tools_revision: int | None
    fingerprint: str | None
    listing: bool
    event_day: str | None


class Timeline:
    def __init__(self, root, conversation="main", *, short_term=None):
        if short_term is not None and (short_term.owner, short_term.cid) != (
            account_id(root),
            conversation,
        ):
            raise ValueError("短期记忆与当前账号或对话不匹配")
        self.short_term = short_term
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
        self._linked = None
        self.recall_inputs = None
        if not dao.ensure(root, conversation):
            raise Conflict("对话不存在，请刷新列表")

    @contextmanager
    def turn_reads(self):
        """Keep derived data only for the duration of one serialized Web turn."""
        self._linked = {}
        self.recall_inputs = {}
        try:
            yield
        finally:
            self.recall_inputs.clear()
            self._linked = None
            self.recall_inputs = None

    def allows_advice_from_page(self):
        page = self.page_context
        if page and page.quoted_message:
            quote = page.quoted_message
            latest = dao.latest(self.root, self.cid, done=True)
            last = latest["seq"] if latest else None
            if quote.role != "assistant" or quote.seq != last:
                return False
        elif page and (page.last_preview or not page.at_latest):
            return False
        return True

    async def index_completed_turn(self, source, day):
        """Return False only on a deferred vector write. Refresh errors still propagate."""
        client = self.embedding_client
        if client is None or source in self.refresh(day):
            return True
        try:
            payload = dao.payload(self.root, source)
            if payload:
                vec = (await client.embed([payload[:2400]]))[0]
                self.store_turn_vector(source, client.identity, vec)
        except (
            AssistantError,
            ValueError,
            TypeError,
            RuntimeError,
            StorageError,
            httpx.HTTPError,
            OSError,
        ):
            return False
        return True

    def store_turn_vector(self, source: str, model_id: str, vector: np.ndarray) -> None:
        dao.store_vector(self.root, source, model_id, vector)

    def set_activity(self, value):
        if self.activity != value:
            self.activity = value
            if self.on_activity:
                self.on_activity(value)

    def conversations(self):
        return dao.conversations(self.root)

    def rename(self, title):
        dao.rename(self.root, self.cid, title)

    def reply_status(self, source):
        return dao.reply_status(self.root, self.cid, source)

    def create_side(self):
        cid = uuid4().hex
        dao.create_side(self.root, cid, time.time())
        return cid

    def delete_side(self):
        if self.cid == "main":
            raise Conflict("不能删除主对话")
        dao.delete_side(self.root, self.cid)

    def close(self):
        self.on_activity = None
        self.on_first = None

    def affected(self, revoked):
        with session(self.root) as db:
            return dependent_sources(db, revoked)

    def removed_advice(self):
        red = load_redactions(self.root)
        return set(red["redacted_advice"])

    def history(self, before=None, *, after=None, anchor=None, day=None, trace_ids=None):
        """User-facing transcript: hides confirmed redactions; keeps pending-verification turns browsable."""
        with session(self.root) as db:
            revoked = memory.revoked_sources(db)
            red = visibility(db)
            affected = dependent_sources(
                db, revoked | red["redacted_turns"] | red["redacted_advice"]
            )
            generated = documents.outputs(db, self.cid)
            hidden = revoked | red["redacted_requests"]
            if anchor is not None:
                older_rows = dao.page(db, self.cid, anchor, False, hidden)
                newer_rows = dao.page(db, self.cid, anchor - 1, True, hidden)
            else:
                cursor = after if after is not None else before
                rows = dao.page(
                    db,
                    self.cid,
                    cursor if cursor is not None else 2**63 - 1,
                    after is not None,
                    hidden,
                )
        pending_turns = red["pending_turns"]
        invalid = None

        def page(rows):
            nonlocal invalid
            turns = []
            for row in rows:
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
                if trace_ids and item["status"] == "done" and src in trace_ids:
                    item["trace_id"] = trace_ids[src]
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
            older, prev = page(older_rows)
            newer, nxt = page(newer_rows)
            return {"turns": older[::-1] + newer, "next_before": prev, "next_after": nxt}
        if after is not None:
            turns, nxt = page(rows)
            return {"turns": turns, "next_after": nxt}
        turns, prev = page(rows)
        return {"turns": turns[::-1], "next_before": prev}

    def add_exchange(self, source, day, request, reply, *, presentation=None):
        pres_json = dump(presentation or {})
        seq, _ = dao.add_turn(self.root, self.cid, source, day, request, pres_json, reply=reply)
        return seq

    def linked_file(self, fid, links):
        """Resolve a current upload/output or a file actually published in a surviving turn."""
        if not isinstance(fid, str):
            raise AssistantError("文件 ID 无效")
        row = files.get(self.root, self.cid, fid)
        invalid = self.refresh(self.day)
        blocked_att = self.redacted_attachments | self.pending_attachments
        if fid in blocked_att:
            raise AssistantError("文件引用已失效")
        if row["source"] == self.source or any(f["id"] == fid for f in self.attachments):
            with session(self.root) as db:
                current = dao.by_source(db, self.source)
            if current and current["conversation"] == self.cid and current["status"] == "running":
                return row
        for src in dao.file_sources(self.root, self.cid, row["source"], fid):
            if src not in invalid:
                links.add(src)
                return row
        raise AssistantError("文件引用已失效")

    def sent_times(self, since):
        return dao.sent_times(self.root, since)

    def digest_blocked(self):
        return bool(self.opening() or "main" in dao.running_ids(self.root))

    def opening(self):
        row = dao.latest(self.root, self.cid)
        if row and row["source"].startswith("greeting:"):
            return row

    @property
    def quote(self):
        return self.page_context.quoted_message if self.page_context else None

    def receipt(self, source, text):
        with session(self.root) as db:
            row = dao.by_source(db, source)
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
            red = visibility(db)
            blocked = dependent_sources(
                db,
                memory.revoked_sources(db)
                | red["redacted_turns"]
                | red["pending_turns"]
                | red["redacted_advice"]
                | red["pending_advice"],
            )
        if row["status"] != "done" or source in blocked:
            raise Conflict("消息正在处理、中断或已失效，请核对历史记录")
        return row["reply"]

    def begin(self, source, text, day):
        self.start_turn(source, text, day)
        return self.restore(text, day)

    def start_turn(self, source, text, day):
        self.source = source
        if self.page_context:
            self.page_title = dao.title(self.root, self.cid)
        presentation = {}
        if self.quote:
            if not locate(self, self.quote, self.refresh(day)):
                raise Conflict("引用的消息已失效，请取消引用或重新选择")
            presentation["quote"] = self.quote.model_dump()
        self.advice = {}
        self.objects = {}
        _, first = dao.add_turn(
            self.root,
            self.cid,
            source,
            day,
            text,
            dump(presentation),
            attachments=dump(self.attachments),
            sent_at=self.sent_at,
        )
        if first and self.on_first:
            self.on_first(text)

    def last_advice(self):
        return dao.advice(self.root, self.cid)

    def last_advice_vector(self, model, shape):
        raw = dao.advice(self.root, self.cid, model)
        if raw is None or len(raw) != shape[0] * 4:
            return None
        vector = np.frombuffer(raw, dtype=np.float32)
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

    def _object_blocked(self, key, revision):
        if revision is None:
            return True
        for mapping in (self.redacted_objects, self.pending_objects):
            vers = mapping.get(key)
            if vers and ("" in vers or revision in vers):
                return True
        return False

    def _linked_versions(self, db, links):
        if not links:
            return {}
        stamp = links[0].tools_revision
        known = self._linked if self._linked is not None else {}
        keys = {row.object for row in links}
        missing = [key for key in keys if key not in known or known[key].tools_revision != stamp]
        for key, row in business_objects(db, missing).items():
            listing = isinstance(row, list)
            date = None
            if key.startswith("events:"):
                date = key.split(":", 1)[1] if listing else row and row["day"]
            known[key] = _LinkedVersion(
                stamp, version(row) if row is not None else None, listing, date
            )
        return known

    def refresh(self, day):
        """Compute assistant-side blocked turns via persisted tombstones & provenance (zero online topic_keys scans)."""
        with session(self.root) as db:
            invalid, _ = self._refresh(db, day)
            return invalid

    def _refresh(self, db, day, window=None):
        self.boundary, outdated, direct = dao.refresh_inputs(db, time.time(), self.cid, window)
        red = empty_visibility() if direct is not None else visibility(db)
        self.redacted_turns = set(red["redacted_turns"])
        self.pending_turns = set(red["pending_turns"])
        self.redacted_attachments = set(red["redacted_attachments"])
        self.pending_attachments = set(red["pending_attachments"])
        self.redacted_titles = set(red["redacted_titles"])
        self.pending_titles = set(red["pending_titles"])
        self.redacted_objects = dict(red["redacted_objects"])
        self.pending_objects = dict(red["pending_objects"])
        self.changed = set()
        if direct is not None:
            return set(), direct
        links = dao.current_objects(db)
        revisions = self._linked_versions(db, links)
        for link in links:
            current = revisions[link.object]
            expired = current.event_day is not None and current.event_day < day
            if not current.listing and self._object_blocked(link.object, current.fingerprint):
                if current.fingerprint in self.pending_objects.get(link.object, set()):
                    self.pending_turns.add(link.source)
                else:
                    outdated.add(link.source)
            elif expired or (link.version and current.fingerprint != link.version):
                self.changed.add(link.source)
        if self.changed:
            outdated.update(memory.advice_sources(db, self.changed))
        confirmed = dependent_sources(db, outdated | self.redacted_turns | red["redacted_advice"])
        pending = dependent_sources(db, self.pending_turns | red["pending_advice"])
        return dao.invalidate(db, confirmed, pending), None

    async def restore_async(self, text, day):
        if self.short_term is None:
            return self.restore(text, day)
        window = await self.short_term.read()
        return self._restore(text, day, window)

    def restore(self, text, day):
        return self._restore(text, day, None)

    def _restore(self, text, day, window):
        with session(self.root) as db:
            invalid, state = self._refresh(db, day, window)
            if state is None:
                outputs = documents.outputs(db, self.cid)
                state, rows, groups = dao.restore(db, self.cid, window, invalid=invalid)
            else:
                outputs = {}
                rows, groups = window.rows, window.groups
            quotes, refs = resolve_references(self, db, rows, groups, invalid, outputs)
            first_turn = dao.first_source(db, self.cid) if self.page_context and invalid else None
        self.day = day
        self.viewed = []
        self.preview_pages = []
        self.links = set()
        self.calendar_candidates = {}
        self.revision = state["revision"]
        self.through = state["through_seq"]
        self.window = []
        messages = []
        blocked_att = self.redacted_attachments | self.pending_attachments
        for row in rows:
            source = row["source"]
            if source in invalid:
                continue
            uploads = json.loads(row["attachments"])
            if any(f.get("id") in blocked_att for f in uploads):
                continue
            self.window.append(row["seq"])
            group = self._decode_sequence(source, groups[source])
            present(group, row, outputs.get(source), day)
            if target := refs.get(quotes.get(row["seq"])):
                ref = target[1]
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
            self.page_snapshot = snapshot(self, invalid, outputs, refs, first_turn)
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
        active = {}
        if not stored:
            return active
        with session(self.root) as db:
            for kind, table in (("calendar", "events"), ("todo", "todos"), ("note", "notes")):
                if kind not in stored:
                    continue
                key = f"{table}:{stored[kind]['id']}"
                obj = tools.find(db, table, int(stored[kind]["id"]))
                if (
                    obj
                    and not self._object_blocked(key, version(obj))
                    and (kind != "calendar" or obj["day"] >= day)
                ):
                    active[kind] = {k: v for k, v in obj.items() if k != "body"}
        if "calendar" in active:
            self.calendar_candidates[active["calendar"]["id"]] = active["calendar"]
        return active

    def record_operation(self, source, name, op):
        if not dao.append_operation(self.root, self.cid, source, name, op):
            raise Conflict("找不到当前对话的运行中请求")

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
        if not dao.append_batch(
            self.root,
            self.cid,
            source,
            [(role, content, dump(meta)) for role, content, meta in values],
        ):
            raise Conflict("找不到当前对话的运行中请求")

    def sequence(self, source):
        return self._decode_sequence(source, dao.messages(self.root, self.cid, source))

    @staticmethod
    def _decode_sequence(source, rows):
        result = []
        for r in rows:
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

    async def finish_async(self, result):
        group = self.finish(result)
        if group is not None:
            await self.short_term.write_completed(*group)

    def finish(self, result):
        source = result["source"]
        through = result["through"]
        last = self.window[through - 1] if through else self.through
        data = CompletedTurnDTO(
            source=source,
            reply=result["messages"][-1].text,
            revision=self.revision,
            summary=result["summary"],
            through_seq=last,
            active=dump(result["active"]),
            dependencies=self.links.union(result["dependencies"].get(source, [])) - {source},
            advice=self.advice,
            boundary=self.boundary,
            query=self.advice_query if self.advice else None,
            objects=self.objects,
        )
        saved, group = dao.finish(
            self.root,
            self.cid,
            data,
            capture=self.short_term is not None and not self.short_term.failed,
        )
        if not saved:
            raise Conflict("找不到当前对话的运行中请求")
        return group

    def recover_all(self):
        for cid in dao.running_ids(self.root):
            with closing(Timeline(self.root, cid)) as t:
                t.recover()

    def recover(self):
        with session(self.root) as db:
            for row in dao.interrupted(db, self.cid):
                active = dao.active(db, self.cid)
                done = []
                for name, key in dict.fromkeys(map(tuple, json.loads(row["operations"]))):
                    receipt = tools.receipt(db, key)
                    if receipt:
                        record = json.loads(receipt["result"])
                        done.append(f"{name} #{record['id']}")
                        active[name.split("_")[0]] = record
                reply = "本轮已中断，请核对记录后再继续。"
                if done:
                    reply += "已确认写入 " + "、".join(done) + "。请只补未完成的步骤。"
                dao.interrupt(db, self.cid, row["seq"], reply, dump(active))
