# 私人助理

[项目计划](docs/PLAN.md) · [技术设计](docs/DESIGN.md) · [开发清单](docs/CHECKLIST.md) · [进度与交接](docs/HANDOFF.md)

用 Python 在本地管理日程、待办和笔记。每个用户的业务数据存入独立的 SQLite 文件。

## 本地 MCP 服务

安装 Python 3.12 和 uv，在项目目录运行 `uv sync --locked`。
通过客户端启动 `uv run --locked python -m assistant.mcp_server .local/tools.sqlite`，使用 stdio 通信。
时间按北京时间解释，日程限制在同一天。写操作须携带稳定的 `operation_id`，重复请求复用原回执。

运行 `uv run --locked python -m pytest -q` 重放集成测试。
