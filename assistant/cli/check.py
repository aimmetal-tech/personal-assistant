import sys

from langchain_core.messages import HumanMessage

from assistant import AssistantError
from assistant.models.chat import Usage, chat_model
from assistant.models.embeddings import embedding_client
from assistant.models.errors import SERVICE_ERRORS, error_message


async def check_services(*, deepseek=False):
    """Probe fixed synthetic inputs, without opening a profile or executing tools."""
    failed = False
    try:
        usage = Usage(chat_model(deepseek=deepseek))
        tool = {
            "name": "confirm",
            "description": "确认连接测试",
            "input_schema": {
                "type": "object",
                "properties": {"value": {"type": "string", "enum": ["ok"]}},
                "required": ["value"],
            },
        }
        reply = await usage.ask(
            "check", [HumanMessage("请调用 confirm，参数 value 填 ok。")], [tool], "confirm"
        )
        if (
            len(reply.tool_calls) != 1
            or reply.tool_calls[0]["name"] != "confirm"
            or reply.tool_calls[0]["args"] != {"value": "ok"}
        ):
            raise AssistantError("未返回预期的工具调用")
        call = usage.calls[0]
        print(f"聊天检查通过，工具调用有效，输入 {call['input']}、输出 {call['output']} Token")
    except SERVICE_ERRORS as error:
        failed = True
        print(f"聊天检查失败，{error_message(error)}", file=sys.stderr)
    try:
        async with embedding_client() as client:
            vectors = await client.embed(["连接测试", "示例日程"])
            print(f"嵌入检查通过，返回 {len(vectors)} 条 {vectors.shape[1]} 维向量")
    except SERVICE_ERRORS as error:
        failed = True
        print(f"嵌入检查失败，{error_message(error)}", file=sys.stderr)
    return int(failed)
