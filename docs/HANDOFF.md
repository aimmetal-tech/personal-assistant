# 私人助理交接说明

先看 [开发清单](CHECKLIST.md)，需要了解设计取舍时再看 [架构与数据结构](DESIGN.md) 和 [项目计划](PLAN.md)。这里记录可从 Git 恢复的状态。正式数据只引用已完成且有记录的运行。

## 已在 main 验证

- `bb30caa` 提供 9 个真实 MCP 工具、SQLite 持久化和跨进程集成测试。已覆盖日程冲突、重放、空更新、错误类型、重连和待办关联。
- 运行 `uv run --locked python -m assistant`。已在本地用真实模型跨会话创建上午 9 点的复习日程与复盘待办，再把原日程改成 90 分钟。6 项自动化测试已通过。
- 用 Python 3.12 和 uv 在根目录运行 `uv sync --locked`，随后执行 `uv run --locked python -m pytest -q`。
- 模型接口已在开发机试通。新环境需自行提供 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL` 及本地 `qwen3-embedding:0.6b`。私有数据与凭据不入库。

## 下一检查点

已冻结 30 对中文任务。6 个独立开发样例已完成三组共 18 次运行。公开题为清洗版 LongMemEval_S，抽测 20 道。按 [README](../README.md) 复现三组正式对照、上下文和检索消融。正式报告将写入 `docs/EVALUATION.md`，简历描述将写入 `docs/RESUME.md`。勿将开发集得分写作正式结果。
