import numpy as np
import pytest


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    monkeypatch.setattr("assistant.settings.CONFIG", tmp_path / "profile" / "config.json")


@pytest.fixture
def embeddings():
    class FixedEmbeddings:
        model = identity = "test"
        calls = ()

        async def embed(self, texts):
            return np.array([[1, 0]] * len(texts), dtype=np.float32)

    return FixedEmbeddings()
