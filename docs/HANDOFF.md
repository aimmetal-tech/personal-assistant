# 私人助理交接说明

先看 [开发清单](CHECKLIST.md)，需要了解设计取舍时再看 [架构与数据结构](DESIGN.md) 和 [项目计划](PLAN.md)。这里记录可从 Git 恢复的状态。正式数据只引用已完成且有记录的运行。

## 已在 main 验证

- `bb30caa` 提供 9 个真实 MCP 工具、SQLite 持久化和跨进程集成测试。已覆盖日程冲突、重放、空更新、错误类型、重连和待办关联。
- 运行 `uv run --locked python -m assistant`。已在本地用真实模型跨会话创建上午 9 点的复习日程与复盘待办，再把原日程改成 90 分钟。6 项自动化测试已通过。
- 用 Python 3.12 和 uv 在根目录运行 `uv sync --locked`，随后执行 `uv run --locked python -m pytest -q`。
- 模型接口已在开发机试通。新环境需自行提供 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL` 及本地 `qwen3-embedding:0.6b`。私有数据与凭据不入库。

## 下一检查点

首轮 60 条 × 3 组任务已执行，评测代码为 `2ba86b8`，原始计数见 [results/summary.json](results/summary.json)。当前组、完整历史组和自研记忆组分别完成 5、59、59 条。另有 20 道公开题及 3 组长对话对照。正式样本已经冻结，修复后的复验单独记录。后续完成 C 组复验并汇总到 `docs/EVALUATION.md` 和 `docs/RESUME.md`。
