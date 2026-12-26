import logging
import os
import re
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from assistant.database import engine


async def set_expiring(client, entries, ttl):
    async with client.pipeline(transaction=False) as pipe:
        for key, token in entries.items():
            pipe.set(key, token, ex=ttl)
        if entries:
            await pipe.execute()


async def delete_matching(client, pattern):
    async with client.pipeline(transaction=False) as pipe:
        async for key in client.scan_iter(match=pattern, count=128):
            pipe.delete(key)
            if len(pipe) >= 128:
                await pipe.execute()
        if len(pipe):
            await pipe.execute()


@asynccontextmanager
async def redis_client():
    config = os.environ
    if "REDIS_URL" not in config and "REDIS_CACHE_ENCRYPTION_KEY" not in config:
        config = engine._local_env()
    url = config.get("REDIS_URL")
    key = config.get("REDIS_CACHE_ENCRYPTION_KEY")
    if not url or not key:
        yield None
        return

    try:
        if key == os.environ.get("APP_ENCRYPTION_KEY") or key == config.get("APP_ENCRYPTION_KEY"):
            raise ValueError
        endpoint = urlsplit(url)
        # redis-py lets URL query parameters override client options.
        if (
            endpoint.scheme not in {"redis", "rediss"}
            or not endpoint.hostname
            or endpoint.port == 0
            or endpoint.query
            or endpoint.fragment
            or not re.fullmatch(r"/?[0-9]*", endpoint.path)
        ):
            raise ValueError
        cipher = Fernet(key)
        client = Redis.from_url(
            url,
            protocol=2,
            decode_responses=False,
            socket_connect_timeout=0.2,
            socket_timeout=0.1,
            retry=Retry(NoBackoff(), 0),
        )
    except ValueError:
        logging.getLogger(__name__).warning("Redis 缓存配置无效，已停用缓存")
        yield None
        return

    async with client:
        yield client, cipher
