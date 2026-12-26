from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet
from redis.asyncio import ConnectionPool
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from assistant.database.redis import redis_client

URL = "rediss://user:secret@cache.invalid:6380/1"
KEY = Fernet.generate_key().decode()


@pytest.mark.parametrize(
    "url,key", [("", ""), (URL, ""), ("", KEY)], ids=["disabled", "no-key", "no-url"]
)
async def test_requires_dedicated_pair(monkeypatch, url, key):
    monkeypatch.setenv("REDIS_URL", url)
    monkeypatch.setenv("REDIS_CACHE_ENCRYPTION_KEY", key)
    monkeypatch.setenv("APP_ENCRYPTION_KEY", KEY)
    monkeypatch.setattr(
        "assistant.database.engine._local_env",
        lambda: {"REDIS_URL": URL, "REDIS_CACHE_ENCRYPTION_KEY": KEY},
    )
    async with redis_client() as cache:
        assert cache is None


async def test_account_key_cannot_encrypt_cache(monkeypatch):
    monkeypatch.setenv("REDIS_URL", URL)
    monkeypatch.setenv("REDIS_CACHE_ENCRYPTION_KEY", KEY)
    monkeypatch.setenv("APP_ENCRYPTION_KEY", KEY)
    async with redis_client() as cache:
        assert cache is None


@pytest.mark.parametrize(
    "url,key",
    [
        (URL, "bad-secret"),
        (URL + "?socket_timeout=60", KEY),
        ("redis://:secret@host:invalid", KEY),
        ("redis:///1", KEY),
        ("redis://cache.invalid/secret", KEY),
    ],
    ids=["bad-key", "query", "bad-port", "no-host", "bad-db"],
)
async def test_bad_configuration_disables_cache(monkeypatch, caplog, url, key):
    monkeypatch.setenv("REDIS_URL", url)
    monkeypatch.setenv("REDIS_CACHE_ENCRYPTION_KEY", key)
    async with redis_client() as cache:
        assert cache is None
    assert "已停用缓存" in caplog.text
    assert "secret" not in caplog.text and key not in caplog.text


@pytest.mark.parametrize("local", [True, False])
async def test_lazy_client_and_cleanup(monkeypatch, local):
    config = {"REDIS_URL": URL, "REDIS_CACHE_ENCRYPTION_KEY": KEY}
    monkeypatch.setattr("assistant.database.engine._local_env", lambda: config)
    for name, value in config.items():
        if local:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    connect = AsyncMock(side_effect=AssertionError("unexpected Redis request"))
    disconnect = AsyncMock()
    monkeypatch.setattr(ConnectionPool, "get_connection", connect)
    monkeypatch.setattr(ConnectionPool, "disconnect", disconnect)
    with pytest.raises(ValueError, match="caller"):
        async with redis_client() as (client, cipher):
            assert Fernet(KEY).decrypt(cipher.encrypt(b"data")) == b"data"
            options = client.connection_pool.connection_kwargs
            assert options["db"] == 1
            assert options["protocol"] == 2
            assert options["decode_responses"] is False
            assert options["socket_connect_timeout"] == 0.2
            assert options["socket_timeout"] == 0.1
            assert options["retry"] == Retry(NoBackoff(), 0)
            raise ValueError("caller")
    connect.assert_not_awaited()
    disconnect.assert_awaited_once()
