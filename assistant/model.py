"""Messages API settings and per-request usage accounting."""

import os
import time

import httpx
from langchain_anthropic import ChatAnthropic

from assistant import AssistantError
from assistant.settings import service


def chat_model(*, deepseek=False, settings=None, http=None):
    # Never combine credentials from one provider with another provider's URL.
    names = ("DEEPSEEK_API_KEY",) if deepseek else ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL")
    config = os.environ if deepseek else service("LLM", saved=settings)
    missing = [name for name in names if not config.get(name, "").strip()]
    if missing:
        raise AssistantError("聊天配置缺少 " + "、".join(missing))
    key = config[names[0]]
    if not key.isascii() or not key.isprintable() or " " in key:
        raise AssistantError(f"{names[0]} 格式无效")
    if deepseek:
        base, model = "https://api.deepseek.com/anthropic", "deepseek-flash"
    else:
        base, model = config["LLM_BASE_URL"].rstrip("/"), config["LLM_MODEL"]
    try:
        url = httpx.URL(base)
    except httpx.InvalidURL:
        raise AssistantError("LLM_BASE_URL 地址无效") from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise AssistantError("LLM_BASE_URL 需要不带登录信息的 HTTP 或 HTTPS 地址")
    if base == "https://api.deepseek.com":
        base += "/anthropic"
    return ChatAnthropic(
        http_async_client=http,
        api_key=key,
        base_url=base,
        model=model,
        max_tokens=1024,
        thinking={"type": "disabled"},
        timeout=70,
        max_retries=1,
    )


class Usage:
    def __init__(self, model):
        self.model = model
        self.calls = []

    async def ask(self, stage, messages, tools=None, choice=None):
        runnable = self.model.bind_tools(tools, tool_choice=choice) if tools else self.model
        start = time.perf_counter()
        try:
            result = await runnable.ainvoke(messages)
            usage = result.usage_metadata
        except (AttributeError, TypeError, KeyError, IndexError) as error:
            if isinstance(error, TypeError) and str(error).replace("`", "").startswith(
                "Invalid http_client"
            ):
                raise AssistantError("Messages 客户端调用失败，请检查 HTTP 客户端兼容性") from None
            # Some gateways return a 200 HTML page or an incomplete Messages envelope.
            raise AssistantError("聊天响应格式无效，请检查 Messages 接口地址") from None
        # The adapter may supply a non-empty dictionary of zeros for missing counters.
        if not isinstance(usage, dict) or any(
            type(usage.get(key)) is not int or usage[key] <= 0
            for key in ("input_tokens", "output_tokens")
        ):
            raise AssistantError("模型未返回实际 token 用量，无法完成计量")
        self.calls.append(
            {
                "stage": stage,
                "input": usage["input_tokens"],
                "output": usage["output_tokens"],
                "cache_read": usage.get("input_token_details", {}).get("cache_read", 0),
                "elapsed": round(time.perf_counter() - start, 3),
            }
        )
        if result.response_metadata.get("stop_reason") == "max_tokens":
            raise AssistantError("模型输出超出上限，未执行未完成的工具调用")
        return result
