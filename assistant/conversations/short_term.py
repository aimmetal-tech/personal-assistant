"""Optional encrypted cache of complete, immutable Web message groups."""

import asyncio
import hashlib
import json
import logging

from cryptography.fernet import InvalidToken
from pydantic import ValidationError
from redis.exceptions import RedisError

from assistant.conversations import dao
from assistant.conversations.dto import CachedGroup, HistoryWindow
from assistant.database import StorageError
from assistant.database.redis import delete_matching, set_expiring
from assistant.database.session import account_id

TTL = 1800
MAX_BYTES = 256 * 1024
MAX_GROUPS = 64
logger = logging.getLogger(__name__)


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class ShortTerm:
    def __init__(self, client, cipher, root, cid, instance):
        self.client = client
        self.cipher = cipher
        self.root = root
        self.cid = cid
        self.owner = account_id(root)
        slot = f"{_digest(self.owner)}:{_digest(cid)}"
        self.instance = _digest(instance)
        self.prefix = f"da:v1:{{{slot}}}:turn:{self.instance}:"
        self.hits = self.misses = 0
        self.failed = False
        self.read_privacy = None

    def _key(self, privacy, seq, source, updated):
        return f"{self.prefix}{privacy or 0}:{seq}:{_digest(source)}:{updated.hex()}"

    def _decode(self, key, ref, token):
        if not token or len(token) > MAX_BYTES:
            return None
        try:
            raw = self.cipher.decrypt(token, ttl=TTL)
            group = CachedGroup.model_validate_json(raw)
            if (group.key, group.seq, group.source, group.updated) != (
                key,
                ref.seq,
                ref.source,
                ref.updated,
            ):
                return None
            if (
                not group.messages
                or group.messages[-1].role != "ai"
                or group.messages[-1].content != group.reply
                or (
                    group.request
                    and (
                        group.messages[0].role != "human"
                        or group.messages[0].content != group.request
                    )
                )
            ):
                return None
            for i, msg in enumerate(group.messages, start=0 if group.request else 1):
                if (
                    msg.source != ref.source
                    or msg.position != i
                    or not isinstance(json.loads(msg.meta), dict)
                ):
                    return None
            if not isinstance(json.loads(group.attachments), list) or not isinstance(
                json.loads(group.presentation), dict
            ):
                return None
            return group.model_dump()
        except (InvalidToken, ValidationError, json.JSONDecodeError):
            return None

    async def _populate(self, sources):
        privacy, rows, groups = dao.cache_groups(self.root, self.cid, sources)
        return await self._store(privacy, rows, groups)

    async def _store(self, privacy, rows, groups):
        found = {}
        entries = {}
        for row in rows:
            source = row["source"]
            messages = groups[source]
            if not messages:
                continue
            key = self._key(privacy, row["seq"], source, row["updated"])
            record = {k: row[k] for k in CachedGroup.model_fields if k not in {"messages", "key"}}
            record.update(key=key, messages=messages)
            found[key] = record
            raw = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()
            if len(raw) > MAX_BYTES:
                continue
            token = self.cipher.encrypt(raw)
            if len(token) <= MAX_BYTES:
                entries[key] = token
        await set_expiring(self.client, entries, TTL)
        return found

    def _disable(self, error):
        self.failed = True
        logger.warning("本轮短期记忆缓存不可用 %s", type(error).__name__)

    async def read(self):
        self.failed = False
        try:
            refs = dao.window_manifest(self.root, self.cid, MAX_GROUPS + 1)
            self.read_privacy = refs[0].privacy if refs else None
            if not refs or len(refs) > MAX_GROUPS:
                return None
            keys = [self._key(r.privacy, r.seq, r.source, r.updated) for r in refs]
            tokens = await self.client.mget(keys)
            entries = {}
            missing = []
            for key, ref, token in zip(keys, refs, tokens, strict=True):
                record = self._decode(key, ref, token)
                if record is None:
                    missing.append(ref.source)
                else:
                    entries[key] = record
            self.hits += len(entries)
            self.misses += len(missing)
            if missing:
                entries.update(await self._populate(missing))
            rows = [entries[key] for key in keys if key in entries]
            omitted = {
                ref.source for ref, key in zip(refs, keys, strict=True) if key not in entries
            }
            groups = {r["source"]: r.pop("messages") for r in rows}
            head = refs[0]
            return HistoryWindow(
                head.through_seq, head.checkpoints, head.privacy, rows, groups, omitted
            )
        except (RedisError, OSError, StorageError) as error:
            self._disable(error)
            return None

    async def publish(self, source):
        if self.failed:
            return
        try:
            await self._populate([source])
        except (RedisError, OSError, StorageError) as error:
            self._disable(error)

    async def write_completed(self, privacy, row, messages):
        # A concurrent forget may have invalidated the context used to generate this answer.
        if self.failed or privacy != self.read_privacy:
            return
        try:
            await self._store(privacy, [row], {row["source"]: messages})
        except (RedisError, OSError) as error:
            self._disable(error)

    async def purge(self, *, account=False):
        # The PostgreSQL delete/instance change is already committed before cleanup.
        try:
            async with asyncio.timeout(0.5):
                pattern = (
                    f"da:v1:{{{_digest(self.owner)}:*}}:turn:{self.instance}:*"
                    if account
                    else self.prefix + "*"
                )
                await delete_matching(self.client, pattern)
        except (RedisError, OSError) as error:
            self._disable(error)
