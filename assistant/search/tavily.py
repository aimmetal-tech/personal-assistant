"""Per-account Tavily access; credentials never enter model arguments."""

import os

import httpx

from assistant import AssistantError
from assistant.models.settings import UserSettings


def key(saved):
    if saved.get("TAVILY_DISABLED"):
        return ""
    return saved.get("TAVILY_API_KEY") or (
        "" if isinstance(saved, UserSettings) else os.getenv("TAVILY_API_KEY", "")
    )


async def request(secret, path, **payload):
    if not secret or not secret.isascii() or not secret.isprintable():
        raise AssistantError("请填写有效的 Tavily API Key")
    try:
        async with httpx.AsyncClient(
            base_url="https://api.tavily.com",
            proxy=os.getenv("TOOLS_PROXY"),
            trust_env=False,
            timeout=25,
            headers={"Authorization": "Bearer " + secret},
        ) as client:
            response = await client.post(path, json=payload) if payload else await client.get(path)
            response.raise_for_status()
            result = response.json()
            if path == "usage":
                if not isinstance(result, dict) or "key" not in result:
                    raise AssistantError("无法验证 Tavily 用量")
                return True
            if path == "extract" and not result["results"]:
                raise AssistantError("未能读取网页正文")
            return [
                {
                    "title": item.get("title", "")[:160],
                    "url": item["url"],
                    "content": (item.get("raw_content") or item.get("content") or "")[
                        : 3500 if path == "extract" else 480
                    ],
                }
                for item in result["results"][:5]
            ]
    except httpx.HTTPStatusError as exc:
        raise AssistantError(
            f"Tavily 请求失败（HTTP {exc.response.status_code}），请检查密钥与额度"
        ) from None
    except AssistantError:
        raise
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        raise AssistantError("Tavily 网络或响应异常") from None
