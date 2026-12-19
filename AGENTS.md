# 私人助理

```text
digital-assistant/
|-- AGENTS.md
|-- README.md
|-- docs/
|   |-- PLAN.md, DESIGN.md        完整计划与技术设计
|   |-- CHECKLIST.md, HANDOFF.md  开发清单与接手状态
|   `-- figures/                  架构图和上下文流程 SVG
|-- pyproject.toml, uv.lock       Python 3.12，uv 管理
|-- assistant/
|   |-- __init__.py
|   |-- mcp_server.py             本地日程、待办和笔记，事务写入 SQLite
|   `-- tools.py                  stdio 客户端和工具发现
|-- tests/
|   `-- test_tools.py             跨进程读写与重放
`-- .local/                      运行与评测数据，禁止提交
```

- 从根目录执行 `uv sync --locked`。运行 `uv run --locked python -m pytest -q`、`uv run --locked ruff check .` 和 `uv run --locked ruff format --check .`。
- 本地工具服务用 `uv run --locked python -m assistant.mcp_server .local/tools.sqlite`。每个用户和每次独立评测分配单独的数据目录。stdout 只用于 MCP 协议。
- 使用环境变量提供模型配置，禁止提交密钥、对话、原始数据、模型文件和运行目录。新增路径、模块边界、命令和交付物时同步更新此树。
- 接手时先查看 docs/HANDOFF.md 和 docs/CHECKLIST.md。每次交付同步实际完成状态与仍需验证的内容。
- 每轮完成后通过测试、Lint、格式和 Codex 子智能体代码审核。检查状态、工作区及暂存差异，只提交本轮文件，采用 Conventional Commits。
