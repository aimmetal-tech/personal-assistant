"""Tests for pure-Python Chinese lexical segmentation, sqlite-vec/NumPy pre-filtering, RRF, and Reranker protocols."""

import asyncio
import json
import sqlite3

import httpx
import numpy as np
import pytest

from assistant import AssistantError
from assistant.inspection import traces as inspector
from assistant.models.rerank import (
    RerankError,
    detect_protocol,
    rerank_client,
    validate_rerank_config,
)
from assistant.models.settings import UserSettings
from assistant.network.outbound import PublicTransport
from assistant.retrieval.lexical import (
    chunk_text,
    exact_identifiers,
    fts_match,
    index_text,
    tokenize,
)
from assistant.retrieval.ranking import (
    ensure_vec_table,
    hybrid_rank,
    rrf_merge,
    vec_pack,
    vec_search,
)


def test_lexical_eliminates_pseudo_words_and_isolates_account_lexicon():
    tokens_bridge = tokenize("南京市长江大桥夜景摄影")
    assert "南京市" in tokens_bridge and "长江大桥" in tokens_bridge
    assert "市长" not in tokens_bridge and "江大" not in tokens_bridge

    # Per-account lexicon isolation: Account A's proper noun only affects Account A.
    acct_a = {"星港海报", "月白棉纸"}
    acct_b = {"云杉绿展架"}
    toks_a = tokenize("星港海报使用月白棉纸", lexicon=acct_a)
    toks_b = tokenize("星港海报使用月白棉纸", lexicon=acct_b)
    assert "星港海报" in toks_a and "月白棉纸" in toks_a
    assert "星港海报" not in toks_b

    # Exact identifiers & time normalization
    assert "cs4417" in exact_identifiers("请查 CS4417 复习计划")
    assert "微积分a" in exact_identifiers("微积分A 的作业")
    assert "t0900" in tokenize("上午9:00刷题") and "t0900" in tokenize("09:00 复习")


def test_fts_match_safe_on_hostile_syntax():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE t USING fts5(tokens)")
    db.execute("INSERT INTO t(rowid, tokens) VALUES(1, ?)", (index_text("CS4417 算法复习"),))
    for hostile in (
        'AND OR NOT NEAR "CS4417" (算法) : * ^ - +',
        '"""',
        "   ",
        "SELECT * FROM t; --",
        "!!!???()[]{}",
    ):
        expr = fts_match(hostile)
        if expr:
            db.execute("SELECT rowid FROM t WHERE t MATCH ?", (expr,)).fetchall()
    db.close()


def test_chunk_text_overlap_and_tail_preservation():
    body = ("段落内容说明。" * 100) + "末尾核心结论：CS4417 网络流最大流最小割。"
    chunks = chunk_text(body, size=600, overlap=80)
    assert len(chunks) >= 2
    assert chunks[1].start < chunks[0].end  # overlap preserved
    assert any("CS4417" in c.text for c in chunks)
    assert "CS4417" not in body[:90]


def test_vec_search_prefilters_before_topk_and_numpy_fallback():
    db = sqlite3.connect(":memory:")
    dim = 4
    vec0_ok = ensure_vec_table(db, "v", dim)
    vecs = {
        1: np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),  # closest, will be excluded
        2: np.array([0.9, 0.4359, 0.0, 0.0], dtype=np.float32),
        3: np.array([0.7, 0.7141, 0.0, 0.0], dtype=np.float32),
        4: np.array([0.1, 0.995, 0.0, 0.0], dtype=np.float32),
    }
    if vec0_ok:
        for rid, v in vecs.items():
            db.execute("INSERT INTO v(rowid, embedding) VALUES(?, ?)", (rid, vec_pack(v)))
    q = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)

    # Pre-filter excludes row 1; Top-2 MUST return [2, 3], NOT just [2] (which global-then-filter would yield).
    hits_vec0, deg0 = vec_search(
        db,
        query_vector=q,
        eligible_ids=[2, 3, 4],
        table="v" if vec0_ok else None,
        vectors_fallback=vecs,
        limit=2,
    )
    hits_np, _ = vec_search(
        db,
        query_vector=q,
        eligible_ids=[2, 3, 4],
        table="v",
        vectors_fallback=vecs,
        limit=2,
        force_numpy=True,
    )
    assert [r[0] for r in hits_vec0] == [2, 3]
    assert [r[0] for r in hits_np] == [2, 3]
    if vec0_ok:
        assert deg0 is None
    db.close()


async def test_cs4417_61_item_exact_reservation_beats_standard_rrf():
    from evals.hybrid_probe import probe_exact_code_61

    res = await probe_exact_code_61()
    assert res["reproduction"]["bm25_rank"] == 1
    assert res["reproduction"]["vector_true_rank"] == 61
    assert res["reproduction"]["vector_in_top50"] is False
    assert res["reproduction"]["standard_rrf_untruncated_rank"] == 50
    assert res["comparison"]["standard_rrf_no_reserve"]["candidate_hit@20"] is False
    assert res["comparison"]["standard_rrf_no_reserve"]["final_hit@5"] is False
    assert res["comparison"]["exact_reserve_standard"]["candidate_hit@20"] is True
    assert res["comparison"]["exact_reserve_standard"]["final_hit@5"] is True
    assert res["comparison"]["exact_reserve_standard"]["final_rank"] == 1
    assert res["comparison"]["exact_reserve_enhanced"]["final_rank"] == 1
    assert res["comparison"]["absent_code_false_reservations"] == 0


def test_rrf_merge_stable_dedup_and_rank_tracking():
    merged = rrf_merge(
        {"bm25": [(10, 5.0), (10, 4.0), (20, 3.0)], "vector": [(20, 0.9), (30, 0.8)]},
        k=60,
    )
    assert [c.item_id for c in merged] == [20, 10, 30]
    by_id = {c.item_id: c for c in merged}
    assert by_id[20].bm25_rank == 2 and by_id[20].vector_rank == 1
    assert by_id[10].bm25_rank == 1 and by_id[10].vector_rank is None


@pytest.mark.parametrize(
    ("protocol", "url", "expected_payload_key", "response_body", "expected_tokens"),
    [
        (
            "dashscope",
            "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
            "input",
            {
                "output": {
                    "results": [
                        {"index": 1, "relevance_score": 0.92},
                        {"index": 0, "relevance_score": 0.14},
                    ]
                },
                "usage": {"total_tokens": 42},
            },
            42,
        ),
        (
            "bge",
            "https://rerank.example.org/v1/rerank",
            "query",
            [{"index": 1, "score": 0.88}, {"index": 0, "score": 0.21}],
            None,
        ),
        (
            "cohere",
            "https://api.cohere.com/v2/rerank",
            "query",
            {
                "results": [
                    {"index": 1, "relevance_score": 0.95},
                    {"index": 0, "relevance_score": 0.11},
                ],
                "meta": {"billed_units": {"search_units": 1}},
            },
            1,
        ),
        (
            "jina",
            "https://api.jina.ai/v1/rerank",
            "query",
            {
                "results": [
                    {"index": 1, "relevance_score": 0.91},
                    {"index": 0, "relevance_score": 0.08},
                ],
                "usage": {"total_tokens": 35},
            },
            35,
        ),
    ],
)
async def test_rerank_protocols_and_redaction(
    protocol, url, expected_payload_key, response_body, expected_tokens
):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=response_body)

    cfg = {
        "RERANK_BASE_URL": url,
        "RERANK_API_KEY": "secret-rerank-key",
        "RERANK_MODEL": "test-rerank",
        "RERANK_PROTOCOL": protocol,
    }
    async with rerank_client(settings=cfg, transport=httpx.MockTransport(handler)) as rr:
        assert "secret-rerank-key" not in repr(rr)
        results = await rr.rerank("动态规划", ["无关文档", "动态规划错题"], stage="test")
        assert [r.index for r in results] == [1, 0]
        assert seen["auth"] == "Bearer secret-rerank-key"
        assert expected_payload_key in seen["body"]
        assert len(rr.calls) == 1
        assert rr.calls[0]["input"] == expected_tokens
        assert rr.calls[0]["protocol"] == protocol
        assert "secret-rerank-key" not in json.dumps(rr.calls)


async def test_rerank_timeout_falls_back_to_standard_mode_and_records_inspector(tmp_path):
    inspector.configure(tmp_path, True)

    def slow_handler(request):
        raise httpx.ReadTimeout("timeout", request=request)

    cfg = {
        "RERANK_BASE_URL": "https://rerank.example.org/v1/rerank",
        "RERANK_API_KEY": "secret-timeout-key",
        "RERANK_MODEL": "bge-reranker",
        "RERANK_PROTOCOL": "bge",
    }
    with inspector.capture(tmp_path, "main", "src-timeout", False):
        async with rerank_client(settings=cfg, transport=httpx.MockTransport(slow_handler)) as rr:
            res = await hybrid_rank(
                query="动态规划",
                bm25_hits=[(1, 4.0)],
                vector_hits=[(1, 0.82)],
                texts={1: "动态规划错题"},
                reranker=rr,
                lane="memory_recall",
            )
            assert res.mode == "standard"
            assert res.degraded == "rerank_timeout"
            assert [c.item_id for c in res.selected] == [1]
    groups = inspector.groups(tmp_path)
    events = inspector.detail(tmp_path, groups[0]["id"], False)
    retrieval_events = [e for e in events if e["stage"] == "retrieval"]
    assert retrieval_events[0]["degraded"] == "rerank_timeout"
    assert retrieval_events[0]["mode"] == "standard"
    assert "secret-timeout-key" not in json.dumps(events)


async def test_rerank_outbound_pins_public_ip_and_rejects_redirect(monkeypatch):
    loop = asyncio.get_running_loop()

    async def dns(*args, **kwargs):
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    async def send(self, request):
        assert request.url.host == "1.1.1.1"
        assert request.headers["host"] == request.extensions["sni_hostname"] == "rerank.test"
        return httpx.Response(302, headers={"location": "https://evil.test"})

    monkeypatch.setattr(loop, "getaddrinfo", dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    cfg = UserSettings(
        {
            "RERANK_BASE_URL": "https://rerank.test/v1/rerank",
            "RERANK_API_KEY": "secret-pin",
            "RERANK_MODEL": "bge-reranker",
            "RERANK_PROTOCOL": "bge",
        }
    )
    async with rerank_client(settings=cfg) as rr:
        assert isinstance(rr.http._transport, PublicTransport)
        with pytest.raises(RerankError) as exc:
            await rr.rerank("q", ["doc"])
        assert "secret-pin" not in str(exc.value)
    with pytest.raises(AssistantError):
        validate_rerank_config("http://insecure.test/rerank", "key", "m")
    assert detect_protocol("https://api.jina.ai/v1/rerank") == "jina"
    assert detect_protocol("https://api.cohere.com/v2/rerank") == "cohere"
