"""One embedding space per profile. The local Ollama model needs no credentials."""

import hashlib
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx
import numpy as np

OLLAMA_MODEL = "qwen3-embedding:0.6b"


@dataclass(frozen=True)
class Embeddings:
    http: httpx.AsyncClient
    model: str = OLLAMA_MODEL
    endpoint: str = "http://127.0.0.1:11434/api/embed"
    api_key: str = field(default="", repr=False)

    @property
    def identity(self) -> str:
        if not self.api_key:
            return self.model  # Preserve existing Ollama databases and cache keys.
        service = hashlib.sha256(self.endpoint.encode()).hexdigest()[:16]
        return f"openai:{service}:{self.model}"

    async def _batch(self, texts: list[str]):
        payload = {"model": self.model, "input": texts}
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        else:
            payload["truncate"] = False
        try:
            response = await self.http.post(self.endpoint, json=payload, headers=headers)
        except httpx.RequestError:
            raise ValueError("无法连接嵌入服务，请检查服务和网络配置") from None
        if not response.is_success:
            raise ValueError(f"嵌入服务请求失败（HTTP {response.status_code}）")
        try:
            body = response.json()
            if self.api_key:
                rows = sorted(body["data"], key=lambda item: item["index"])
                if len(rows) != len(texts) or any(
                    type(row["index"]) is not int or row["index"] != i for i, row in enumerate(rows)
                ):
                    raise ValueError
                return [row["embedding"] for row in rows]
            rows = body["embeddings"]
            if not isinstance(rows, list) or len(rows) != len(texts):
                raise ValueError
            return rows
        except (KeyError, TypeError, ValueError):
            raise ValueError("嵌入服务返回的向量或索引格式错误") from None

    async def embed(self, texts: list[str]) -> np.ndarray:
        # Bound remote batches even when a single turn adds many facts.
        if not texts:
            raise ValueError("嵌入输入不能为空")
        size = 8 if self.api_key else len(texts)
        rows = []
        for start in range(0, len(texts), size):
            rows.extend(await self._batch(texts[start : start + size]))
        try:
            vectors = np.asarray(rows)
            if vectors.ndim != 2 or vectors.dtype.kind not in "fiu":
                raise ValueError
            vectors = vectors.astype(np.float32)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("嵌入向量格式错误") from None
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if (norms == 0).any() or not np.isfinite(norms).all():
            raise ValueError("嵌入向量范数无效")
        return vectors / norms


@asynccontextmanager
async def embedding_client(*, transport=None):
    names = ("EMBEDDING_BASE_URL", "EMBEDDING_API_KEY", "EMBEDDING_MODEL")
    values = [os.getenv(name, "").strip() for name in names]
    if not any(values):
        async with httpx.AsyncClient(trust_env=False, timeout=120, transport=transport) as http:
            yield Embeddings(http)
        return
    if not all(values):
        raise ValueError("远程嵌入需要同时配置 " + "、".join(names))
    base, key, model = values
    if not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("EMBEDDING_API_KEY 格式无效")
    try:
        url = httpx.URL(base)
    except httpx.InvalidURL:
        raise ValueError("EMBEDDING_BASE_URL 地址无效") from None
    if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
        raise ValueError("EMBEDDING_BASE_URL 需要不带凭据、查询和片段的 HTTPS 地址")
    endpoint = str(url).rstrip("/")
    if not endpoint.endswith("/embeddings"):
        endpoint += "/embeddings"
    async with httpx.AsyncClient(timeout=120, transport=transport) as http:
        yield Embeddings(http, model, endpoint, key)
