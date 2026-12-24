"""Single-label routing for optional Web advice. No tool access or conversation text from history."""

import json
import time

import httpx

from assistant import AssistantError, inspector
from assistant.outbound import PublicTransport
from assistant.settings import UserSettings, service

INTENTS = {"A": "chat", "B": "task", "C": "explain"}
TAGS = {
    "A": "闲聊、问答、咨询、寻求新建议，包括讨论是否操作、如何选择和优先做什么，无需实际操作",
    "B": "要求查阅原始业务记录或执行实际操作，包括查询、创建、修改、完成、记住和遗忘。混合请求含实际操作时选此项",
}
PROMPT = """You are Qwen, created by Alibaba Cloud. You are a helpful assistant.
You should choose one tag from the tag list:
{tags}
Just reply with the chosen tag."""


def endpoint(base, key):
    try:
        url = httpx.URL(base)
    except httpx.InvalidURL:
        raise AssistantError("意图识别服务地址格式无效") from None
    if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
        raise AssistantError("请填写不含凭据和参数的 HTTPS 服务地址")
    if not key.isascii() or not key.isprintable() or " " in key:
        raise AssistantError("意图识别 API 密钥格式无效")
    return url


async def classify(query, has_advice, trace, calls, settings=None):
    try:
        config = service("INTENT", saved=settings)
        key = config.get("DASHSCOPE_API_KEY")
        base = config.get("DASHSCOPE_BASE_URL")
        model = config["DASHSCOPE_INTENT_MODEL"]
        if not key or not base:
            trace["intent_error"] = "unconfigured"
            return None
        url = endpoint(base, key)
    except AssistantError:
        trace["intent_error"] = "configuration"
        return None

    tags = TAGS.copy()
    if has_advice:
        tags["C"] = "追问上一条建议或判断的原因、依据、来源，不要求实际操作"
    prompt = PROMPT.format(tags=json.dumps(tags, ensure_ascii=False, separators=(",", ":")))
    messages = [{"role": "system", "content": prompt}]
    if has_advice:
        messages.append({"role": "assistant", "content": "（上一轮给出了建议）"})
    messages.append({"role": "user", "content": query})
    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            base_url=url,
            timeout=5,
            trust_env=False,
            transport=PublicTransport() if isinstance(settings, UserSettings) else None,
        ) as client:
            response = await client.post(
                "chat/completions",
                headers={"Authorization": "Bearer " + key},
                json={"model": model, "messages": messages, "max_tokens": 8, "temperature": 0},
            )
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        trace["intent_error"] = f"http_{error.response.status_code}"
        return None
    except (httpx.RequestError, AssistantError) as error:
        trace["intent_error"] = type(error).__name__
        return None
    try:
        data = response.json()
        usage = data["usage"]
        tokens_in, tokens_out = usage["prompt_tokens"], usage["completion_tokens"]
        if any(type(n) is not int or n < 0 for n in (tokens_in, tokens_out)):
            raise ValueError
        calls.append(
            {
                "stage": "intent",
                "model": model,
                "input": tokens_in,
                "output": tokens_out,
                "cache_read": 0,
                "elapsed": round(time.perf_counter() - start, 3),
            }
        )
        inspector.record(
            {
                "stage": "intent",
                "requests": [
                    {"model": model, "messages": messages, "max_tokens": 8, "temperature": 0}
                ],
                "usage": calls[-1],
            }
        )
        label = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        trace["intent_error"] = "invalid_response"
        return None
    if not isinstance(label, str) or label.strip() not in tags:
        trace["intent_error"] = "invalid_label"
        return None
    return INTENTS[label.strip()]
