# 私人助理

[项目计划](docs/PLAN.md) · [技术设计](docs/DESIGN.md) · [开发清单](docs/CHECKLIST.md) · [进度与交接](docs/HANDOFF.md)

基于 Python LangGraph 的命令行助理。用本地 MCP 管理日程、待办和笔记，跨会话记住用户偏好。

## 启动

使用 Python 3.12、uv 和 Ollama。设置 `LLM_MODEL`、`LLM_BASE_URL` 和 `LLM_API_KEY`。服务需支持 Anthropic Messages、工具调用与用量统计。DeepSeek 官方根地址自动补齐 `/anthropic`。嵌入在本机完成，记忆提取和对话会把相关内容发送给已配置的模型服务。

```powershell
uv sync --locked
ollama pull qwen3-embedding:0.6b
uv run --locked python -m assistant
```

输入“我平时喜欢上午九点复习算法”，随后用 `/new` 打开新会话。输入“按我的习惯明天安排一个小时复习算法，再加一个关联复盘待办”，然后说“把这条日程改成90分钟”。`/trace` 显示实际召回、预算、工具结果和用量。`/resume main` 回到首次会话，`/exit` 退出。

当前项目目录对应一个本地用户。对话检查点、长期偏好、业务记录分别位于 `.local/profile/` 的 `checkpoints.sqlite`、`memory.sqlite`、`tools.sqlite`。显式遗忘删除匹配的偏好版本与索引，排除关联轮次、清空受影响的摘要，保留原始检查点和已建日程。

### 记忆与上下文

参考 [Mem0 OSS 的追加写入与混合检索](https://docs.mem0.ai/migration/oss-v2-to-v3)，自行实现事实提取、版本处理和检索。每条新用户消息一次提取，按用户独立数据库、属性和范围选择有效版本。语义候选最多 60 条，FTS5 关键词匹配及实体匹配只影响候选排序。按相关性选前 5 条。中文切分采用双字词，专名优先使用提取时的标签。

图的工具回路从模型决策经过 ToolNode 回到上下文构建。预算按本地估算控制，优先保留指令、业务 ID 和成对的调用记录。超过窗口才压缩旧轮次。诊断与评测使用服务返回的实际用量。

首轮评测后对模型实际使用的记忆加了语义相似度下限 0.50，原始候选仍用于离线消融。新事实引用必须是用户原文片段。仅当引用失配时再提取一次，仍不匹配就中止写入，两次调用均计入消耗。

## 本地 MCP 服务

安装 Python 3.12 和 uv，在项目目录运行 `uv sync --locked`。
通过客户端启动 `uv run --locked python -m assistant.mcp_server .local/tools.sqlite`，使用 stdio 通信。
时间按北京时间解释，日程限制在同一天。写操作须携带稳定的 `operation_id`，重复请求复用原回执。

运行 `uv run --locked python -m pytest -q` 重放集成测试。

## 复现评测

在仓库根目录运行，结果写入独立的 `.local/runs/` 子目录。开发集、正式对照和长对话实验会产生实际模型调用。开发题和正式题均为合成中文场景，业务数据与个人日程隔离。

```powershell
uv run --locked python -m evals.run --suite dev --workers 4
uv run --locked python -m evals.run --suite paired --workers 5
uv run --locked python -m evals.context_probe
```

前两条命令在相同快照下比较当前会话、完整历史、按需记忆。正式集 60 条，每条三次，按工具库最终状态计分。最后一条命令固定召回为空，用三段长对话单独比较全历史、只裁剪与按需摘要。

公开题使用 [LongMemEval 清洗版](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned)。在本地以历史文本分块检索，再聚合为不同的证据会话。不会把题目答案或证据标识放进检索文本。

```powershell
New-Item -ItemType Directory -Path .local/data -Force
curl.exe -fL https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_s_cleaned.json -o .local/data/longmemeval_s_cleaned.json
uv run --locked python -m evals.longmemeval --sample-size 20
```

程序会校验 SHA-256 摘要。使用固定种子 20261219 分层抽样，只汇报 20 题的会话级 Recall@5。

### 汇总与复验

查看[首轮逐项指标](docs/results/summary.json)。汇总只保留测量值、合成任务 ID 与公开问题 ID。原始对话和运行数据库留在本机。下列占位符替换为上面三条实验命令打印的目录，输出位置必须尚未存在。

```powershell
uv run --locked python -m evals.report --paired <三组运行目录> --public <公开题目录> --context <长对话目录> --out .local/report
uv run --locked python -m evals.run --suite paired --variants C --workers 6
```

最后一条只复验记忆组。三组对照需使用完整的 paired 运行，不能把两次不同版本的 C 混在同一批里。
