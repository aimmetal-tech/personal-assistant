import asyncio
import json
import sqlite3
from contextlib import (
    closing,
)

from assistant.models.errors import SERVICE_ERRORS
from web.onboarding import profile


class Titles:
    def __init__(self, publish):
        self.tasks = {}
        self.slots = asyncio.Semaphore(4)
        self.publish = publish

    async def generate(self, directory, cid, settings, text):
        try:
            async with self.slots:
                title, usage = await profile.conversation_title(settings, text)
        except SERVICE_ERRORS:
            return
        with closing(sqlite3.connect(directory / "checkpoints.sqlite")) as db, db:
            db.execute(
                "INSERT INTO title_usage SELECT id,? FROM conversations WHERE id=?",
                (json.dumps(usage), cid),
            )
            if title:
                db.execute(
                    "UPDATE conversations SET title=?,title_source='model' WHERE id=? AND title_source='fallback'",
                    (title, cid),
                )

    def schedule(self, directory, cid, settings, text):
        key = (directory, cid)
        task = asyncio.create_task(self.generate(directory, cid, settings, text))
        self.tasks[key] = task

        def done(_):
            self.tasks.pop(key)
            self.publish(directory, {"type": "sync"})

        task.add_done_callback(done)
        self.publish(directory, {"type": "sync"})
