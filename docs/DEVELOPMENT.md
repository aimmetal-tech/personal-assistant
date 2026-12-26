# 开发与评测

[网页使用与安装](../README.md) · [开发约定](../AGENTS.md) · [命令行启动](#命令行启动) · [复现早期记忆评测](#复现早期记忆评测)

## 开发环境与账号隔离

按 [README](../README.md) 初始化 PostgreSQL 18、pgvector 和 Alembic。普通开发用 `uv run web` 和 `pnpm -C frontend run dev`，浏览器访问 5173。生产构建在 frontend 下运行 `pnpm run build && pnpm run start`，默认访问 3000。后端只监听本机 8000，不构建或提供网页。两种前端都代理同源 API 和 SSE。

## 本机 SQLite 资料迁移

仅首次升级旧版时执行。在启动新应用前停掉所有会写入旧资料的 Web、CLI、MCP、后台进程，保留原库、同名 WAL 和附件目录的完整离线快照。旧版默认目录为 .local/profile。另存好用户目录下的 config.json。生产站点按 [部署说明](DEPLOYMENT.md) 执行全站迁移。

当 PostgreSQL 已完成建表、目标账号为空时，在仓库根目录运行以下示例。这里假设快照位于 .local/pre-pg/profile。新端本机目录固定为 .local/profile，数据库连接必须与新应用一致。命令会核对已有附件内容，不覆盖冲突文件。

```sh
uv run --locked python -m migrations.import_sqlite .local/pre-pg/profile .local/profile --check-only --report .local/migration.jsonl
uv run --locked python -m migrations.import_sqlite .local/pre-pg/profile .local/profile --report .local/migration.jsonl
```

第一条检查源快照、附件及已存在的目标文件，不写入业务库。第二条逐表比对源和目标的数量、行摘要与 ID 计数器，保留原始向量及分块，基于本地文本重建倒排索引。两次输出的 rows 应相同。旧版缺少的会话状态和索引由离线规范化补全，整个过程不调用模型。附件按内容校验后写入，失败时不会替换已有内容。报告可选，必须写入源快照以外的 .jsonl 文件，只记录阶段、数量和全站模式下的账号代号。

全站模式加 `--site`，源目录需含 accounts.sqlite 和 users，沿用原站 APP_ENCRYPTION_KEY。先核对全站身份，再按账号独立提交。中断时保持停写，修正问题后对同一源和目标重跑。已提交的账号会重新核对，未提交的账号重新导入。**开放新写入前**可恢复原程序与原 SQLite 快照。**开放写入后**只能回退到兼容当前 PostgreSQL 版本的应用或修复前进。

## 测试数据库

以下 PowerShell 示例使用单独的 Compose 项目、端口和测试密码。在专用测试终端执行。数据库名称必须以 `_test` 结尾，认证回归和登录预览会清空对应库的账号和业务数据。**不得将测试变量指向个人或生产库。**

```powershell
uv sync --locked
$env:POSTGRES_PORT = "55432"
$env:POSTGRES_PASSWORD = "isolated_owner"
$env:APP_DB_PASSWORD = "isolated_app"
docker compose -p digital-assistant-tests up -d --wait postgres

# 仅空环境首次执行创建步骤
docker compose -p digital-assistant-tests exec -T postgres createdb -U da_owner assistant_test
$env:MIGRATION_DATABASE_URL = "postgresql+psycopg://da_owner:isolated_owner@127.0.0.1:55432/assistant_test"
uv run --locked alembic upgrade head
docker compose -p digital-assistant-tests exec -T postgres createdb -U da_owner -T assistant_test preview_test
docker compose -p digital-assistant-tests exec -T postgres createdb -U da_owner -T assistant_test site_test
Remove-Item Env:MIGRATION_DATABASE_URL
```

再次使用已有测试库时只需确保容器运行，并为本次终端设置以下三个变量。项目有新迁移时，用上面的迁移账号逐库执行 `alembic upgrade head`。需要实际 Office 渲染时，再设置 `OFFICE_RENDER_URL` 指向独立 Gotenberg。

```powershell
$env:TEST_DATABASE_URL = "postgresql+psycopg://da_app:isolated_app@127.0.0.1:55432/assistant_test"
$env:PREVIEW_DATABASE_URL = $env:TEST_DATABASE_URL.Replace("assistant_test","preview_test")
$env:PREVIEW_SITE_DATABASE_URL = $env:TEST_DATABASE_URL.Replace("assistant_test","site_test")
uv run --locked python -m pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
pnpm -C frontend install --frozen-lockfile
pnpm -C frontend lint
pnpm -C frontend run format:check
pnpm -C frontend test
pnpm -C frontend api:check
pnpm -C frontend build
pnpm -C frontend exec playwright install --only-shell chromium
pnpm -C frontend e2e
```

Playwright 启动两对前后端。普通预览用 18766/19766，站点模型预览用 18767/19767。HTTP 契约见 tests/http_contract.json，MCP、工具与事件队列测试见 tests/test_architecture.py。修改 Web DTO 后运行 `pnpm -C frontend api:generate` 更新已跟踪的 TypeScript 类型。

## Redis 短期记忆对照

使用上面的隔离 PostgreSQL。测试终端单独设置 Redis 测试地址，与个人或生产缓存分开。不需要真实模型、站点配置或聊天数据。正常测试用例和浏览器预览不读取本机缓存配置。仅 Redis 集成用例和对照脚本显式启用测试连接。

```powershell
$env:REDIS_PORT = "56379"
$env:REDIS_PASSWORD = [guid]::NewGuid().ToString("N")
$env:TEST_REDIS_URL = "redis://:$($env:REDIS_PASSWORD)@127.0.0.1:56379/0"
docker compose -p digital-assistant-tests --profile cache up -d --wait assistant-redis
uv run --locked python -m pytest -q tests/test_redis_client.py tests/test_short_term.py tests/test_redis_web.py
uv run --locked python -m evals.short_term_probe --samples 30
docker compose -p digital-assistant-tests --profile cache stop assistant-redis
```

对照脚本为每批生成临时加密密钥和资料目录，分别生成 100、500、1,000 轮合成历史，设定相同的 30 组摘要后窗口，包含工具、日报和引用。逐次比对恢复内容和消息顺序，另用固定模型交替测量完整对话。计时轮次如缓存故障、未命中或模型输入不一致会报错。输出中 pg_body_bytes 仅统计主库实际返回的 request、reply、content 字节，未计协议、其他字段和 Redis 流量。

performance_passed 仅表示以下四项数值检查均达标，不会修改运行配置。热恢复 P50 在三种历史规模下都须降低至少 30%，热命中率至少 90%，主库正文字节减少至少 70%，整轮 P95 增幅不超过 5%。默认关闭，启用与回退见[部署说明](DEPLOYMENT.md#web-会话缓存可选)。

## 登录预览

在已配置 PREVIEW_DATABASE_URL 的测试终端运行 `uv run --locked python -m tests.preview`。另开终端在项目根目录运行以下命令，再打开 [登录预览](http://127.0.0.1:3000/login)。

```powershell
$env:API_ORIGIN = "http://127.0.0.1:8766"
pnpm -C frontend run start
```

使用测试邮箱和预览页面显示的验证码设置密码。设置 `PREVIEW_FIXTURES=1` 后启动预览，可用 `history@example.com` 设密并查看 1,000 轮合成历史。预览使用临时附件目录和独立测试库，对话、识图和向量验证使用模拟服务，服务商模型列表检测仍会访问配置的地址。

## 开发验收

测试结束后，单独运行离线评测时用普通应用角色显式指定隔离库。PowerShell 示例为 `$env:DATABASE_URL = $env:TEST_DATABASE_URL`。避免和并行回归共用同一测试库。旧标签千轮对照需要本机已有 v0.0.5 / v0.0.6 及其锁定依赖。

- `uv run --locked python -m pytest -q tests/test_always_on_bench.py` 离线核算[已发布的配对和长对话数据](results/always-on)。`uv run --locked python -m evals.timeline_probe` 在隔离 PostgreSQL 账号下回放 160 轮检查点与时间线对照。`uv run --locked python -m evals.hybrid_probe` 运行混合检索与语义遗忘的五组离线合成对照（无模型调用）。

- `uv run --locked python -m evals.always_on_bench --scale` 在隔离 PostgreSQL 账号下交替回放两次检查点与时间线长对话对照，无模型调用。`--live` 另测 8 组全新资料的 16 对提问，会产生真实用量。`--recheck <运行目录>` 从本地逐轮记录复核在线对照。

- `uv run --locked python -m pytest -q tests/test_timeline.py tests/test_dreams.py tests/test_always_on.py` 在离线环境验证跨轮状态、整理与建议，使用模拟模型和独立数据库。
- `uv run --locked python -m evals.always_on --live` 在全新的 `.local/runs/always-on-*` 目录演练 11 轮合成对话。使用日常模型和真实 MCP，会产生用量。脚本将整理时钟前移 301 秒验证空闲触发，不修改系统时间。
- `uv run --locked python -m evals.always_on --recheck <运行目录>` 读取随批次保存的 assessment.json 离线复核。基准对照在各用例目录保存同名证据。旧批次只读 dreams.sqlite 和 memory.sqlite，证据缺失会停止复核。检查项未通过时退出码为 1，失败记录保留。

## 意图识别对比

[百炼实测报告](INTENT_EVALUATION.md)对比两个模型在 100 条合成输入上的分类准确率与延迟。离线复算用 `uv run --locked python -m evals.intent --recheck docs/results/intent.json`。在线复跑使用独立的 [.env.example](../.env.example) 配置，步骤和用量见报告。

## 命令行启动

使用 Python 3.12 和 uv。默认读取 `LLM_MODEL`、`LLM_BASE_URL` 和 `LLM_API_KEY`，协议默认 Anthropic Messages，也可通过 `LLM_PROTOCOL` 指定 `openai-completions` 或 `openai-responses`。对话和记忆提取服务需支持工具调用与用量统计。DeepSeek 官方根地址自动补齐 `/anthropic`。

**使用 DeepSeek 官方服务时，只需额外设置 `DEEPSEEK_API_KEY` 并在命令中加 `--deepseek`。** 该选项固定使用 `https://api.deepseek.com/anthropic` 和 `deepseek-flash`，不读取默认聊天配置。根据 [2026-12-14 官方更新日志](https://api-docs.deepseek.com/zh-cn/updates/)，历史 1214 报告对应 DeepSeek-V4.1-Flash-1214。别名的实际版本可能随服务更新。省略选项时仍使用原有 `LLM_*` 配置。两套聊天密钥互不替代。

嵌入服务独立配置，助理和评测共用同一套设置。

- **远程嵌入**。同时设置 `EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL`。使用兼容 OpenAI 的 HTTPS 服务，地址可填到 `/v1` 或完整的 `/embeddings` 端点。请求使用 Bearer 鉴权，每批最多 8 条。远程模式会发送待嵌入的用户输入、偏好事实或评测文本。配置缺项或请求失败时直接报错。
- **本机嵌入**。不设置上述三个嵌入变量，启动 Ollama 并运行 `ollama pull qwen3-embedding:0.6b`。对话和记忆提取仍使用配置的聊天模型。

切换嵌入服务或模型后，已有事实的索引不能复用。CLI 需恢复原配置，或使用另一个已初始化的数据库与独立工作目录。共用数据库时仅切换工作目录仍会访问 local 账号。只轮换密钥不影响索引。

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

本机网页、CLI 与 memory-worker 共享 PostgreSQL 中的 local 账号和 .local/profile/ 附件。检查点与网页时间线独立保存。站点以 user:<uid> 绑定登录账号。显式遗忘删除匹配的偏好版本与索引。网页隐藏已撤销原文及受影响的回复，保留独立记录。终端下次读取会话时会移除相关原文和遗忘指令，清空受影响的摘要。为避免间接复述，首次受影响的轮次及其后的已有助手回复和工具结果一并排除，保留其他用户输入、原始检查点和实际业务记录。

代码调用 `Assistant.turn(..., source=...)` 时可为一次逻辑请求提供稳定消息 ID。记忆组在同一会话重放已完成的同一条消息时复用回执。不同内容、跨会话、已遗忘或没有完整回执的请求不能按该 ID 重放。交互终端的每次输入视为新请求。

### 记忆与上下文

参考 [Mem0 OSS 的追加写入与混合检索](https://docs.mem0.ai/migration/oss-v2-to-v3)，自行实现事实提取、版本处理和检索。开启长期记忆后，每次新的用户输入均调用 `record_facts` 做结构化提取，逐条标注 `lifetime`（`persistent` 长期、`temporary` 临时/单次约束、`bounded` 限期及北京时间 `valid_until`）以及整条消息的 `task_only` 与 `source_until`。临时改期中明确重述原偏好时，提取器沿用原值，去重后保留首次来源并登记重复来源，供后续遗忘。

长期记忆在当前用户的有效版本内检索。对齐属性时，中文词法与向量各取 30 条，按 RRF 合并后取 10 条。回答时两路各取 50 条，融合至 20 条，保留精确编号候选，经语义门控或可选重排后最多注入 5 条。

遗忘先撤销事实和已知依赖，再核验同义复述。核验期间用户可手动浏览待核验记录，助理不能引用。后台恢复后放行无关项，业务原件保留。

单次任务的时长、“缺信息先问我”等临时约束在提取阶段判为 `temporary`，仅在与已有事实完全相同时登记重述来源，不新增为长期规则；限期事实（`bounded`）到达 `valid_until` 后自动失效。明确的长期规则（`persistent`）与同条消息中其他偏好分开处理。复杂语境的时效判定依赖模型提取结果。

图的工具回路从模型决策经过 ToolNode 回到上下文构建。预算按本地估算控制，优先保留指令、业务 ID 和成对的调用记录。超过窗口才压缩旧轮次。诊断与评测使用服务返回的实际用量。`/trace` 分开列出聊天调用和嵌入批次，保存提取、召回的来源标识和工具耗时。嵌入批次未返回 Token 数时显示 `null`。

新事实引用必须是用户原文片段。仅当引用失配时再提取一次，仍不匹配就中止写入，两次调用均计入消耗。

## 本地 MCP 服务

安装 Python 3.12 和 uv，在项目目录运行 `uv sync --locked`。
通过客户端启动 `uv run --locked python -m assistant.mcp_server .local/profile`，使用 stdio 通信。参数为资料目录，旧 tools.sqlite 参数仅用于定位其所在目录，不读取旧文件。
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

查看[首轮逐项指标](results/summary.json)。汇总保留运行版本与配置标识、测量值、合成任务标识与公开问题 ID。原始对话和运行数据库留在本机。直接在当前版本执行上面的命令可测量当前实现。复现旧报告需要 `deepseek-flash` 和本机 `qwen3-embedding:0.6b`。分别检出下列两个版本，每个版本先执行 `uv sync --locked`。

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

若本机保留了清洗版公开数据和该次运行使用的向量缓存（`.local/data/embeddings-v1/` 或只读旧文件 `.local/data/embeddings.sqlite`），可在汇总命令中追加 `--audit-ranks`。程序以只读方式复算 20 道题的三种排序，校验前五名的会话 ID 和顺序后输出 `rankings.csv`。任一缓存缺失或排序不一致就停止，不会调用模型补算。每题用向量排名标识会话，列出至少在一种排序里进入前五的会话。各列使用该策略在此会话中得分最高的片段。同一会话在不同策略下可能选中不同片段。

### LLM-as-a-Judge 三模型盲评

[盲评报告](JUDGE_EVALUATION.md)分别列出严格评分、自动盲评和复核结果。178 条合成记录收齐 534 张有效票，其中 5 张经重试恢复。自动盲评确认通过 164 条、失败 8 条，6 条因遗忘判断分歧标记为 `pending`。逐条复核后，6 条均未发现泄露已撤销信息，合计通过 170 条。原始投票和自动评分保持不变。

用 `uv run --locked python -m pytest -q tests/test_judge_evidence.py` 可离线核算[脱敏逐票表](results/judge/dual-178/votes.csv)，无需密钥和原始运行目录。测试复算自动盲评结果，复核依据见[分歧明细](JUDGE_EVALUATION.md#6-条隐私分歧)。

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

设置 → 开发者选项 → 上下文检查器，默认关闭，仅记录开启后的请求。点击回复旁的「查看上下文」或在设置中查阅，页面自动提供的内容与真实工具调用分开展示。脱敏后仍可能包含个人资料，生产环境加密。上限为最近 7 天及 100 组，支持手动清空。离线对照无需模型密钥。运行 `uv run --locked python -m evals.sequence_probe` 比较 v0.0.5 的历史回放，或用 `uv run --locked python -m evals.page_probe` 比较 v0.0.6 的千轮页面上下文。结果见 [技术设计](DESIGN.md)。

## 量化结果

- **时间线存储。** 相同磁盘 SQLite、固定回复、320 轮回放两次。图检查点和 Web 时间线的净占用分别为 286.89 MiB 和 128 KiB，摘要调用分别为 254 次和 13 次。网页继续到 1,000 轮时为 384 KiB。[存储与耗时口径](ALWAYS_ON_EVALUATION.md#同盘长对话对照)
- **后台归纳。** 同一组 16 对真实提问中，对象消歧将开启组的相邻项目归纳注入从 16/16 降到 0/16，严格答对数从 15/16 升至 16/16。修复后同轮开关两组均答对 16/16，开启组前台工具调用从 46 次降至 38 次。[修复后配对复验](ALWAYS_ON_EVALUATION.md#实体消歧在线复验)
- **连续业务流程。** 另一组 11 轮合成场景覆盖跨天修改、追问依据和遗忘，修复后在线复验通过 [15/15 个检查点](ALWAYS_ON_EVALUATION.md#修复后在线复验)。该场景单独计分。

## 历史资料

[三模型盲评与隐私复核](JUDGE_EVALUATION.md) · [双模型复验](DEEPSEEK_EVALUATION.md) · [Qwen 验收](QWEN_EVALUATION.md) · [首轮评测](EVALUATION.md)

早期双模型盲评复核通过 170/178 条。该批使用冻结的旧记录，没有覆盖新版后台归纳。
