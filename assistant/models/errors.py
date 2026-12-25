import httpx
from anthropic import AnthropicError

from assistant import AssistantError

SERVICE_ERRORS = (ValueError, AnthropicError, httpx.HTTPError, httpx.InvalidURL)


def error_message(error):
    # Remote responses and validation dumps can contain credentials or prompt text.
    if isinstance(error, AssistantError):
        return str(error)
    if isinstance(error, (AnthropicError, httpx.HTTPError)):
        status = getattr(error, "status_code", None) or getattr(
            getattr(error, "response", None), "status_code", None
        )
        if status:
            return f"服务请求失败（HTTP {status}），请核对地址、密钥和模型权限"
        return "无法完成服务请求，请检查网络和服务配置"
    return "服务配置或结构化返回值格式无效"
