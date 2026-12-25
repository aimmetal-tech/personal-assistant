import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import httpx
import numpy as np
import pytest

from assistant.memory.facts import Fact, Memory
from assistant.models.embeddings import Embeddings, embedding_client
from evals.longmemeval import cached_vectors, measure


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.setenv("EMBEDDING_BASE_URL", "https://example.org/v1/")
    monkeypatch.setenv("EMBEDDING_API_KEY", "test-credential")
    monkeypatch.setenv("EMBEDDING_MODEL", "example-model")


async def test_ollama_default(monkeypatch):
    for suffix in ("BASE_URL", "API_KEY", "MODEL"):
        monkeypatch.delenv("EMBEDDING_" + suffix, raising=False)

    def local(request):
        assert str(request.url) == "http://127.0.0.1:11434/api/embed"
        assert "authorization" not in request.headers
        assert json.loads(request.content) == {
            "input": ["测试"],
            "model": "qwen3-embedding:0.6b",
            "truncate": False,
        }
        return httpx.Response(200, json={"embeddings": [[3, 4]]})

    async with embedding_client(transport=httpx.MockTransport(local)) as client:
        assert client.identity == "qwen3-embedding:0.6b"
        np.testing.assert_allclose(await client.embed(["测试"]), [[0.6, 0.8]])


async def test_legacy_cache_keeps_ollama_dimensions_on_upgrade():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"embeddings": [[1, 0, 0]]}))
    with closing(sqlite3.connect(":memory:")) as cache:
        cache.execute("CREATE TABLE cache(id BLOB PRIMARY KEY,vector BLOB)")
        key = hashlib.sha256("qwen3-embedding:0.6b\n甲".encode()).digest()
        cache.execute(
            "INSERT INTO cache VALUES (?, ?)", (key, np.array([1, 0], np.float32).tobytes())
        )
        async with httpx.AsyncClient(transport=transport) as http:
            client = Embeddings(http)
            assert (await cached_vectors(client, cache, ["甲"])).shape == (1, 2)
            with pytest.raises(ValueError, match="维度"):
                await cached_vectors(client, cache, ["乙"])
            assert cache.execute("SELECT count(*) FROM cache").fetchone()[0] == 1


async def test_remote_orders_each_batch_and_normalizes(remote):
    sizes = []

    def service(request):
        assert str(request.url) == "https://example.org/v1/embeddings"
        assert request.headers["authorization"] == "Bearer test-credential"
        body = json.loads(request.content)
        assert body == {"model": "example-model", "input": body["input"]}
        sizes.append(len(body["input"]))
        rows = [{"index": i, "embedding": [int(t), 1]} for i, t in enumerate(body["input"])]
        return httpx.Response(200, json={"data": rows[::-1]})

    async with embedding_client(transport=httpx.MockTransport(service)) as client:
        assert "test-credential" not in repr(client) + client.identity
        vectors = await client.embed([str(i) for i in range(9)])
    assert sizes == [8, 1]
    assert vectors.dtype == np.float32
    np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-6)
    np.testing.assert_allclose(vectors[:, 0] / vectors[:, 1], np.arange(9))


async def test_per_case_embedding_usage_includes_retries_without_text_or_auth(remote):
    answers = iter(
        [
            httpx.Response(503, headers={"Retry-After": "0"}),
            httpx.Response(
                200,
                json={"data": [{"index": 0, "embedding": [3, 4]}], "usage": {"prompt_tokens": 17}},
            ),
            httpx.Response(200, json={"data": [{"index": 0, "embedding": [3, 4]}]}),
        ]
    )
    async with embedding_client(transport=httpx.MockTransport(lambda _: next(answers))) as pool:
        a, b = replace(pool), replace(pool)
        await a.embed(["保密测试"])
        await b.embed(["另一条"])
        assert not pool.calls
        assert [(c["status"], c["input"], c["items"]) for c in a.calls] == [
            (503, None, 1),
            (200, 17, 1),
        ]
        assert len(b.calls) == 1 and b.calls[0]["input"] is None
        assert all(set(c) == {"elapsed", "status", "input", "items"} for c in a.calls)


async def test_do_not_retry_before_long_retry_after(remote):
    transport = httpx.MockTransport(lambda _: httpx.Response(429, headers={"Retry-After": "600"}))
    async with embedding_client(transport=transport) as client:
        with pytest.raises(ValueError, match="429"):
            await client.embed(["测试"])
        assert len(client.calls) == 1


async def test_public_failure_accounts_for_completed_batches(remote, tmp_path):
    def service(request):
        if len(json.loads(request.content)["input"]) == 8:
            rows = [{"index": i, "embedding": [1]} for i in range(8)]
            return httpx.Response(200, json={"data": rows, "usage": {"prompt_tokens": 112}})
        return httpx.Response(503, headers={"Retry-After": "0"}, text="hidden")

    case = {
        "question_id": "mock",
        "question": "测试",
        "haystack_session_ids": list(range(8)),
        "haystack_sessions": [[{"role": "user", "content": str(i)}] for i in range(8)],
    }
    with closing(sqlite3.connect(":memory:")) as cache:
        cache.execute("CREATE TABLE cache(id BLOB PRIMARY KEY,vector BLOB)")
        async with embedding_client(transport=httpx.MockTransport(service)) as client:
            with pytest.raises(ValueError, match="503"):
                await measure(client, cache, case, tmp_path)
        assert cache.execute("SELECT COUNT(*) FROM cache").fetchone()[0] == 8
    failure = json.loads((tmp_path / "failure.json").read_text())
    assert [e["status"] for e in failure["embeddings"]] == [200, 503, 503, 503]
    assert failure["embeddings"][0]["input"] == 112
    assert "hidden" not in str(failure) and not (tmp_path / "runs.jsonl").exists()


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"index": 0, "embedding": [1]}] * 2,
        [{"index": -1, "embedding": [1]}, {"index": 0, "embedding": [1]}],
        [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": [1, 1]}],
        [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": [0]}],
        [{"index": 0, "embedding": [1]}, {"index": 1, "embedding": ["nan"]}],
    ],
)
async def test_invalid_vectors_rejected(remote, rows):
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"data": rows}))
    async with embedding_client(transport=transport) as client:
        with pytest.raises(ValueError, match="嵌入"):
            await client.embed(["a", "b"])


async def test_remote_errors_do_not_fall_back_or_expose_key(remote, monkeypatch):
    def unauthorized(request):
        assert request.url.host == "example.org"
        return httpx.Response(401, text=request.headers["authorization"])

    async with embedding_client(transport=httpx.MockTransport(unauthorized)) as client:
        with pytest.raises(ValueError, match="401") as exc:
            await client.embed(["hi"])
        assert "test-credential" not in str(exc.value)
    monkeypatch.delenv("EMBEDDING_API_KEY")
    with pytest.raises(ValueError, match="EMBEDDING_API_KEY"):
        async with embedding_client():
            pytest.fail("partial configuration must fail before use")


async def test_service_change_isolates_memory_and_cache(remote, monkeypatch, tmp_path):
    def service(request):
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 0]}]})

    transport = httpx.MockTransport(service)
    path = tmp_path / "memory.sqlite"
    with closing(sqlite3.connect(":memory:")) as cache:
        cache.execute("CREATE TABLE cache(id BLOB PRIMARY KEY,vector BLOB)")
        async with embedding_client(transport=transport) as client:
            original = client.identity
            with closing(Memory(path, client)) as store:
                fact = Fact(
                    action="add", key="时间", scope="通用", value="早上", evidence="早上", labels=[]
                )
                await store.apply("a", "早上", [fact])
            await cached_vectors(client, cache, ["早上"])

        monkeypatch.setenv("EMBEDDING_API_KEY", "rotated")
        monkeypatch.setenv("EMBEDDING_BASE_URL", "https://example.org/v1/embeddings")
        async with embedding_client(transport=transport) as client:
            assert original == client.identity
            with closing(Memory(path, client)) as store:
                assert len(store.active()) == 1

        monkeypatch.setenv("EMBEDDING_BASE_URL", "https://new.example.org/v1")
        async with embedding_client(transport=transport) as client:
            with pytest.raises(ValueError, match="已变更"):
                Memory(path, client)
            await cached_vectors(client, cache, ["早上"])
            assert cache.execute("SELECT count(*) FROM cache").fetchone()[0] == 2


async def test_dimension_change_rolls_back_memory_and_cache(remote, tmp_path):
    width = 2

    def service(request):
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1] * width}]})

    path = tmp_path / "memory.sqlite"
    fact = Fact(action="add", key="时间", scope="通用", value="早上", evidence="早上", labels=[])
    with closing(sqlite3.connect(":memory:")) as cache:
        cache.execute("CREATE TABLE cache(id BLOB PRIMARY KEY,vector BLOB)")
        async with embedding_client(transport=httpx.MockTransport(service)) as client:
            with closing(Memory(path, client)) as store:
                await store.apply("a", "早上", [fact])
            await cached_vectors(client, cache, ["早上"])
        width = 3
        async with embedding_client(transport=httpx.MockTransport(service)) as client:
            with closing(Memory(path, client)) as store:
                update = fact.model_copy(update={"value": "晚上", "evidence": "晚上"})
                with pytest.raises(ValueError, match="维度"):
                    await store.apply("b", "晚上", [update])
                assert [r["source"] for r in store.active().values()] == ["a"]
                with pytest.raises(ValueError, match="维度"):
                    await cached_vectors(client, cache, ["晚上"])
                assert cache.execute("SELECT count(*) FROM cache").fetchone()[0] == 1
                width = 2
                assert await store.apply("b", "晚上", [update])
                assert (await cached_vectors(client, cache, ["早上", "晚上"])).shape == (2, 2)
