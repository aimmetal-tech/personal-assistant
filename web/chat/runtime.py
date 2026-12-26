import asyncio
from contextlib import (
    ExitStack,
    closing,
    contextmanager,
)
from weakref import WeakValueDictionary

from assistant.conversations.timeline import Timeline
from assistant.database.session import exclusive


class ChatRuntime:
    def __init__(self):
        self._locks = WeakValueDictionary()
        self.slots = asyncio.Semaphore(4)
        self.pending = {}
        self._writers = {}

    def lock(self, uid, cid):
        return self._locks.setdefault((uid, cid), asyncio.Lock())

    def busy(self, uid, cid):
        return any(owner == uid and value == cid for (owner, _), (value, _) in self.pending.items())

    def active(self, uid):
        return any(owner == uid for owner, _ in self.pending)

    @contextmanager
    def writer(self, directory):
        # The memory worker probes this lock while any conversation is live.
        if directory not in self._writers:
            stack = ExitStack()
            stack.enter_context(exclusive(directory, "web"))
            self._writers[directory] = stack, 0
        stack, count = self._writers[directory]
        self._writers[directory] = stack, count + 1
        try:
            if not count:
                with closing(Timeline(directory)) as t:
                    t.recover_all()
            yield
        finally:
            stack, count = self._writers[directory]
            if count == 1:
                del self._writers[directory]
                stack.close()
            else:
                self._writers[directory] = stack, count - 1
