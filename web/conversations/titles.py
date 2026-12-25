import asyncio

from assistant.conversations.timeline import save_generated_title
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
        save_generated_title(directory, cid, title, usage)

    def schedule(self, directory, cid, settings, text):
        key = (directory, cid)
        task = asyncio.create_task(self.generate(directory, cid, settings, text))
        self.tasks[key] = task

        def done(_):
            self.tasks.pop(key)
            self.publish(directory, {"type": "sync"})

        task.add_done_callback(done)
        self.publish(directory, {"type": "sync"})
