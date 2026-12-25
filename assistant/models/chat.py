"""Multi-protocol chat models (Anthropic Messages, OpenAI Chat Completions, OpenAI Responses) and usage accounting."""

from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, replace

import httpx
import httpx2
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    message_chunk_to_message,
)

from assistant import AssistantError
from assistant.inspection import traces as inspector
from assistant.models.endpoints import (
    DEFAULT_LLM_PROTOCOL,
    LLM_PROTOCOLS,
    anthropic_base,
    chat_url,
    normalize_base_url,
)
from assistant.models.settings import UserSettings, service
from assistant.network.outbound import MessagesTransport, PublicTransport

_RETRY_STATUSES = (502, 503, 504)


def _text_content(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in (
                "text",
                "output_text",
                "input_text",
            ):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return str(content)


def _parse_tool_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        raise AssistantError("工具参数必须是对象，未执行本次调用")
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as error:
        raise AssistantError("工具参数不完整，未执行本次调用") from error
    if not isinstance(parsed, dict):
        raise AssistantError("工具参数必须是对象，未执行本次调用")
    return parsed


def _data_url(block: dict) -> str | None:
    source = block.get("source")
    if not isinstance(source, dict) or source.get("type") != "base64":
        return None
    mime = source.get("media_type") or "image/png"
    data = source.get("data")
    if not isinstance(data, str) or not data:
        return None
    return f"data:{mime};base64,{data}"


def _completions_messages(messages) -> list[dict]:
    result = []
    for item in messages:
        if isinstance(item, str):
            result.append({"role": "user", "content": item})
            continue
        if isinstance(item, SystemMessage):
            result.append({"role": "system", "content": _text_content(item.content)})
        elif isinstance(item, HumanMessage):
            if isinstance(item.content, list):
                parts = []
                for block in item.content:
                    if isinstance(block, str):
                        parts.append({"type": "text", "text": block})
                    elif isinstance(block, dict):
                        btype = block.get("type")
                        if btype == "text":
                            parts.append({"type": "text", "text": str(block.get("text", ""))})
                        elif btype == "image":
                            uri = _data_url(block)
                            if uri:
                                parts.append({"type": "image_url", "image_url": {"url": uri}})
                        elif btype == "image_url":
                            parts.append(block)
                result.append({"role": "user", "content": parts})
            else:
                result.append({"role": "user", "content": _text_content(item.content)})
        elif isinstance(item, AIMessage):
            text = _text_content(item.content)
            msg: dict = {
                "role": "assistant",
                "content": text if text or not item.tool_calls else None,
            }
            if item.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": tc.get("id") or f"call_{idx}",
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(tc.get("args", {}), ensure_ascii=False),
                        },
                    }
                    for idx, tc in enumerate(item.tool_calls)
                ]
            result.append(msg)
        elif isinstance(item, ToolMessage):
            result.append(
                {
                    "role": "tool",
                    "tool_call_id": item.tool_call_id,
                    "content": _text_content(item.content),
                }
            )
        elif isinstance(item, BaseMessage):
            result.append({"role": "user", "content": _text_content(item.content)})
    return result


def _responses_input(messages) -> tuple[str, list[dict]]:
    instructions_parts = []
    items = []
    for item in messages:
        if isinstance(item, str):
            items.append({"type": "message", "role": "user", "content": item})
            continue
        if isinstance(item, SystemMessage):
            text = _text_content(item.content)
            if text:
                instructions_parts.append(text)
        elif isinstance(item, HumanMessage):
            if isinstance(item.content, list):
                parts = []
                for block in item.content:
                    if isinstance(block, str):
                        parts.append({"type": "input_text", "text": block})
                    elif isinstance(block, dict):
                        btype = block.get("type")
                        if btype == "text":
                            parts.append({"type": "input_text", "text": str(block.get("text", ""))})
                        elif btype == "image":
                            uri = _data_url(block)
                            if uri:
                                parts.append({"type": "input_image", "image_url": uri})
                        elif btype == "input_image":
                            parts.append(block)
                items.append({"type": "message", "role": "user", "content": parts})
            else:
                items.append(
                    {"type": "message", "role": "user", "content": _text_content(item.content)}
                )
        elif isinstance(item, AIMessage):
            text = _text_content(item.content)
            if text:
                items.append(
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": text}],
                    }
                )
            for idx, tc in enumerate(item.tool_calls):
                items.append(
                    {
                        "type": "function_call",
                        "call_id": tc.get("id") or f"call_{idx}",
                        "name": tc["name"],
                        "arguments": json.dumps(tc.get("args", {}), ensure_ascii=False),
                    }
                )
        elif isinstance(item, ToolMessage):
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": item.tool_call_id,
                    "output": _text_content(item.content),
                }
            )
        elif isinstance(item, BaseMessage):
            items.append(
                {"type": "message", "role": "user", "content": _text_content(item.content)}
            )
    return "\n\n".join(instructions_parts), items


def _map_finish_reason(reason: str | None, *, has_tools: bool) -> str:
    if reason == "length":
        return "max_tokens"
    if reason in ("tool_calls", "function_call"):
        return "tool_use"
    if reason in ("stop", "end_turn"):
        return "tool_use" if has_tools else "end_turn"
    return reason or ("tool_use" if has_tools else "end_turn")


def _extract_usage(
    usage: object, *, input_key: str, output_key: str, details_key: str
) -> dict | None:
    if not isinstance(usage, dict):
        return None
    inp = usage.get(input_key)
    out = usage.get(output_key)
    if type(inp) is not int or type(out) is not int:
        return None
    details = usage.get(details_key)
    cached = details.get("cached_tokens", 0) if isinstance(details, dict) else 0
    if type(cached) is not int or cached < 0:
        cached = 0
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": inp + out,
        "input_token_details": {"cache_read": cached},
    }


@dataclass(frozen=True)
class _OpenAIBaseChat:
    endpoint: str
    api_key: str
    model: str
    max_tokens: int
    http: httpx.AsyncClient | None = None
    tools: tuple[dict, ...] = ()
    tool_choice: str | None = None

    def bind_tools(self, tools, tool_choice=None):
        return replace(self, tools=tuple(tools or ()), tool_choice=tool_choice)

    @asynccontextmanager
    async def _client(self):
        if self.http is not None:
            yield self.http
            return
        async with httpx.AsyncClient(
            timeout=70,
            follow_redirects=False,
            event_hooks={"request": [inspector.wire]},
        ) as client:
            yield client

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    async def _post_json(self, payload: dict) -> dict:
        async with self._client() as client:
            for attempt in range(2):
                try:
                    response = await client.post(
                        self.endpoint, headers=self._headers(), json=payload
                    )
                except httpx.TransportError:
                    if attempt == 0:
                        await asyncio.sleep(0.5)
                        continue
                    raise
                if response.status_code in _RETRY_STATUSES and attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                response.raise_for_status()
                try:
                    body = response.json()
                except ValueError:
                    raise AssistantError("聊天响应格式无效，请检查对话接口地址") from None
                if not isinstance(body, dict):
                    raise AssistantError("聊天响应格式无效，请检查对话接口地址")
                return body
        raise AssistantError("无法完成服务请求，请检查网络和服务配置")


@dataclass(frozen=True)
class OpenAICompletionsChat(_OpenAIBaseChat):
    def _payload(self, messages, *, stream: bool) -> dict:
        payload: dict = {
            "model": self.model,
            "messages": _completions_messages(messages),
            "max_tokens": self.max_tokens,
            "stream": stream,
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if self.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": t["input_schema"],
                    },
                }
                for t in self.tools
            ]
            if isinstance(self.tool_choice, str) and self.tool_choice:
                payload["tool_choice"] = {
                    "type": "function",
                    "function": {"name": self.tool_choice},
                }
        return payload

    async def ainvoke(self, messages) -> AIMessage:
        body = await self._post_json(self._payload(messages, stream=False))
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AssistantError("聊天响应格式无效，请检查对话接口地址")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            raise AssistantError("聊天响应格式无效，请检查对话接口地址")
        raw_content = message.get("content")
        if raw_content is not None and not isinstance(raw_content, str):
            raise AssistantError("聊天响应格式无效，请检查对话接口地址")
        raw_calls = message.get("tool_calls") or []
        if not isinstance(raw_calls, list):
            raise AssistantError("聊天响应格式无效，请检查对话接口地址")
        tool_calls = []
        for idx, tc in enumerate(raw_calls):
            if not isinstance(tc, dict) or not isinstance(tc.get("function"), dict):
                raise AssistantError("聊天响应格式无效，请检查对话接口地址")
            fn = tc["function"]
            name = fn.get("name")
            if not isinstance(name, str) or not name:
                raise AssistantError("聊天响应格式无效，请检查对话接口地址")
            tool_calls.append(
                {
                    "id": tc.get("id") or f"call_{idx}",
                    "name": name,
                    "args": _parse_tool_args(fn.get("arguments", "{}")),
                }
            )
        if raw_content is None and not tool_calls:
            raise AssistantError("聊天响应格式无效，请检查对话接口地址")
        stop_reason = _map_finish_reason(choice.get("finish_reason"), has_tools=bool(tool_calls))
        usage = _extract_usage(
            body.get("usage"),
            input_key="prompt_tokens",
            output_key="completion_tokens",
            details_key="prompt_tokens_details",
        )
        return AIMessage(
            content=raw_content or "",
            tool_calls=tool_calls,
            usage_metadata=usage,
            response_metadata={"stop_reason": stop_reason},
        )

    async def astream_phases(self, messages, on_phase) -> AIMessage:
        on_phase("waiting")
        payload = self._payload(messages, stream=True)
        text_parts: list[str] = []
        calls_by_index: dict[int, dict] = {}
        finish_reason: str | None = None
        usage: dict | None = None
        async with self._client() as client:
            for attempt in range(2):
                try:
                    async with client.stream(
                        "POST", self.endpoint, headers=self._headers(), json=payload
                    ) as response:
                        if response.status_code in _RETRY_STATUSES and attempt == 0:
                            await response.aread()
                            await asyncio.sleep(0.5)
                            continue
                        if not response.is_success:
                            await response.aread()
                            response.raise_for_status()
                        async for line in response.aiter_lines():
                            stripped = line.strip()
                            if (
                                not stripped
                                or stripped.startswith(":")
                                or not stripped.startswith("data:")
                            ):
                                continue
                            data_str = stripped[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data_str)
                            except ValueError:
                                raise AssistantError(
                                    "聊天响应格式无效，请检查对话接口地址"
                                ) from None
                            if not isinstance(chunk, dict):
                                raise AssistantError("聊天响应格式无效，请检查对话接口地址")
                            parsed_usage = _extract_usage(
                                chunk.get("usage"),
                                input_key="prompt_tokens",
                                output_key="completion_tokens",
                                details_key="prompt_tokens_details",
                            )
                            if parsed_usage is not None:
                                usage = parsed_usage
                            choices = chunk.get("choices") or []
                            if not choices or not isinstance(choices[0], dict):
                                continue
                            choice = choices[0]
                            if choice.get("finish_reason"):
                                finish_reason = str(choice["finish_reason"])
                            delta = choice.get("delta")
                            if not isinstance(delta, dict):
                                continue
                            if delta.get("reasoning_content") or delta.get("reasoning"):
                                on_phase("thinking")
                            if isinstance(delta.get("content"), str) and delta["content"]:
                                on_phase("reply")
                                text_parts.append(delta["content"])
                            if isinstance(delta.get("tool_calls"), list) and delta["tool_calls"]:
                                on_phase("tool_input")
                                for tc in delta["tool_calls"]:
                                    if not isinstance(tc, dict):
                                        continue
                                    idx = tc.get("index", 0)
                                    slot = calls_by_index.setdefault(
                                        idx, {"id": "", "name": "", "args": []}
                                    )
                                    if isinstance(tc.get("id"), str) and tc["id"]:
                                        slot["id"] = tc["id"]
                                    fn = tc.get("function")
                                    if isinstance(fn, dict):
                                        if isinstance(fn.get("name"), str) and fn["name"]:
                                            slot["name"] += fn["name"]
                                        if isinstance(fn.get("arguments"), str) and fn["arguments"]:
                                            slot["args"].append(fn["arguments"])
                        break
                except httpx.TransportError:
                    if attempt == 0 and not text_parts and not calls_by_index:
                        await asyncio.sleep(0.5)
                        continue
                    raise
        if not finish_reason:
            raise AssistantError("模型回复流中断，请核对对话后重试")
        has_calls = bool(calls_by_index)
        if finish_reason == "length":
            stop_reason = "max_tokens"
        elif finish_reason in ("tool_calls", "function_call"):
            stop_reason = "tool_use"
        else:
            stop_reason = "end_turn" if finish_reason == "stop" else finish_reason
        if has_calls and stop_reason != "tool_use":
            if stop_reason == "max_tokens":
                raise AssistantError("模型输出超出上限，未执行未完成的工具调用")
            raise AssistantError("工具调用未正常结束，未执行本次调用")
        tool_calls = []
        for idx in sorted(calls_by_index):
            slot = calls_by_index[idx]
            if not slot["name"]:
                raise AssistantError("工具调用未正常结束，未执行本次调用")
            tool_calls.append(
                {
                    "id": slot["id"] or f"call_{idx}",
                    "name": slot["name"],
                    "args": _parse_tool_args("".join(slot["args"])),
                }
            )
        return AIMessage(
            content="".join(text_parts),
            tool_calls=tool_calls,
            usage_metadata=usage,
            response_metadata={"stop_reason": stop_reason},
        )


@dataclass(frozen=True)
class OpenAIResponsesChat(_OpenAIBaseChat):
    def _payload(self, messages, *, stream: bool) -> dict:
        instructions, items = _responses_input(messages)
        payload: dict = {
            "model": self.model,
            "input": items,
            "max_output_tokens": self.max_tokens,
            "store": False,
            "stream": stream,
        }
        if instructions:
            payload["instructions"] = instructions
        if self.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t["input_schema"],
                }
                for t in self.tools
            ]
            if isinstance(self.tool_choice, str) and self.tool_choice:
                payload["tool_choice"] = {"type": "function", "name": self.tool_choice}
        return payload

    def _parse_response_object(self, body: dict) -> AIMessage:
        if body.get("error") or body.get("status") == "failed":
            raise AssistantError("模型调用失败，请稍后重试")
        status = body.get("status")
        output = body.get("output")
        if not isinstance(status, str) or not isinstance(output, list):
            raise AssistantError("聊天响应格式无效，请检查对话接口地址")
        text_parts: list[str] = []
        tool_calls: list[dict] = []
        for idx, item in enumerate(output):
            if not isinstance(item, dict):
                continue
            itype = item.get("type")
            if itype == "message":
                for part in item.get("content") or []:
                    if isinstance(part, dict) and part.get("type") in ("output_text", "text"):
                        text = part.get("text")
                        if isinstance(text, str):
                            text_parts.append(text)
            elif itype == "function_call":
                name = item.get("name")
                if not isinstance(name, str) or not name:
                    raise AssistantError("聊天响应格式无效，请检查对话接口地址")
                tool_calls.append(
                    {
                        "id": item.get("call_id") or item.get("id") or f"call_{idx}",
                        "name": name,
                        "args": _parse_tool_args(item.get("arguments", "{}")),
                    }
                )
        incomplete_reason = (
            (body.get("incomplete_details") or {}).get("reason")
            if isinstance(body.get("incomplete_details"), dict)
            else None
        )
        if status == "incomplete":
            if incomplete_reason == "max_output_tokens":
                stop_reason = "max_tokens"
            else:
                raise AssistantError("模型回复流中断，请核对对话后重试")
        elif status == "completed":
            stop_reason = "tool_use" if tool_calls else "end_turn"
        else:
            raise AssistantError("聊天响应格式无效，请检查对话接口地址")
        usage = _extract_usage(
            body.get("usage"),
            input_key="input_tokens",
            output_key="output_tokens",
            details_key="input_tokens_details",
        )
        return AIMessage(
            content="".join(text_parts),
            tool_calls=tool_calls,
            usage_metadata=usage,
            response_metadata={"stop_reason": stop_reason},
        )

    async def ainvoke(self, messages) -> AIMessage:
        body = await self._post_json(self._payload(messages, stream=False))
        return self._parse_response_object(body)

    async def astream_phases(self, messages, on_phase) -> AIMessage:
        on_phase("waiting")
        payload = self._payload(messages, stream=True)
        final_response: dict | None = None
        saw_activity = False
        async with self._client() as client:
            for attempt in range(2):
                try:
                    async with client.stream(
                        "POST", self.endpoint, headers=self._headers(), json=payload
                    ) as response:
                        if response.status_code in _RETRY_STATUSES and attempt == 0:
                            await response.aread()
                            await asyncio.sleep(0.5)
                            continue
                        if not response.is_success:
                            await response.aread()
                            response.raise_for_status()
                        event_name = ""
                        async for line in response.aiter_lines():
                            stripped = line.strip()
                            if not stripped or stripped.startswith(":"):
                                continue
                            if stripped.startswith("event:"):
                                event_name = stripped[6:].strip()
                                continue
                            if not stripped.startswith("data:"):
                                continue
                            data_str = stripped[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data_str)
                            except ValueError:
                                raise AssistantError(
                                    "聊天响应格式无效，请检查对话接口地址"
                                ) from None
                            if not isinstance(chunk, dict):
                                raise AssistantError("聊天响应格式无效，请检查对话接口地址")
                            etype = chunk.get("type") or event_name
                            if etype in (
                                "response.reasoning_summary_text.delta",
                                "response.reasoning_text.delta",
                            ):
                                saw_activity = True
                                on_phase("thinking")
                            elif etype == "response.output_text.delta":
                                saw_activity = True
                                on_phase("reply")
                            elif etype == "response.function_call_arguments.delta" or (
                                etype == "response.output_item.added"
                                and isinstance(chunk.get("item"), dict)
                                and chunk["item"].get("type") == "function_call"
                            ):
                                saw_activity = True
                                on_phase("tool_input")
                            elif etype in ("response.completed", "response.incomplete"):
                                resp = chunk.get("response")
                                if isinstance(resp, dict):
                                    final_response = resp
                            elif etype in ("response.failed", "error"):
                                raise AssistantError("模型调用失败，请稍后重试")
                        break
                except httpx.TransportError:
                    if attempt == 0 and not saw_activity:
                        await asyncio.sleep(0.5)
                        continue
                    raise
        if final_response is None:
            raise AssistantError("模型回复流中断，请核对对话后重试")
        return self._parse_response_object(final_response)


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
    max_tokens = 4096 if settings and settings.get("WEB_PROFILE") else 1024
    if deepseek:
        base, model, protocol = "https://api.deepseek.com/anthropic", "deepseek-flash", "anthropic"
    else:
        raw_base = config["LLM_BASE_URL"]
        base = normalize_base_url(
            raw_base,
            error="LLM_BASE_URL 需要不带登录信息的 HTTP 或 HTTPS 地址",
        )
        model = config["LLM_MODEL"]
        protocol = (config.get("LLM_PROTOCOL") or DEFAULT_LLM_PROTOCOL).strip().lower()
        if protocol not in LLM_PROTOCOLS:
            raise AssistantError("不支持的 LLM_PROTOCOL 接口协议")
    if protocol == "openai-completions":
        return OpenAICompletionsChat(
            endpoint=chat_url(base, protocol),
            api_key=key,
            model=model,
            max_tokens=max_tokens,
            http=http,
        )
    if protocol == "openai-responses":
        return OpenAIResponsesChat(
            endpoint=chat_url(base, protocol),
            api_key=key,
            model=model,
            max_tokens=max_tokens,
            http=http,
        )
    return ChatAnthropic(
        http_async_client=http,
        api_key=key,
        base_url=anthropic_base(base),
        model=model,
        max_tokens=max_tokens,
        thinking={"type": "disabled"},
        timeout=70,
        max_retries=1,
    )


class Usage:
    def __init__(self, model):
        self.model = model
        self.calls = []

    async def ask(self, stage, messages, tools=None, choice=None, *, on_phase=None):
        with inspector.model_call(stage, messages, tools) as event:
            result = await self._ask(stage, messages, tools, choice, on_phase)
            if event is not None:
                event.update(
                    usage=self.calls[-1], response=result.text, tool_calls=result.tool_calls
                )
            return result

    async def _ask(self, stage, messages, tools, choice, on_phase):
        runnable = self.model.bind_tools(tools, tool_choice=choice) if tools else self.model
        start = time.perf_counter()
        try:
            if on_phase is None:
                result = await runnable.ainvoke(messages)
            elif isinstance(runnable, _OpenAIBaseChat):
                result = await runnable.astream_phases(messages, on_phase)
            else:
                on_phase("waiting")
                combined = None
                async for chunk in runnable.astream(messages):
                    if chunk.tool_call_chunks:
                        on_phase("tool_input")
                    elif chunk.text:
                        on_phase("reply")
                    elif isinstance(chunk.content, list) and any(
                        isinstance(b, dict)
                        and b["type"] in ("thinking", "redacted_thinking", "reasoning")
                        for b in chunk.content
                    ):
                        on_phase("thinking")
                    combined = chunk if combined is None else combined + chunk
                if combined is None or not combined.response_metadata.get("stop_reason"):
                    raise AssistantError("模型回复流中断，请核对对话后重试")
                result = message_chunk_to_message(combined)
                # LangChain tolerates partial JSON while streaming. Only complete arguments may reach tools.
                if result.invalid_tool_calls or (
                    result.tool_calls and combined.response_metadata["stop_reason"] != "tool_use"
                ):
                    raise AssistantError("工具调用未正常结束，未执行本次调用")
                for call in combined.tool_call_chunks:
                    if call["args"]:
                        try:
                            args = json.loads(call["args"])
                        except json.JSONDecodeError as error:
                            raise AssistantError("工具参数不完整，未执行本次调用") from error
                        if not isinstance(args, dict):
                            raise AssistantError("工具参数必须是对象，未执行本次调用")
            usage = result.usage_metadata
        except (AttributeError, TypeError, KeyError, IndexError) as error:
            if isinstance(error, TypeError) and str(error).replace("`", "").startswith(
                "Invalid http_client"
            ):
                raise AssistantError("Messages 客户端调用失败，请检查 HTTP 客户端兼容性") from None
            # Some gateways return a 200 HTML page or an incomplete response envelope.
            raise AssistantError("聊天响应格式无效，请检查对话接口地址") from None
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


def chat_http(settings):
    protocol = (
        (service("LLM", saved=settings).get("LLM_PROTOCOL") or DEFAULT_LLM_PROTOCOL).strip().lower()
    )
    if protocol in ("openai-completions", "openai-responses"):
        if isinstance(settings, UserSettings):
            return httpx.AsyncClient(
                transport=PublicTransport(),
                trust_env=False,
                timeout=70,
                follow_redirects=False,
                event_hooks={"request": [inspector.wire]},
            )
        return httpx.AsyncClient(
            timeout=70,
            follow_redirects=False,
            event_hooks={"request": [inspector.wire]},
        )
    if isinstance(settings, UserSettings):
        return httpx2.AsyncClient(
            transport=MessagesTransport(),
            trust_env=False,
            timeout=70,
            event_hooks={"request": [inspector.wire]},
        )
    if inspector.current.get():
        return httpx2.AsyncClient(timeout=70, event_hooks={"request": [inspector.wire]})
    return nullcontext()
