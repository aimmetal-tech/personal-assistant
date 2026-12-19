"""Vector candidates first. Lexical and entity signals only rerank those candidates."""

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

import httpx
import numpy as np

EMBED_MODEL = "qwen3-embedding:0.6b"
SIGNALS = ("vector", "bm25", "hybrid")


async def embed(client: httpx.AsyncClient, texts: list[str]) -> np.ndarray:
    response = await client.post(
        "http://127.0.0.1:11434/api/embed",
        json={"model": EMBED_MODEL, "input": texts, "truncate": False},
        timeout=120,
    )
    response.raise_for_status()
    vectors = np.asarray(response.json()["embeddings"], dtype=np.float32)
    if vectors.ndim != 2 or len(vectors) != len(texts) or not np.isfinite(vectors).all():
        raise ValueError("Ollama 返回的向量格式错误")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if (norms == 0).any():
        raise ValueError("Ollama 返回零向量")
    return vectors / norms


def terms(text: str) -> str:
    tokens = []
    for word in re.findall(r"[一-鿿]+|[a-z0-9]+", text.lower()):
        if word[0] >= "一" and len(word) > 1:
            tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
        else:
            tokens.append(word)
    return " ".join(tokens)


def entities(text: str) -> set[str]:
    matches = re.findall(r"[「《“](.{1,60}?)[」》”]|(\b[A-Z][A-Za-z0-9_-]{2,}\b)", text)
    return {(a or b).lower() for a, b in matches}


@dataclass(frozen=True)
class Score:
    row_id: int
    semantic: float
    keyword: float
    entity: float


def rank(scores: list[Score], mode: str = "hybrid") -> list[Score]:
    use_keywords = mode != "vector" and any(s.keyword for s in scores)
    use_entities = mode == "hybrid" and any(s.entity for s in scores)

    def score(s):
        return (s.semantic + use_keywords * s.keyword + 0.5 * use_entities * s.entity) / (
            1 + use_keywords + 0.5 * use_entities
        )

    return sorted(scores, key=score, reverse=True)


def candidates(
    db: sqlite3.Connection,
    query: str,
    vector: np.ndarray,
    ids: Sequence[int],
    embeddings: np.ndarray,
    labels: dict[int, set[str]],
    limit=60,
) -> list[Score]:
    if not ids:
        return []
    similarities = embeddings @ vector
    indices = np.argsort(-similarities, kind="stable")[:limit]
    words = list(dict.fromkeys(terms(query).split()))[:100]
    lexical = {}
    if words:
        match = " OR ".join(f'"{word}"' for word in words)
        lexical = {
            i: -v
            for i, v in db.execute(
                "SELECT rowid,bm25(lexical) FROM lexical WHERE lexical MATCH ?", (match,)
            )
        }
    peak = max((lexical.get(ids[i], 0) for i in indices), default=0)
    text = query.lower()
    matched = {tag for i in indices for tag in labels[ids[i]] if tag and tag in text}
    return [
        Score(
            ids[i],
            max(0.0, float(similarities[i])),
            lexical.get(ids[i], 0) / peak if peak else 0.0,
            len(labels[ids[i]] & matched) / len(matched) if matched else 0.0,
        )
        for i in indices
    ]
