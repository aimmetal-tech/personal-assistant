import asyncio
import os
from contextlib import asynccontextmanager
from functools import lru_cache

from dotenv import dotenv_values
from sqlalchemy import URL, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool


@lru_cache(maxsize=1)
def _local_env():
    return dotenv_values(".env", interpolate=False)


def database_url(*, migration=False):
    key = "MIGRATION_DATABASE_URL" if migration else "DATABASE_URL"
    if key in os.environ:
        url = make_url(os.environ[key])
    else:
        password_key = "POSTGRES_PASSWORD" if migration else "APP_DB_PASSWORD"
        password = os.environ.get(password_key) or _local_env().get(password_key)
        if not password:
            raise RuntimeError(f"请设置 {key} 或本地 {password_key}")
        port = int(os.environ.get("POSTGRES_PORT") or _local_env().get("POSTGRES_PORT") or "5432")
        url = URL.create(
            "postgresql+psycopg",
            username="da_owner" if migration else "da_app",
            password=password,
            host="127.0.0.1",
            port=port,
            database="assistant",
        )
    if url.get_backend_name() != "postgresql":
        raise ValueError("DATABASE_URL 必须指向 PostgreSQL")
    return url


@lru_cache(maxsize=4)
def sync_engine(url, *, dedicated=False):
    options = {"poolclass": NullPool} if dedicated else {"pool_size": 3, "max_overflow": 3}
    return create_engine(url.set(drivername="postgresql+psycopg"), hide_parameters=True, **options)


def _async_engine(url, **options):
    return create_async_engine(
        url.set(drivername="postgresql+asyncpg"),
        hide_parameters=True,
        connect_args={"server_settings": {"jit": "off"}},
        **options,
    )


@lru_cache(maxsize=2)
def _unpooled(url):
    return _async_engine(url, poolclass=NullPool)


# Lifespan and HTTP requests are sibling tasks. Only share connections within their event loop.
_pools = {}


def async_engine(url):
    pool = _pools.get((asyncio.get_running_loop(), url))
    return pool[0] if pool else _unpooled(url)


@asynccontextmanager
async def pooled_connections():
    url = database_url()
    key = asyncio.get_running_loop(), url
    if key not in _pools:
        _pools[key] = (_async_engine(url, pool_size=3, max_overflow=3), 0)
    engine, users = _pools[key]
    _pools[key] = engine, users + 1
    try:
        yield
    finally:
        _, users = _pools[key]
        if users == 1:
            del _pools[key]
            await engine.dispose()
        else:
            _pools[key] = engine, users - 1
