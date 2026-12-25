"""Optional Cross-Encoder reranking with multi-protocol adapters, pinned HTTPS, and safe fallback."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx

from assistant import AssistantError
from assistant.inspection import traces as inspector
from assistant.models.settings import service
from assistant.network.outbound import PublicTransport

PROTOCOLS = ("auto", "dashscope", "bge", "cohere", "jina")
DEFAULT_TIMEOUT = 8.0


class RerankError(AssistantError):
    """Reranker failure carrying a machine-readable degradation reason."""

    def __init__(self, message: str, *, reason: str = "rerank_error"):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class RerankResult:
    index: int
    score: float


def detect_protocol(url: str, protocol: str = "") -> str:
    chosen = (protocol or "").strip().lower()
    if chosen and chosen != "auto":
        if chosen not in PROTOCOLS:
            raise AssistantError("不支持的重排协议类型")
        return chosen
    parsed = httpx.URL(url)
    host = (parsed.host or "").lower()
    path = parsed.path.lower()
    if "dashscope" in host or "qianwen" in host:
        if "services/rerank" in path:
            return "dashscope"
        return "bge"
    if "cohere" in host:
        return "cohere"
    if "jina" in host:
        return "jina"
    return "bge"


def resolve_endpoint(base: str, protocol: str) -> str:
    url = base.rstrip("/")
    lower = url.lower()
    parsed = httpx.URL(url)
    path = parsed.path.rstrip("/")
    has_version = bool(re.search(r"/v\d+$", path, re.IGNORECASE))
    if protocol == "dashscope":
        if lower.endswith(("/text-rerank", "/reranks", "/rerank")):
            return url
        if path.lower() in ("", "/compatible-mode", "/compatible-mode/v1", "/apps/anthropic"):
            origin = str(parsed.copy_with(path="/")).rstrip("/")
            return origin + "/api/v1/services/rerank/text-rerank/text-rerank"
        return url + "/api/v1/services/rerank/text-rerank/text-rerank"
    if protocol == "cohere":
        if lower.endswith("/rerank"):
            return url
        return url + ("/rerank" if has_version else "/v2/rerank")
    if protocol == "jina":
        if lower.endswith("/rerank"):
            return url
        return url + ("/rerank" if has_version else "/v1/rerank")
    # bge / OpenAI-compatible / vLLM / SiliconFlow / TEI
    if lower.endswith(("/rerank", "/reranks")):
        return url
    return url + ("/rerank" if has_version else "/v1/rerank")


def _build_payload(
    protocol: str, model: str, query: str, documents: Sequence[str], top_n: int
) -> dict:
    docs = list(documents)
    if protocol == "dashscope":
        return {
            "model": model,
            "input": {"query": query, "documents": docs},
            "parameters": {"top_n": top_n, "return_documents": False},
        }
    if protocol in ("cohere", "jina"):
        return {
            "model": model,
            "query": query,
            "documents": docs,
            "top_n": top_n,
            "return_documents": False,
        }
    # bge / generic OpenAI-compatible rerank
    return {
        "model": model,
        "query": query,
        "documents": docs,
        "top_n": top_n,
    }


def _parse_response(
    protocol: str, body: object, doc_count: int
) -> tuple[list[RerankResult], int | None]:
    tokens: int | None = None
    rows: object = None
    if protocol == "dashscope":
        if not isinstance(body, dict):
            raise ValueError("dashscope response must be object")
        usage = body.get("usage")
        if isinstance(usage, dict):
            for key in ("total_tokens", "input_tokens", "prompt_tokens"):
                val = usage.get(key)
                if type(val) is int and val >= 0:
                    tokens = val
                    break
        output = body.get("output")
        if isinstance(output, dict) and isinstance(output.get("results"), list):
            rows = output["results"]
        elif isinstance(body.get("results"), list):
            rows = body["results"]
    elif isinstance(body, list):
        # TEI / BGE raw list: [{"index": 0, "score": 0.9}]
        rows = body
    elif isinstance(body, dict):
        usage = body.get("usage")
        if isinstance(usage, dict):
            for key in ("total_tokens", "prompt_tokens", "input_tokens"):
                val = usage.get(key)
                if type(val) is int and val >= 0:
                    tokens = val
                    break
        elif isinstance(body.get("meta"), dict):
            billed = body["meta"].get("billed_units")
            if isinstance(billed, dict):
                val = billed.get("input_tokens") or billed.get("search_units")
                if type(val) is int and val >= 0:
                    tokens = val
        rows = body.get("results") if "results" in body else body.get("data")
    if not isinstance(rows, list):
        raise TypeError("missing rerank results list")

    parsed: list[RerankResult] = []
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError("invalid result row")
        idx = row.get("index")
        raw_score = row.get("relevance_score", row.get("score"))
        if (
            type(idx) is not int
            or not (0 <= idx < doc_count)
            or idx in seen
            or isinstance(raw_score, bool)
            or not isinstance(raw_score, (int, float))
        ):
            raise ValueError("invalid index or score")
        score = float(raw_score)
        if not math.isfinite(score):
            raise ValueError("non-finite rerank score")
        seen.add(idx)
        parsed.append(RerankResult(idx, score))
    parsed.sort(key=lambda item: (-item.score, item.index))
    return parsed, tokens


@dataclass(frozen=True)
class Reranker:
    http: httpx.AsyncClient
    model: str
    endpoint: str
    protocol: str
    api_key: str = field(default="", repr=False)
    calls: list[dict] = field(default_factory=list, init=False, repr=False, compare=False)

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
        stage: str = "rerank",
    ) -> list[RerankResult]:
        if not query or not documents:
            return []
        limit = min(len(documents), top_n if top_n is not None else len(documents))
        payload = _build_payload(self.protocol, self.model, query, documents, limit)
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        call: dict = {
            "stage": stage,
            "model": self.model,
            "protocol": self.protocol,
            "documents": len(documents),
            "input": None,
            "status": None,
            "degraded": None,
        }
        start = time.perf_counter()
        try:
            response = await self.http.post(self.endpoint, json=payload, headers=headers)
            call["status"] = response.status_code
        except httpx.TimeoutException:
            call["degraded"] = "rerank_timeout"
            call["elapsed"] = round(time.perf_counter() - start, 3)
            self.calls.append(call)
            raise RerankError("重排服务超时", reason="rerank_timeout") from None
        except (httpx.RequestError, AssistantError):
            call["degraded"] = "rerank_error"
            call["elapsed"] = round(time.perf_counter() - start, 3)
            self.calls.append(call)
            raise RerankError(
                "无法连接重排服务，请检查服务和网络配置", reason="rerank_error"
            ) from None

        if not response.is_success:
            call["degraded"] = f"rerank_http_{response.status_code}"
            call["elapsed"] = round(time.perf_counter() - start, 3)
            self.calls.append(call)
            raise RerankError(
                f"重排服务请求失败（HTTP {response.status_code}）",
                reason=f"rerank_http_{response.status_code}",
            )
        try:
            body = response.json()
            results, tokens = _parse_response(self.protocol, body, len(documents))
            call["input"] = tokens
        except (ValueError, TypeError, KeyError):
            call["degraded"] = "rerank_invalid_response"
            call["elapsed"] = round(time.perf_counter() - start, 3)
            self.calls.append(call)
            raise RerankError("重排服务返回格式无效", reason="rerank_invalid_response") from None
        call["elapsed"] = round(time.perf_counter() - start, 3)
        self.calls.append(call)
        inspector.record(
            {
                "stage": stage,
                "model": self.model,
                "protocol": self.protocol,
                "documents": len(documents),
                "usage": call,
            }
        )
        return results

    async def score_safe(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
        stage: str = "rerank",
    ) -> tuple[list[RerankResult] | None, str | None]:
        """Run rerank with guaranteed graceful fallback to standard mode on timeout/error."""
        try:
            return await self.rerank(query, documents, top_n=top_n, stage=stage), None
        except RerankError as error:
            return None, error.reason

    async def verify(self) -> list[RerankResult]:
        docs = ["算法动态规划错题复盘与背包状态转移", "今天下午天气晴朗适合去公园散步"]
        results = await self.rerank("动态规划复习", docs, top_n=2, stage="rerank_check")
        if len(results) != 2 or {r.index for r in results} != {0, 1}:
            raise RerankError("重排服务未返回完整的候选评分", reason="rerank_invalid_response")
        return results


def validate_rerank_config(
    base: str, key: str, model: str, protocol: str = "auto"
) -> tuple[str, str, str, str]:
    base = (base or "").strip()
    key = (key or "").strip()
    model = (model or "").strip()
    if not base or not key or not model:
        raise AssistantError("重排配置需要同时填写服务地址、API 密钥和模型名称")
    if not key.isascii() or not key.isprintable() or " " in key:
        raise AssistantError("RERANK_API_KEY 格式无效")
    try:
        url = httpx.URL(base)
    except httpx.InvalidURL:
        raise AssistantError("RERANK_BASE_URL 地址无效") from None
    if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
        raise AssistantError("RERANK_BASE_URL 需要不带凭据、查询和片段的 HTTPS 地址")
    proto = detect_protocol(str(url), protocol)
    endpoint = resolve_endpoint(str(url), proto)
    return endpoint, key, model, proto


@asynccontextmanager
async def rerank_client(*, transport=None, settings=None, timeout: float = DEFAULT_TIMEOUT):
    config = service("RERANK", saved=settings)
    base = config.get("RERANK_BASE_URL", "").strip()
    key = config.get("RERANK_API_KEY", "").strip()
    model = config.get("RERANK_MODEL", "").strip()
    protocol = config.get("RERANK_PROTOCOL", "auto").strip()
    if not any((base, key, model)):
        yield None
        return
    endpoint, key, model, proto = validate_rerank_config(base, key, model, protocol)
    if transport is None:
        transport = PublicTransport()
    async with httpx.AsyncClient(
        timeout=timeout,
        transport=transport,
        trust_env=False,
        follow_redirects=False,
    ) as http:
        yield Reranker(http, model, endpoint, proto, key)
