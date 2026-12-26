"""LangGraph async persistence for CLI threads, scoped to one application account."""

import json
from uuid import uuid4

from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
    writes_sort_key,
)

from assistant.checkpoints import dao
from assistant.database.session import async_session


def _config(thread, namespace, key):
    return {"configurable": {"thread_id": thread, "checkpoint_ns": namespace, "checkpoint_id": key}}


class CheckpointSaver(BaseCheckpointSaver[str]):
    def __init__(self, root):
        super().__init__()
        self.root = root

    def get_next_version(self, current, channel):
        number = int(str(current).split(".", 1)[0]) if current is not None else 0
        return f"{number + 1:032}.{uuid4().hex}"

    async def aget_tuple(self, config):
        key = {"checkpoint_ns": "", **config["configurable"]}
        return await anext(self.alist({"configurable": key}, limit=1), None)

    async def alist(self, config, *, filter=None, before=None, limit=None):
        key = config["configurable"] if config else {}
        thread = str(key["thread_id"]) if "thread_id" in key else None
        ns = key.get("checkpoint_ns")
        async with async_session(self.root) as db:
            rows = await dao.checkpoints(
                db,
                thread,
                ns,
                get_checkpoint_id(config) if config else None,
                get_checkpoint_id(before) if before else None,
                None if filter else limit,
            )
            results = []
            for row in rows:
                if limit is not None and len(results) >= limit:
                    break
                metadata = json.loads(row["attributes"] or b"{}")
                if filter and any(metadata.get(k) != v for k, v in filter.items()):
                    continue
                tid, namespace, cid = row["thread_id"], row["checkpoint_ns"], row["checkpoint_id"]
                parent = row["parent_checkpoint_id"]
                pending = await dao.writes(db, tid, namespace, cid)
                pending.sort(key=lambda w: writes_sort_key(w["task_path"], w["task_id"], w["idx"]))
                results.append(
                    CheckpointTuple(
                        _config(tid, namespace, cid),
                        self.serde.loads_typed((row["type"], row["checkpoint"])),
                        metadata,
                        _config(tid, namespace, parent) if parent else None,
                        [
                            (
                                w["task_id"],
                                w["channel"],
                                self.serde.loads_typed((w["type"], w["value"])),
                            )
                            for w in pending
                        ],
                    )
                )
        for entry in results:
            yield entry

    async def aput(self, config, checkpoint, metadata, new_versions):
        key = config["configurable"]
        thread, ns, cid = str(key["thread_id"]), key.get("checkpoint_ns", ""), checkpoint["id"]
        encoding, body = self.serde.dumps_typed(checkpoint)
        fields = {
            "thread_id": thread,
            "checkpoint_ns": ns,
            "checkpoint_id": cid,
            "parent_checkpoint_id": key.get("checkpoint_id"),
            "type": encoding,
            "checkpoint": body,
            "attributes": json.dumps(
                get_checkpoint_metadata(config, metadata), ensure_ascii=False
            ).encode(),
        }
        async with async_session(self.root) as db:
            await dao.put_checkpoint(db, fields)
        return _config(thread, ns, cid)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        key = config["configurable"]
        rows = []
        for i, (channel, value) in enumerate(writes):
            encoding, body = self.serde.dumps_typed(value)
            rows.append(
                {
                    "thread_id": str(key["thread_id"]),
                    "checkpoint_ns": key.get("checkpoint_ns", ""),
                    "checkpoint_id": key["checkpoint_id"],
                    "task_id": task_id,
                    "task_path": task_path,
                    "idx": WRITES_IDX_MAP.get(channel, i),
                    "channel": channel,
                    "type": encoding,
                    "value": body,
                }
            )
        if rows:
            async with async_session(self.root) as db:
                await dao.put_writes(
                    db, rows, all(channel in WRITES_IDX_MAP for channel, _ in writes)
                )

    async def adelete_thread(self, thread_id):
        async with async_session(self.root) as db:
            await dao.delete_thread(db, thread_id)
