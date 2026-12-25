import json
import sqlite3
from contextlib import closing

import pytest

from assistant.models.embeddings import OLLAMA_MODEL
from assistant.retrieval.ranking import SIGNALS, Score
from evals import rank_audit
from evals.longmemeval import best_chunks, retrieve


def test_explanation_keeps_the_winning_chunk_of_each_session_per_mode():
    source = ["private-evidence", "private-evidence", "private-other"]
    scores = [Score(0, 0.8, 0.1, 0), Score(1, 0.5, 0.7, 1), Score(2, 0.6, 1, 0)]
    rankings = best_chunks(source, scores)
    record = {
        "id": "demo",
        "expected": [source[0]],
        "retrieved": {
            "vector": [source[0], source[2]],
            "bm25": [source[2], source[0]],
            "hybrid": [source[0], source[2]],
        },
    }
    rows = rank_audit.explain(record, rankings)
    assert len(rows) == 2 and "private" not in json.dumps(rows)
    evidence, other = rows
    assert evidence["evidence"] and not other["evidence"]
    assert [evidence[f"{m}_rank"] for m in SIGNALS] == [1, 2, 1]
    assert evidence["vector_semantic"] == 0.8
    assert evidence["bm25_semantic"] == evidence["hybrid_semantic"] == 0.5
    record["retrieved"]["vector"].reverse()
    with pytest.raises(ValueError, match="前五"):
        rank_audit.explain(record, rankings)


@pytest.mark.parametrize("legacy", [False, True])
async def test_cache_replay_is_read_only_and_never_fills_misses(
    tmp_path, monkeypatch, embeddings, legacy
):
    cache_path = tmp_path / "test cache.sqlite"
    case = {
        "question_id": "sample",
        "question": "音乐课",
        "haystack_session_ids": [f"secret-{i}" for i in range(8)],
        "haystack_sessions": [[{"role": "user", "content": f"我的课程{i}"}] for i in range(8)],
    }
    monkeypatch.setattr(rank_audit, "CACHE", cache_path)
    monkeypatch.setattr(rank_audit, "load_sample", lambda n: [case])
    if legacy:
        embeddings.identity = embeddings.model = OLLAMA_MODEL
    with closing(sqlite3.connect(cache_path)) as cache:
        cache.execute("CREATE TABLE cache(id BLOB PRIMARY KEY, vector BLOB)")
        predicted = await retrieve(embeddings, cache, case)
        if legacy:
            cache.execute("DROP TABLE dimensions")
    info = {"model": embeddings.model, "embedding_id": embeddings.identity}
    record = {"id": "sample", "retrieved": predicted, "expected": ["secret-0"]}
    before = cache_path.read_bytes()
    rows = rank_audit.audit(info, [record])
    assert len(rows) == 5 and sum(r["evidence"] for r in rows) == 1
    assert "secret" not in json.dumps(rows)
    with pytest.raises(ValueError, match="缺少嵌入向量"):
        rank_audit.audit(info | {"embedding_id": "other-service"}, [record])
    assert cache_path.read_bytes() == before
