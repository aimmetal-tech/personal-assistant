import asyncio
import json
from contextlib import (
    closing,
)

from assistant.conversations.timeline import Timeline


class Events:
    def __init__(self):
        self.listeners = {}

    def publish(self, directory, event):
        for queue in self.listeners.get(directory, ()):
            if queue.full():
                # A slow tab can resynchronize from the current snapshot.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait({"type": "sync", "history": "*"})
            queue.put_nowait(event)

    def conversations(self, uid, directory, t, runtime, titles):
        activities = {}
        for (owner, _), (conversation, running) in runtime.pending.items():
            if owner == uid:
                if running is None:
                    activities.setdefault(conversation, "queued")
                else:
                    activities[conversation] = running.activity
        return [
            {
                **dict(row),
                "pending": row["id"] in activities,
                "activity": activities.get(row["id"]),
                "titling": (directory, row["id"]) in titles.tasks,
            }
            for row in t.db.execute(
                "SELECT id,title FROM conversations ORDER BY id='main' DESC,updated DESC"
            )
        ]

    async def events(self, request, uid, directory):
        queue = asyncio.Queue(maxsize=64)
        group = self.listeners.setdefault(directory, set())
        group.add(queue)
        queue.put_nowait({"type": "sync", "history": "*"})
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), 15)
                except TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                if (
                    request.state.account is not None
                    and not request.state.accounts.execute(
                        "SELECT 1 FROM sessions WHERE digest=? AND user=? AND expires>unixepoch()",
                        (request.state.session, uid),
                    ).fetchone()
                ):
                    return
                if event["type"] == "sync":
                    with closing(Timeline(directory)) as timeline:
                        event = {
                            **event,
                            "rows": self.conversations(
                                uid,
                                directory,
                                timeline,
                                request.app.state.chat,
                                request.app.state.titles,
                            ),
                        }
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                if event["type"] == "reset":
                    return
        finally:
            group.remove(queue)
            if not group:
                del self.listeners[directory]
