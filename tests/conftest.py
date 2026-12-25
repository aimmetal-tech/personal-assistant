import os

import numpy as np
import pytest


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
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
