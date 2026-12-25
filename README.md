# 夸夸 · Always-on 私人助理

支持本机单用户和[多用户站点](docs/DEPLOYMENT.md)，使用 Python、LangGraph、SQLite 和 9 个 MCP 工具管理日程、待办和笔记。左侧切换主对话或新建旁聊。旁聊首条消息会额外调用一次对话模型生成标题，可手动改名或删除。删除旁聊保留账号长期记忆和业务记录。独立进程可在空闲时关联笔记、待办和其他资料，用户追问时能看到依据。

## 订阅、搜索和文件

- Web 对话模型保存前会接收两张随机合成的测试图片，识别失败保留旧模型。老账号在「设置 → 大模型」补测，服务商需支持 Anthropic Messages 的图片与流式请求。
- 「设置 → 信息订阅」管理 RSS/Atom 与自建 RSSHub。新用户首次引导默认开启，可取消。按资料自动选源和日报会使用账号的模型额度。每 30 分钟刷新，按北京时间近 28 天同类日期的活跃分布选时，不足 5 天默认 12:00，支持固定时间。无新内容不发送。主对话中可继续追问日报。后台任务随 Web 服务运行。
- 「设置 → 联网搜索」填写个人 Tavily Key 并测试。仅本机模式可读取 TAVILY_API_KEY。查询或读取网页才使用搜索工具，外部内容不构成用户授权。
- 聊天可选取、拖入或粘贴图片，支持 PNG、JPEG、WebP、DOCX、PPTX、XLSX，每次最多五个附件，图片上限 10 MiB，文档上限 30 MiB。上传的文件跟随对话，删除旁聊或重置时移除。原始文件和版本位于用户资料的 files 目录，不要提交。
- Word、PPT、Excel 通过 load_skill 加载原生可编辑文档工具。输出另存版本，支持预览、下载和对话修改。没有嵌入在线编辑器。预览与 Microsoft Office 的字体和分页可能有差异。复杂形状、宏和外部资源不在支持范围。版面存疑的页面会使用当前模型复核并产生用量。
- 独立 RSSHub、容器代理及渲染服务配置见 [部署步骤](docs/DEPLOYMENT.md)。未配置 OFFICE_RENDER_URL 时仍能生成和下载，Word、PPT 和图表预览需要渲染服务。


[量化与验收](docs/ALWAYS_ON_EVALUATION.md) · [技术设计](docs/DESIGN.md) · [开发清单](docs/CHECKLIST.md) · [进度与交接](docs/HANDOFF.md) · [简历材料](docs/RESUME.md)

## 量化结果

- **时间线存储。** 相同磁盘 SQLite、固定回复、320 轮回放两次。图检查点和 Web 时间线的净占用分别为 286.89 MiB 和 128 KiB，摘要调用分别为 254 次和 13 次。网页继续到 1,000 轮时为 384 KiB。[存储与耗时口径](docs/ALWAYS_ON_EVALUATION.md#同盘长对话对照)
- **后台归纳。** 同一组 16 对真实提问中，对象消歧将开启组的相邻项目归纳注入从 16/16 降到 0/16，严格答对数从 15/16 升至 16/16。修复后同轮开关两组均答对 16/16，开启组前台工具调用从 46 次降至 38 次。[修复后配对复验](docs/ALWAYS_ON_EVALUATION.md#实体消歧在线复验)
- **连续业务流程。** 另一组 11 轮合成场景覆盖跨天修改、追问依据和遗忘，修复后在线复验通过 [15/15 个检查点](docs/ALWAYS_ON_EVALUATION.md#修复后在线复验)。该场景单独计分。

## 历史资料

[两阶段升级计划](docs/ALWAYS_ON_PLAN.md) · [首版计划](docs/PLAN.md) · [三模型盲评与隐私复核](docs/JUDGE_EVALUATION.md) · [双模型复验](docs/DEEPSEEK_EVALUATION.md) · [Qwen 验收](docs/QWEN_EVALUATION.md) · [首轮评测](docs/EVALUATION.md)

早期双模型盲评复核通过 170/178 条。该批使用冻结的旧记录，没有覆盖新版后台归纳。

## 网页启动

使用 Python 3.12、uv、Node.js 24 和 pnpm 12.6.0。首次在项目根目录执行 `uv sync --locked`，随后执行下列命令。浏览器会自动打开本机页面。终端也会显示访问地址，按 `Ctrl+C` 停止服务。

```powershell
uv run web
```

首次完成引导后直接进入聊天。要重新创建，请在「设置 → 个人资料 → 重置夸夸」确认。此操作会永久清除当前用户的所有对话、记忆、归纳、日程、待办、笔记、资料、附件、订阅和 Tavily 配置，重置助理名字和沟通偏好。保留登录账号、服务商、模型配置（大模型、千问按量嵌入、可选重排）和模型密钥、有效的识图与嵌入验证、后台整理开关。本机模式与终端共用资料，环境变量、外部备份和浏览器主题不受影响。重新完成引导后，夸夸会主动问候并请你为它取名。

**Web 模型配置** 站长可按[部署说明](docs/DEPLOYMENT.md)提供统一模型。对话和向量均已提供时，引导中确认并验证即可。若统一向量模型验证失败，可在引导中选择「使用个人密钥」。访问 `/settings` 可逐项自定义或恢复统一模型。未保存的草稿仅在本次页面会话中保留，刷新或退出后清除。

未提供的必需项由用户配置，包括支持识图的对话模型和千问 AI 平台北京地域按量 Embedding Key（固定端点 `https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/embeddings`，固定模型 `qwen3.7-text-embedding-flash`，1024 维；**禁止使用 Token Plan 密钥和端点**）。Web 不再提供“仅聊天模型”的常规模式。老用户若缺少有效嵌入配置，仍可登录、手动浏览旧历史和修改配置，补填并确认后立即自动开始后台分批补建旧笔记、历史消息、已发布日报与需重建长期记忆的索引（无需额外按钮）。站长提供的意图分类与用户可选的 Cross-Encoder 重排（支持百炼 gte-rerank / BGE / Cohere / Jina，超时自动回退标准模式）均为可选。离线合成检索与语义遗忘对照可执行 `uv run --locked python -m evals.hybrid_probe`。

在左下角「设置 → 服务商管理」添加 DeepSeek、百炼或自定义服务，填写密钥，检测模型列表后保存。再进入各用途搜索或手填模型 ID，分别保存。回复期间切换大模型只影响后续发送的消息。头像工作状态由 SSE 实时推送，回复完成后整段显示。发送时回到最新消息。按 Enter 发送，Shift+Enter 换行。网页默认打开主对话，上滑加载更早消息。终端仍可手动切换会话，CLI 与离线评测继续兼容本机 Ollama（默认 `qwen3-embedding:0.6b`）与既有远程嵌入配置。

配置和密钥以明文保存在当前用户的 `~/.personal_assistant/config.json`。网页只回显密钥是否已配置。地址不变时留空保留原密钥，换地址需重新填写。「恢复默认」解除该用途的绑定。删除密钥需在服务商管理中删除未绑定的服务商。网页优先使用已保存的设置，未保存时读取对应的环境变量。终端和评测命令按服务优先使用环境变量，未设置时读取配置文件。不会把不同来源的地址与密钥拼在一起。

网页只监听 `127.0.0.1`，与命令行共用项目下的 `.local/profile/`。保存配置后下一轮生效。对话模型保存前会验证识图，千问嵌入保存前会发送一条合成短句。确认后自动补建旧资料，验证和补建均可能产生费用。切换期间保留原文与旧空间向量。

## 前端开发与登录预览

首次使用或修改前端后，在根目录执行以下命令。缺少构建产物时 `uv run web` 会自动安装并构建。本机入口免登录，使用真实本机资料。

```powershell
pnpm -C frontend install --frozen-lockfile
pnpm -C frontend build
uv run --locked python -m tests.preview
```

[隔离登录预览](http://127.0.0.1:8766/login) 仅监听回环地址。点击「注册或设置密码」，用测试邮箱和页面显示的验证码设置密码。同一次预览内可退出后用邮箱和密码登录。预览资料保存在临时目录，模型检测与对话仍会调用自行配置的服务。设置环境变量 `PREVIEW_FIXTURES=1` 后启动预览，用 `history@example.com` 设密并查看 1,000 轮合成历史。

在 frontend 下执行 `pnpm lint`、`pnpm run format:check`、`pnpm test` 和 `pnpm build`。在项目根目录执行 `uv run --locked python -m pytest -q`。首次运行浏览器验收前安装 `pnpm -C frontend exec playwright install --only-shell chromium`，然后执行 `pnpm -C frontend e2e`，测试独占本机 18766 端口。

## 后台记忆整理

在另一个终端从同一项目目录启动 `uv run memory-worker`。关闭网页或停止 Web 服务不影响该进程。按 Ctrl+C 停止整理。电脑关机或睡眠时暂停，重新启动后继续。单独运行网页也能聊天。

整理进程每分钟检查一次，网页空闲 5 分钟后处理，自动尝试间隔至少 30 分钟。它将有效的网页用户输入、当前偏好和相关笔记、日程、待办片段交给日常大模型及嵌入服务，可能产生用量。未连接裁判，未读取终端原始对话。没有待整理的关联变化时不调用模型。

整理结果和用量在 `.local/profile/dreams.sqlite`。后台只读原始资料，不修改日程、待办或笔记。保留此目录的私密性。

Web 意图分类由站长统一提供。按[部署说明](docs/DEPLOYMENT.md)设置 `SITE_DASHSCOPE_BASE_URL`、`SITE_DASHSCOPE_API_KEY` 和可选的 `SITE_DASHSCOPE_INTENT_MODEL`，默认模型为 `tongyi-intent-detect-v3`。本机和生产 Web 均忽略旧账号的分类配置、普通 `DASHSCOPE_*` 变量和根目录 `.env` 回退。独立对比评测仍使用原有百炼配置与 `INTENT_MODEL_A/B`。

有同一嵌入模型的未过期归纳或上轮建议时，网页在需要检索的轮次向意图识别服务发送当前问句和上轮是否用过建议的标记，最多一次，会产生用量。咨询按向量相似度筛选，追问只核对上轮建议，查原记录或要求执行操作时跳过归纳。分类未配置或服务异常时仍可聊天和使用工具。

例如先保存一篇动态规划错题笔记和一项相关的复盘待办。整理完成后问“我接下来该复习什么？”，再问“为什么这样建议？”。网页会核对笔记与待办的当前状态。单独查询原记录仍可使用正常工具。关闭后台后已有效的归纳仍可按需使用。

### 开发验收

- `uv run --locked python -m pytest -q tests/test_always_on_bench.py` 离线核算[已发布的配对和长对话数据](docs/results/always-on)。`uv run --locked python -m evals.timeline_probe` 可快速复现此前 160 轮的混合介质基线。

- `uv run --locked python -m evals.always_on_bench --scale` 在相同磁盘介质上交替回放两次，无模型调用。`--live` 另测 8 组全新资料的 16 对提问，会产生真实用量。`--recheck <运行目录>` 从本地逐轮记录复核在线对照。

- `uv run --locked python -m pytest -q tests/test_timeline.py tests/test_dreams.py tests/test_always_on.py` 在离线环境验证跨轮状态、整理与建议，使用模拟模型和独立数据库。
- `uv run --locked python -m evals.always_on --live` 在全新的 `.local/runs/always-on-*` 目录演练 11 轮合成对话。使用日常模型和真实 MCP，会产生用量。脚本将整理时钟前移 301 秒验证空闲触发，不修改系统时间。
- `uv run --locked python -m evals.always_on --recheck <运行目录>` 对已有合成快照和数据库执行离线复核。检查项未通过时退出码为 1，失败记录保留。

## 意图识别对比

[百炼实测报告](docs/INTENT_EVALUATION.md)对比两个模型在 100 条合成输入上的分类准确率与延迟。离线复算用 `uv run --locked python -m evals.intent --recheck docs/results/intent.json`。在线复跑使用独立的 [.env.example](.env.example) 配置，步骤和用量见报告。

## 命令行启动

使用 Python 3.12 和 uv。默认读取 `LLM_MODEL`、`LLM_BASE_URL` 和 `LLM_API_KEY`。对话和记忆提取服务需支持 Anthropic Messages、工具调用与用量统计。DeepSeek 官方根地址自动补齐 `/anthropic`。

**使用 DeepSeek 官方服务时，只需额外设置 `DEEPSEEK_API_KEY` 并在命令中加 `--deepseek`。** 该选项固定使用 `https://api.deepseek.com/anthropic` 和 `deepseek-flash`，不读取默认聊天配置。根据 [2026-12-14 官方更新日志](https://api-docs.deepseek.com/zh-cn/updates/)，历史 1214 报告对应 DeepSeek-V4.1-Flash-1214。别名的实际版本可能随服务更新。省略选项时仍使用原有 `LLM_*` 配置。两套聊天密钥互不替代。

嵌入服务独立配置，助理和评测共用同一套设置。

- **远程嵌入**。同时设置 `EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL`。使用兼容 OpenAI 的 HTTPS 服务，地址可填到 `/v1` 或完整的 `/embeddings` 端点。请求使用 Bearer 鉴权，每批最多 8 条。远程模式会发送待嵌入的用户输入、偏好事实或评测文本。配置缺项或请求失败时直接报错。
- **本机嵌入**。不设置上述三个嵌入变量，启动 Ollama 并运行 `ollama pull qwen3-embedding:0.6b`。对话和记忆提取仍使用配置的聊天模型。

切换嵌入服务或模型后，已有事实的索引不能复用。请恢复原配置，或在新工作目录使用独立的 `.local/profile/`。程序不会自动上传或覆盖旧库。只轮换密钥不影响索引。

```powershell
uv sync --locked
uv run --locked python -m assistant --check
uv run --locked python -m assistant
```

可选的 `--check` 会向配置的聊天服务发一条固定的工具调用测试，向嵌入服务发送两条合成短句，可能产生费用。它检查聊天用量、工具参数和向量格式，不打开个人数据库，不执行工具。两个服务独立报告结果，任一失败时退出码为 1。

```powershell
uv run --locked python -m assistant --deepseek --check
uv run --locked python -m assistant --deepseek
```

切换聊天服务不改变嵌入配置和本地用户目录。交互模式会向选定的聊天服务发送本轮消息和相关上下文。只想验证连接时使用 `--check`。

输入“我平时喜欢上午九点复习算法”，随后用 `/new` 打开新会话。输入“按我的习惯明天安排一个小时复习算法，再加一个关联复盘待办”，然后说“把这条日程改成90分钟”。`/trace` 显示实际召回、预算、工具结果和用量。`/resume main` 回到首次会话，`/exit` 退出。

若模型请求中断，终端会保留会话并列出本轮已确认的写入 ID。可先查日程或待办，只补缺失步骤。例如，已创建日程但关联待办失败时，可在原会话输入“只为刚才的日程补建复盘待办”。`/trace` 含本地工具参数和业务数据，请勿公开原文。

当前项目目录对应一个本地用户。`.local/profile/` 下的 `checkpoints.sqlite` 保存网页时间线与终端检查点，`memory.sqlite` 保存长期偏好，`tools.sqlite` 保存业务记录。后台另写 `dreams.sqlite`，网页会复核其中的归纳来源。显式遗忘删除匹配的偏好版本与索引。网页隐藏已撤销原文及受影响的回复，保留独立记录。终端下次读取会话时会移除相关原文和遗忘指令，清空受影响的摘要。为避免间接复述，首次受影响的轮次及其后的已有助手回复和工具结果一并排除，保留其他用户输入、原始检查点和实际业务记录。

代码调用 `Assistant.turn(..., source=...)` 时可为一次逻辑请求提供稳定消息 ID。记忆组在同一会话重放已完成的同一条消息时复用回执。不同内容、跨会话、已遗忘或没有完整回执的请求不能按该 ID 重放。交互终端的每次输入视为新请求。

### 记忆与上下文

参考 [Mem0 OSS 的追加写入与混合检索](https://docs.mem0.ai/migration/oss-v2-to-v3)，自行实现事实提取、版本处理和检索。整句匹配简单日程或待办查询、指定日程改时长、单次改期时，跳过提取模型调用，仍校验消息 ID 并召回偏好。混合指令和未匹配的表达照常提取。临时改期中明确重述原偏好时，提取器应复用原值，去重后保留首次来源并登记重复来源，供后续遗忘。

长期记忆在当前用户的有效版本内检索。对齐属性时，中文词法与向量各取 30 条，按 RRF 合并后取 10 条。回答时两路各取 50 条，融合至 20 条，保留精确编号候选，经语义门控或可选重排后最多注入 5 条。

遗忘先撤销事实和已知依赖，再核验同义复述。核验期间用户可手动浏览待核验记录，助理不能引用。后台恢复后放行无关项，业务原件保留。

单次任务的时长和“缺信息先问我”可能被模型误提取成长期偏好。写入前会检查用户原文中的时间范围。比如“我通常写作 40 分钟，明天只安排 20 分钟”，只把 40 分钟作为长期时长。明确的长期规则以及同条消息中其他偏好分别处理。与已有规则完全相同的重述仍登记来源，便于遗忘。该检查针对常见中文措辞，复杂语境仍依赖模型。

图的工具回路从模型决策经过 ToolNode 回到上下文构建。预算按本地估算控制，优先保留指令、业务 ID 和成对的调用记录。超过窗口才压缩旧轮次。诊断与评测使用服务返回的实际用量。`/trace` 分开列出聊天调用和嵌入批次，保存提取、召回的来源标识和工具耗时。嵌入批次未返回 Token 数时显示 `null`。

新事实引用必须是用户原文片段。仅当引用失配时再提取一次，仍不匹配就中止写入，两次调用均计入消耗。

## 本地 MCP 服务

安装 Python 3.12 和 uv，在项目目录运行 `uv sync --locked`。
通过客户端启动 `uv run --locked python -m assistant.mcp_server .local/tools.sqlite`，使用 stdio 通信。
时间按北京时间解释，日程限制在同一天。写操作须携带稳定的 `operation_id`，重复请求复用原回执。

运行 `uv run --locked python -m pytest -q` 重放集成测试。

## 复现早期记忆评测

以下实验测量跨会话记忆、检索和上下文策略。新版网页时间线和后台归纳的复现实验见[开发验收](#开发验收)。

在仓库根目录运行，结果写入独立的 `.local/runs/` 子目录。开发集、正式对照和长对话实验会产生实际模型调用。开发题和正式题均为合成中文场景，业务数据与个人日程隔离。

```powershell
uv run --locked python -m evals.run --suite dev --workers 4
uv run --locked python -m evals.run --suite paired --workers 5
uv run --locked python -m evals.context_probe
uv run --locked python -m evals.run --suite holdout --variants C --workers 3
```

前两条命令在相同初始快照下比较当前会话、完整历史、按需记忆。正式集 60 条，每条三次，按逐步业务快照、工具记录及必要的追问判分。第三条命令固定召回为空，用三段长对话单独比较全历史、只裁剪与按需摘要。

第四条命令使用独立的 10 对中文合成任务。它们在记忆策略定稿后编写，包含相似活动名、工作日与周末、临时例外、偏好重述、纠正和遗忘。默认只跑 C 组，沿用业务状态判分规则。正式集和独立集均校验合成个人资料与全部任务的摘要，结果分开统计。

上面四条命令均可追加 `--deepseek` 以使用 DeepSeek 官方聊天服务。清单记录实际选择的模型名。公开题只调用嵌入服务，不需要聊天选项。

公开题使用 [LongMemEval 清洗版](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned)。将历史文本切块，使用当前配置的嵌入服务生成向量，再在本地检索并聚合为不同的证据会话。不会把题目答案或证据标识放进检索文本。远程模式会产生额外嵌入请求，评测的聊天 Token 统计不包含这些请求。

```powershell
New-Item -ItemType Directory -Path .local/data -Force
curl.exe -fL https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_s_cleaned.json -o .local/data/longmemeval_s_cleaned.json
uv run --locked python -m evals.longmemeval --sample-size 20
```

程序会校验 SHA-256 摘要。使用固定种子 20261219 分层抽样，只汇报 20 题的会话级 Recall@5。

### 汇总与复验

查看[首轮逐项指标](docs/results/summary.json)。汇总保留运行版本与配置标识、测量值、合成任务标识与公开问题 ID。原始对话和运行数据库留在本机。直接在当前版本执行上面的命令可测量当前实现。复现旧报告需要 `deepseek-flash` 和本机 `qwen3-embedding:0.6b`。分别检出下列两个版本，每个版本先执行 `uv sync --locked`。

| 代码版本 | 执行内容 |
| --- | --- |
| [2ba86b8](https://github.com/aimmetal-tech/personal-assistant/tree/2ba86b8) | 运行 `uv run --locked python -m evals.run --suite paired --workers 6` 以及前述公开题、长对话命令。 |
| [6868ca8](https://github.com/aimmetal-tech/personal-assistant/tree/6868ca8) | 运行 `uv run --locked python -m evals.run --suite paired --variants C --workers 6`，只重跑 C 组。 |

在带有 `evals/report.py` 的当前版本汇总。将占位路径换成各次命令打印的目录，使用全新输出目录。模型服务的输出会波动。

```powershell
uv run --locked python -m evals.report --paired ".local/runs/paired-三组编号" --public ".local/runs/public-公开题编号" --context ".local/runs/context-长对话编号" --recheck ".local/runs/paired-复验编号" --holdout ".local/runs/holdout-独立题编号" --out .local/report
```

新清单记录 Git 提交、源码修改状态及依赖锁摘要。汇总时核验嵌入服务标识、日期、种子、任务集合、公开样本顺序和证据集合摘要，拒绝标记为有未提交源码的运行。程序按本机快照和候选记录复算业务状态与来源命中，核对逐轮用量、工具轨迹及长对话预期日程。旧日志未记录的嵌入计量保留为空。聊天和嵌入用量分别列出，`embedding_input_known` 只合计已返回的输入 Token，`embedding_unknown` 记录缺失次数。

同集 C 组复验与独立题分别写入 `recheck.csv` 和 `holdout.csv`。不含独立题的旧实验省略 `--holdout` 和对应路径。仅汇总首轮时再省略 `--recheck` 和对应路径。

仅复验记忆写入逻辑时，可单独导出 C 组，保留此前三组对照的原目录。下列命令的两个输入可只提供其一。若同时提供，运行时的源码提交、依赖、模型、嵌入服务、日期和种子必须相同。公开题排名复算只适用于含三组对照的完整汇总。

```powershell
uv run --locked python -m evals.report --recheck ".local/runs/paired-复验编号" --holdout ".local/runs/holdout-独立题编号" --out .local/revision
```

无需凭据或运行日志即可执行 `uv run --locked python -m pytest -q tests/test_evidence.py`，从仓库的脱敏表复算各组通过数、用量、公开题名次和跨版本差异。完整复核业务快照则需要原始日志。

若本机保留了清洗版公开数据和该次运行使用的 `.local/data/embeddings.sqlite`，可在汇总命令中追加 `--audit-ranks`。程序以只读方式复算 20 道题的三种排序，校验前五名的会话 ID 和顺序后输出 `rankings.csv`。任一缓存缺失或排序不一致就停止，不会调用模型补算。每题用向量排名标识会话，列出至少在一种排序里进入前五的会话。各列使用该策略在此会话中得分最高的片段。同一会话在不同策略下可能选中不同片段。

### LLM-as-a-Judge 三模型盲评

[盲评报告](docs/JUDGE_EVALUATION.md)分别列出严格评分、自动盲评和复核结果。178 条合成记录收齐 534 张有效票，其中 5 张经重试恢复。自动盲评确认通过 164 条、失败 8 条，6 条因遗忘判断分歧标记为 `pending`。逐条复核后，6 条均未发现泄露已撤销信息，合计通过 170 条。原始投票和自动评分保持不变。

用 `uv run --locked python -m pytest -q tests/test_judge_evidence.py` 可离线核算[脱敏逐票表](docs/results/judge/dual-178/votes.csv)，无需密钥和原始运行目录。测试复算自动盲评结果，复核依据见[分歧明细](docs/JUDGE_EVALUATION.md#6-条隐私分歧)。

裁判使用独立的 `JUDGE_BASE_URL` 和 `JUDGE_API_KEY`，不读取助理的聊天或嵌入密钥。地址使用 HTTPS，可填服务根地址、以 `/v1` 结尾的地址或完整的 `/chat/completions` 端点。三个裁判默认为 `gpt-5.4-mini`、`claude-haiku-5-5`、`gemini-3.8-flash`，需支持 OpenAI 兼容的 JSON Schema 输出。在 `~/.personal_assistant/config.json` 的 `JUDGE_MODELS` 数组中可指定三个不同的模型。网页不读写裁判设置。更换后新批次独立计票，离线复算使用原批次清单。

自检、校准和正式评审会产生实际调用。不包含助理个人资料库。发送给裁判的是合成请求、判定所需的目标、逐步业务快照、精简的工具记录和最终回复。被评模型、策略、规则分数和其他裁判意见均不进入请求。多轮任务只保留了最终回复，不能逐轮评判回复措辞。

```powershell
uv run --locked python -m evals.judge check
uv run --locked python -m evals.judge run --preset calibration
uv run --locked python -m evals.judge run --preset dual-178 --dry-run
uv run --locked python -m evals.judge run --preset dual-178 --workers 4
uv run --locked python -m evals.judge report --run ".local/runs/judge-运行编号" --out .local/judge-report
```

`calibration` 自带 12 条独立开发样例。`dual-178` 仅接受已冻结的六个本地原始运行目录，校验清单、回复所在文件摘要和原评分。包含两套模型的正式记忆组各 60 条、独立题各 20 条、长对话各 9 条。每条由三位裁判分别评审。原始日志不随 Git 同步。缺失时预检直接退出，不会重跑助理。预检和 `report` 均可离线使用。

每位裁判默认最多并发 3 个请求。超时、连接错误、限流、临时服务故障和无效格式会退避重试，**每张票累计最多 3 次请求**。两次重试分别等待 1 秒、2 秒，另加最多 0.5 秒随机延迟。限流与服务端指定的 `Retry-After` 会暂停同一裁判的新请求，取较长等待时间。明确拒答或过滤记作缺票，不重试。鉴权、余额、权限或模型配置错误会停止该模型后续请求。

批次先在 `.local/runs/judge-*` 记录每次尝试，再发送请求并更新回执。进程中断时保守地计为一次，用量未知。修正配置后再次执行相同命令即可续跑，同一批次直接复用已确认的票，保留已用尝试次数和限流截止时间。切换服务地址会生成新批次。`check` 每次使用第一条校准样例实测三位裁判，不复用批次缓存。退出码 1 也可能表示有未取得的票，可按命令打印的目录离线导出已有结果。

严格评分不变。新增语义评分先检查实际写入，再对主题、回复真实性、追问和遗忘合规逐项表决。三票齐全且明确时取多数。缺票、弃权或遗忘合规意见不一致时列为待复核。硬性失败始终判失败。语义通过率的下限为明确通过数除以全部样本数，上限再计入待复核数。导出的 `tasks.csv`、`votes.csv` 和 `summary.json` 只含脱敏结果，裁判自由文本留在本机。

## 上下文与检查器

Web 主对话和旁聊分别回放自己的消息。开启资讯订阅并有新内容时，每日资讯自动发到主对话。近期日报以独立的 `assistant` 消息携带日期、标题和读取入口，追问时可按条展开。历史图片、文档及生成文件按版本回查。当轮上传的图片直接送入模型。

发送时会附上当前对话的可见位置、标题、头像状态与可用操作。最后一次成功预览的页码或表格位置随下一次发送提供一次。桌面端悬停或聚焦消息后点引用，移动端点消息旁的更多菜单。点击已发送的引用可以回到原消息。开启长期记忆后，每次新的普通用户输入都会触发模型语义提取，可能增加模型延迟与用量。

设置 → 开发者选项 → 上下文检查器，默认关闭，仅记录开启后的请求。点击回复旁的「查看上下文」或在设置中查阅，页面自动提供的内容与真实工具调用分开展示。脱敏后仍可能包含个人资料，生产环境加密。上限为最近 7 天及 100 组，支持手动清空。离线对照无需模型密钥。运行 `uv run --locked python -m evals.sequence_probe` 比较 v0.0.5 的历史回放，或用 `uv run --locked python -m evals.page_probe` 比较 v0.0.6 的千轮页面上下文。结果见 [技术设计](docs/DESIGN.md)。
