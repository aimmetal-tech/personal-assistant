import os

import numpy as np
import pytest
from sqlalchemy.engine import make_url


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    url = os.getenv("TEST_DATABASE_URL")
    if url and not (make_url(url).database or "").endswith("_test"):
        pytest.fail("TEST_DATABASE_URL 必须是独立的 *_test 数据库")
    # Never inherit a live database (including local .env defaults).
    monkeypatch.setenv("DATABASE_URL", url or "postgresql+psycopg://127.0.0.1:1/unconfigured_test")
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    for name in tuple(os.environ):
        if name.startswith("SITE_"):
            monkeypatch.delenv(name)
    monkeypatch.setattr("assistant.models.settings.CONFIG", tmp_path / "profile" / "config.json")
    monkeypatch.setattr("assistant.models.settings.ENV", tmp_path / ".env")
    monkeypatch.delenv("DASHSCOPE_INTENT_MODEL", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_BASE_URL", raising=False)


@pytest.fixture
def embeddings():
    class FixedEmbeddings:
        model = identity = "test"
        calls = ()

        async def embed(self, texts):
            return np.array([[1, 0]] * len(texts), dtype=np.float32)

    return FixedEmbeddings()
