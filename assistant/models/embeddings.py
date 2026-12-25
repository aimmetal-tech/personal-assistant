"""One embedding space per profile. The local Ollama model needs no credentials."""

import asyncio
import hashlib
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx
import numpy as np

from assistant import AssistantError
from assistant.models.settings import (
    QIANWEN_EMBEDDING_DIM,
    QIANWEN_EMBEDDING_MODEL,
    QIANWEN_EMBEDDING_URL,
    UserSettings,
    service,
)
from assistant.network.outbound import PublicTransport

OLLAMA_MODEL = "qwen3-embedding:0.6b"


@dataclass(frozen=True)
class Embeddings:
    http: httpx.AsyncClient
    model: str = OLLAMA_MODEL
    endpoint: str = "http://127.0.0.1:11434/api/embed"
    api_key: str = field(default="", repr=False)
    calls: list[dict] = field(default_factory=list, init=False, repr=False, compare=False)

    @property
    def identity(self) -> str:
        if not self.api_key:
            return self.model  # Preserve existing Ollama databases and cache keys.
        service = hashlib.sha256(self.endpoint.encode()).hexdigest()[:16]
        return f"openai:{service}:{self.model}"

    async def _post(self, payload, headers):
        call = {"items": len(payload["input"]), "input": None, "status": None}
        start = time.perf_counter()
        try:
            response = await self.http.post(self.endpoint, json=payload, headers=headers)
            call["status"] = response.status_code
            return response, call
        finally:
            call["elapsed"] = round(time.perf_counter() - start, 3)
            self.calls.append(call)

    async def _batch(self, texts: list[str]):
        payload = {"model": self.model, "input": texts}
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        else:
            payload["truncate"] = False
        # Retry transient failures only. Do not shorten a provider's Retry-After.
        for attempt in range(3):
            try:
                response, call = await self._post(payload, headers)
            except httpx.RequestError:
                if attempt == 2:
                    raise AssistantError("无法连接嵌入服务，请检查服务和网络配置") from None
                await asyncio.sleep(2**attempt)
                continue
            if response.status_code not in (429, 502, 503, 504) or attempt == 2:
                break
            delay = response.headers.get("retry-after", str(2**attempt))
            if not delay.isdecimal() or len(delay) > 2 or int(delay) > 30:
                break
            await asyncio.sleep(int(delay))
        if not response.is_success:
            raise AssistantError(f"嵌入服务请求失败（HTTP {response.status_code}）")
        try:
            body = response.json()
            if not isinstance(body, dict):
                raise TypeError
            usage = body.get("usage") if self.api_key else body
            if isinstance(usage, dict):
                tokens = usage.get("prompt_tokens" if self.api_key else "prompt_eval_count")
                if type(tokens) is int and tokens >= 0:
                    call["input"] = tokens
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
            raise AssistantError("嵌入服务返回的向量或索引格式错误") from None

    async def embed(self, texts: list[str]) -> np.ndarray:
        # Bound remote batches even when a single turn adds many facts.
        if not texts:
            raise AssistantError("嵌入输入不能为空")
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
            raise AssistantError("嵌入向量格式错误") from None
        if (
            self.model == QIANWEN_EMBEDDING_MODEL
            and self.endpoint == QIANWEN_EMBEDDING_URL
            and vectors.shape[1] != QIANWEN_EMBEDDING_DIM
        ):
            raise AssistantError("千问嵌入向量维度必须为 1024")
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if (norms == 0).any() or not np.isfinite(norms).all():
            raise AssistantError("嵌入向量范数无效")
        return vectors / norms


async def verify_embedding(client: Embeddings, *, expected_dim: int | None = None) -> int:
    """Validate auth, vector count, dimension, finiteness, and non-zero norm with minimal input."""
    vectors = await client.embed(["连接测试"])
    if vectors.ndim != 2 or vectors.shape[0] != 1:
        raise AssistantError("嵌入服务返回向量数量不匹配")
    dim = int(vectors.shape[1])
    if expected_dim is not None and dim != expected_dim:
        raise AssistantError(f"嵌入向量维度不匹配，期望 {expected_dim} 维，实际返回 {dim} 维")
    if not np.isfinite(vectors).all() or float(np.linalg.norm(vectors[0])) <= 0:
        raise AssistantError("嵌入向量存在无效数值或零向量")
    return dim


@asynccontextmanager
async def embedding_client(*, transport=None, settings=None):
    config = service("EMBEDDING", saved=settings)
    names = ("EMBEDDING_BASE_URL", "EMBEDDING_API_KEY", "EMBEDDING_MODEL")
    values = [config.get(name, "").strip() for name in names]
    if not any(values):
        async with httpx.AsyncClient(
            trust_env=False, timeout=120, transport=transport, follow_redirects=False
        ) as http:
            yield Embeddings(http, config.get("OLLAMA_MODEL", OLLAMA_MODEL))
        return
    if not all(values):
        raise AssistantError("远程嵌入需要同时配置 " + "、".join(names))
    base, key, model = values
    if not key.isascii() or not key.isprintable() or " " in key:
        raise AssistantError("EMBEDDING_API_KEY 格式无效")
    try:
        url = httpx.URL(base)
    except httpx.InvalidURL:
        raise AssistantError("EMBEDDING_BASE_URL 地址无效") from None
    if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
        raise AssistantError("EMBEDDING_BASE_URL 需要不带凭据、查询和片段的 HTTPS 地址")
    endpoint = str(url).rstrip("/")
    if not endpoint.endswith("/embeddings"):
        endpoint += "/embeddings"
    if isinstance(settings, UserSettings) and transport is None:
        transport = PublicTransport()
    async with httpx.AsyncClient(
        timeout=120,
        transport=transport,
        trust_env=not isinstance(settings, UserSettings),
        follow_redirects=False,
    ) as http:
        yield Embeddings(http, model, endpoint, key)
