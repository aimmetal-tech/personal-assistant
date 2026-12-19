"""Messages API settings and per-request usage accounting."""

import os
import time

from langchain_anthropic import ChatAnthropic


def chat_model():
    base = os.environ["LLM_BASE_URL"].rstrip("/")
    if base == "https://api.deepseek.com":
        base += "/anthropic"
    return ChatAnthropic(
        api_key=os.environ["LLM_API_KEY"],
        base_url=base,
        model=os.environ["LLM_MODEL"],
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
        result = await runnable.ainvoke(messages)
        usage = result.usage_metadata
        if not usage:
            raise ValueError("模型未返回实际 token 用量，无法完成计量")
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
            raise ValueError("模型输出超出上限，未执行未完成的工具调用")
        return result
