# Always-on 私人助理技术设计

## 独立网页与 API

浏览器只访问 Node 的一个地址。Fastify 从 `frontend/dist/` 提供静态页面，同源代理保留 Cookie、来源和 SSE 流。FastAPI 负责业务接口和健康检查，生产关闭交互文档。Web、CLI、Worker 与本地 MCP 使用相同的业务模块。前端构建和启动不需要安装 Python。

```mermaid
flowchart LR
  Browser["浏览器"] -->|"页面 / 静态资源"| Front["Node · Fastify"]
  Browser <-->|"/api · Cookie · SSE"| Front
  Front <-->|"HTTP"| Web["FastAPI"]
  Web --> Features["按业务组织的 Python 模块"]
  Cli["CLI"] --> Features
  Worker["整理进程"] --> Features
  Features <-->|"stdio"| MCP["本地 MCP 工具"]
  Features --> Store["功能内 DAO · ORM Session"]
  MCP --> Store
  Store --> Data[("PostgreSQL 18 + pgvector")]
  Features --> Files["按账号隔离的附件目录"]
```

| 边界 | 负责的内容 |
|---|---|
| `web/<feature>/dto.py` | 传输模型与接口契约。OpenAPI 生成前端类型。SSE 使用独立事件协议。 |
| `assistant/<feature>/dto.py` | 按需定义跨操作的业务输入，如完成对话、提取事实和证据核验。 |
| `dao.py` | 通过 SQLAlchemy 映射类处理查询、批量写入、聚合和加锁。跨功能读写通过明确的业务操作或 DAO 协作。 |
| `do.py` | 定义存储字段、复合键、索引与约束。业务和路由不持有映射对象。 |
| `assistant/database/` | 管理连接与账号事务、计数器、锁和重置。DDL 与旧库适配留在 `migrations/`。 |

`da_app` 是非管理员角色，账号事务通过事务级 `set_config` 和 ORM 条件绑定作用域，PostgreSQL 对 44 张账号表强制行级隔离。另 5 张全局表保存登录身份、会话、验证码和限速记录。主键、向量和词项都按账号隔离。跨服务互斥使用独占连接上的 PostgreSQL 咨询锁，写入冲突由短事务锁和唯一键处理。进程级连接池按数据库地址与事件循环区分，每次操作结束就归还连接。模型等待和内容抓取期间不保留业务事务。

## 后端模块边界

Assistant 与 Web 各自按业务能力组织。目录见 [AGENTS](../AGENTS.md)。Web 组装应用并调用 Assistant，Assistant 不导入 Web。新增能力先确定数据所有者和事务边界，再确定公开操作。入口模块不向其他功能提供业务实现。

| 变化原因 | 所有者与约束 |
|---|---|
| 对话和工具 | agent 组织节点，execution 在调用前校验授权并登记操作。context 负责消息和预算。MCP 通过原有 stdio 命令提供日程、待办与笔记。 |
| 会话和文档 | conversations 管消息、来源、标题、回执和附件授权。checkpoints 管终端检查点和网页消息存储映射。documents 管版本、Office 操作和技能资源。 |
| 记忆和建议 | memory 维护事实、遗忘可见性和跨业务补建。retrieval 提供索引与排序原语。insights 负责归纳、证据、分类和在线复核。 |
| 模型和网络 | models 负责配置、协议、授权签名和错误脱敏。network 负责公网校验与连接固定。inspection 负责检查记录。 |
| Web 请求 | application 统一身份、实例检查和错误响应。accounts 管配置互斥，auth 管会话，chat 管会话锁、活动和 SSE。独立的标题、日报和索引任务由 lifespan 统一取消与回收。 |
| 模型设置 | Web settings 保持保存和测试的不同响应与授权语义。只保存账号原始配置，后台复查使用运行时配置。 |

三个后台入口在原来各自的锁与授权检查下调用 memory.maintenance.advance_account。补建期间按批检查配置，暂停或快照变化时结束本轮。Web 在仅向量验证通过时仍可补建，识图资格限制其遗忘核验。独立 Worker 继续按照原有条件决定是否归纳。

## 统一混合检索与语义遗忘（七条业务线）

![统一两阶段混合检索内核与运行模式](figures/hybrid_core.svg)

- **配置与运行模式**：新版 Web 强制配置自选对话模型与千问 AI 平台北京地域按量 Embedding Key（固定 `https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/embeddings`、`qwen3.7-text-embedding-flash`、1024 维，禁止 Token Plan 密钥和端点），不再有“仅聊天模型”的常规 Web 配置。可选 Cross-Encoder 重排（`assistant/models/rerank.py` 适配百炼 `gte-rerank`、BGE、Cohere、Jina，复用公网校验与连接固定、禁止重定向、超时自动回退标准模式）。CLI 与离线评测继续兼容本机 Ollama 及既有远程嵌入配置。
- **检索与迁移**。中文分词、编号识别和长文本分块由 `assistant/retrieval/lexical.py` 负责。倒排项保留文档长度、字段、词项摘要和位置，`bm25.py` 用同一账号的语料统计计算分数。pgvector 在模型、维度和可见 ID 内执行精确余弦检索。临时候选使用 NumPy。双路候选按 RRF 融合并保留专名命中位。离线迁移用 `projections.py` 重建检索数据，无需请求外部模型。补建由 `memory/backfill.py` 按批校验授权和版本，完整后切换向量空间。
- **七条业务线**：
  1. **长期记忆（`assistant/memory/facts.py`）**：`observe` 双路各 30 → RRF 10 对齐 `key/scope`；`recall` 双路各 50 → 融合 20（含精确专名保留位，解决 61 条样本中向量第 61 名精确课程代号 `CS4417` 跌落问题）→ 可选精排门控 Top-5，移除线上 `/peak` 与模型名特判。
  2. **Web 主动建议（`assistant/insights/selection.py`）**：保留语义意图分类与正常工具边界；结论与关联标题 BM25 + 归纳向量各 20 → RRF 15 → 按对象标题、归纳与逐字引文精排最多 2 条；删除线上 `SequenceMatcher` 与固定 `+0.1` 加分；追问仅用上轮已注入签名与原问题向量复核，失效绝不替换。
  3. **会话历史回查（`assistant/conversations/history.py`、`assistant/conversations/timeline.py`）**：会话索引包含 `done` 消息、工具记录与已发布 `digest:*`；`history_search` 前置会话作用域与 `digests_only`，每个窗口从未处理记录中双路各取 30 条，融合 15 条并独立精排。按窗口顺序拼接，`offset` 每次取 10 条。数据和评分不变时，下一窗口不能改变上一窗口的顺序。空查保持时间倒序。
  4. **MCP 笔记搜索（`assistant/mcp_server/server.py`、`assistant/mcp_server/client.py`）**：同一工具事务维护 `notes`、检索倒排表（`search_documents`/`search_postings`，`notes_fts` 命名空间，BM25F 标题:正文 = 2:1）与 600/80 分块（`note_chunks`/`note_chunk_vectors`）；分块向量按 `note_id` MaxSim 聚合，双路各 30 融合与可选精排，返回最匹配段落摘要；MCP 按账号经 `env` 取配置（密钥绝不进命令行与日志），向量临时故障优雅降级 BM25。
  5. **语义遗忘（`assistant/memory/forgetting.py`）**：先立即撤销事实、重复、遗忘指令、`web_sources` 与 `web_advice` 确定项；再对历史、附件名与派生证据执行 BM25 Top-50 ∪ Vector Top-50 高召回并集（不经 RRF 截断），经可选重排调整核验顺序与聊天模型结构化二分类区分“相关话题”（如“九月算法课表”保留）与“实质复述”（如“上午9:00刷题”拦截）。删除事实的事务内同步撤销原始来源、重述与依赖，清理检查记录并登记 `forget_tasks` 与分任务的 `forget_targets`，只存事实描述、来源 ID 和对象版本，不复制候选正文。向量扫描中断时先隔离扫描范围，完成后收窄到两路并集，核验命中项写入 `redacted_turns`：用户仍可手动翻看可疑记录，助理在上下文、工具回查、页面引用/附件、摘要、重放、建议、后台证据、日报、索引补建九处全拦截，服务恢复后跨重启幂等续跑并恢复无关项；一次性迁移旧 `exclusions` 不复活旧偏好，移除线上 `topic_keys` 碰撞扫描，清空检查器，保留业务原件与后续独立重学。
  6. **后台记忆整理（`assistant/insights/evidence.py`、`assistant/insights/worker.py`）**：归纳模块增量缓存 `source_cache` 来源版本与向量；结构化 `event_id` 强边 + 跨来源向量 kNN + BM25 产边并语义提纯，BFS 最多 10 条，选择与 `validate()` 复用同一提纯图，去除手工 `NOISE` 停用词表。
  7. **每日资讯兴趣（`assistant/subscriptions/delivery.py`）**：以 `background`、`goals`、`focus` 检索活跃 `key + scope + value`，双路各 15 → RRF 4（故障回退 BM25 4，不调重排），参与首次自动选源与日报生成。
- **检查器与离线对照**：检查器展示脱敏双路排名、RRF、重排分与实际降级状态；离线 `uv run --locked python -m evals.hybrid_probe` 输出同义、伪词、专名 61 条、相邻实体、同义遗忘五组合成对照（不含付费调用，真实在线阈值与语义覆盖仍需接通真实模型复验）。

## Web 对话

聊天页按账号订阅 `GET /api/events`，沿用 X-Assistant、X-Account 和 X-Kuakua-Instance。服务端以 text/event-stream 推送单行 JSON。sync 携带对话列表和需要刷新历史的对话 ID，首次连接及重连同步全部状态。phase 只有对话 ID 和阶段，reset 通知旧页面重新加载。空闲连接每 15 秒发送注释保活，不查询聊天状态。

Web 对话决策按所选协议（Anthropic Messages、OpenAI Chat Completions 或 OpenAI Responses）通过 SSE 接收分块。首块前等待，thinking、tool_use 和 text 分别触发思考、准备工具、输出动画。工具执行时按实际业务切换状态。浏览器不接收推理内容和工具参数。完整回复校验后写入时间线，按 Markdown 展示。断流或工具参数不完整时不执行本次调用。

账号内主对话为 main，旁聊使用独立 ID。POST /api/conversations 创建旁聊，GET 获取标题和运行状态，PATCH 或 DELETE /api/conversations/{id} 管理旁聊。聊天请求体与历史查询通过 conversation_id 选择对话，省略时使用 main。

POST /api/assistant/reset 要求 confirm 为 true。客户端加载个人资料获取 instance，后续请求携带 X-Kuakua-Instance，重置后旧页面不能写回数据。重置时排除并发请求、标题任务、后台整理和本机终端。先持久化重置标记，再删除当前账号的业务行、附件和检查记录，最后清除标记。保留账号、模型和服务商配置、模型密钥、有效识图验证与后台整理开关。中途失败后仅允许原账号或原本机资料目录继续完成重置。

每个对话独立持有历史、游标、摘要和工具指代。账号共用个人资料、记忆与业务库。不同对话并行执行，压缩后重新检索记忆。标题任务只读取首条消息，手动改名优先。离线导入时将旧单会话历史归入主对话，保留消息序号。

本文按仓库当前实现说明一次请求如何处理、数据如何存放，以及如何复核模型行为。启动和配置见 [README](../README.md)，目录与模块职责见 [AGENTS.md](../AGENTS.md)，量化结果见[持续对话与后台记忆验收](ALWAYS_ON_EVALUATION.md)，运行状态见[交接说明](HANDOFF.md)。[早期版本的技术设计](https://github.com/aimmetal-tech/personal-assistant/blob/99f03bd/docs/DESIGN.md)保留在 Git 历史中供对照。

## 服务进程与并发

本机 Node 在 3000 端口提供网页，`uv run web` 在 8000 端口提供 API，`uv run memory-worker` 可独立运行。生产由网关将请求送到前端，后端仅在 Compose 内网监听。网页关闭后整理进程仍可运行。停掉整理进程不影响聊天，使用建议时始终复核来源。主聊与旁聊各有独立请求锁，日报发布与主聊共享同一把锁。

## 一次请求如何流转

[网页入口](../web/application/app.py)校验 Host 和请求来源。浏览器通过同源接口发送消息。`POST /api/chat` 使用 text、request_id 和可选的 conversation_id，成功返回 seq 和 reply。`GET /api/history` 每页 50 轮，before、after 和 anchor 游标互斥。历史只给已完成且可见的回复附上检查器引用。`GET /api/settings` 仅返回非密钥字段和配置状态。

[模型设置](../assistant/models/settings.py)按服务读取用户目录配置或环境变量。Web 意图分类直接读取服务进程的 `SITE_DASHSCOPE_*`，跳过个人配置和普通环境变量，模型名默认 `tongyi-intent-detect-v3`。评测命令按三裁判名单请求并记录本次名单。离线复算从原清单读取名单。

[命令行入口](../assistant/__main__.py)按北京时间提供当天日期，默认会话为 `main`。`/new` 切换到新会话，`/resume ID` 切回指定会话。每个助理实例按顺序处理请求。终端用 [LangGraph 执行图](../assistant/agent/graph.py)按 `thread_id` 恢复检查点，网页从自己的时间线重建上下文。两者共享同一用户的偏好和业务数据。

![夸夸的检索、语义遗忘与 PostgreSQL 存储](figures/architecture.svg)

| 节点 | 本轮行为 | 下一步 |
| --- | --- | --- |
| `observe` | 过滤已撤销来源，在记忆模式下处理当前用户消息。根据写入结果再次检查历史有效性。 | 提取器要求澄清时直接返回，否则进入 `recall`。 |
| `recall` | 从当前有效偏好中召回、过滤和排序，记录来源和各项得分。 | 进入 `compose`。 |
| `compose` | 组合规则、工具定义、请求、有效对象、偏好和历史。网页在预算允许时另选至多两条有效归纳。 | 记录实际选入的记忆 ID，进入 `decide`。 |
| `decide` | 按模型决策调用工具或答复。网页直接追问归纳依据时按有效来源回答。常规每轮最多 8 批工具调用（加载 Office 技能时放宽至 18 批）。 | 有工具调用时进入 `tools`，否则结束。 |
| `tools` | 由 ToolNode 按顺序逐个调用 MCP 工具，登记耗时、结果和已确认的写入 ID。 | 回到 `compose`，重新计算预算。 |

工具往返只重建上下文。长期记忆提取每轮只在入口处理用户消息，笔记、工具结果和助理答复都不能作为新增偏好的原文依据。`/trace` 展示最近一轮的实际执行记录，可能包含本地业务参数，请勿公开原文。

## 服务和数据边界

运行环境为 Python 3.12、uv、PostgreSQL 18 和 pgvector。仓库用 `uv.lock` 固定依赖。用 `uv sync --locked` 安装，用 `uv run --locked python -m assistant` 启动。服务自检需单独加 `--check`，只发送固定的合成测试输入。

| 用途 | 接口与配置 | 数据范围 |
| --- | --- | --- |
| [对话、提取、摘要与后台整理](../assistant/models/chat.py) | 支持 Anthropic Messages（默认，经 ChatAnthropic/httpx2）、OpenAI Chat Completions 和 OpenAI Responses 三种协议；Web 按账号或 `SITE_LLM_*` 读取，CLI 默认读取 `LLM_MODEL`、`LLM_BASE_URL`、`LLM_API_KEY`（可选 `LLM_PROTOCOL`），`--deepseek` 单独读取 `DEEPSEEK_API_KEY` 调用官方 `deepseek-flash`。 | 按阶段发送当前消息和相关上下文。输出上限 Web 为 4,096 Token，CLI 与评测为 1,024 Token，记录输入、输出、缓存读取量与耗时。 |
| [向量化](../assistant/models/embeddings.py) | Web 固定使用千问北京按量端点（`qwen3.7-text-embedding-flash`，1,024 维），CLI 默认本机 Ollama `qwen3-embedding:0.6b`。远程模式同时配置 `EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL`，使用兼容 OpenAI 的 HTTPS 接口。 | 远程模式会发送查询、待嵌入的事实、归纳结论或评测文本，每批最多 8 条。向量经校验和归一化后参与本地检索。 |
| [可选重排与意图分类](../assistant/models/rerank.py) | 重排适配百炼 `gte-rerank`、BGE、Cohere、Jina（超时回退标准模式）。Web 意图分类仅读服务进程 `SITE_DASHSCOPE_*`（默认 `tongyi-intent-detect-v3`）。 | 重排仅在增强模式对候选片段打分；意图分类仅发送本轮问句和上轮建议标记。 |
| [业务工具](../assistant/mcp_server/client.py) | 通过 stdio 连接本地 Python MCP 子进程，动态发现 9 个工具。 | 业务记录存入当前账号的 PostgreSQL 作用域。工具结果可以进入后续模型上下文。 |
| [可选语义评审](../evals/judge/) | 独立命令使用 `JUDGE_BASE_URL` 和 `JUDGE_API_KEY` 请求结构化输出。 | 只接收校准样例或已核验的冻结合成记录。日常对话流程不调用裁判。 |

## 网页持续对话的存储

[时间线](../assistant/conversations/timeline.py)使用 web_turns、web_messages、conversations 和 web_sources 保存轮次、消息、工作状态和来源。工具写入前先记录操作 ID，MCP 在同一事务提交业务对象与操作回执。进程中断后，时间线根据回执恢复已确认对象。processed 只证明记忆提取完成，网页只重放完整有效的回复。终端使用独立 LangGraph 检查点。

### 可选的 Redis 短期记忆

PostgreSQL 是会话、回执、摘要游标和可见性的权威来源。Redis 仅为 Web 模型恢复缓存已完成的消息组。默认关闭，配置方式见[部署说明](DEPLOYMENT.md)。CLI 检查点、历史浏览、长期事实、工具业务对象、附件原件和账号配置均沿用原路径。

```mermaid
sequenceDiagram
    participant T as Web 时间线
    participant P as PostgreSQL
    participant R as Redis
    T->>P: 读取摘要之后的已完成轮次清单与版本
    T->>R: MGET 同一账号和会话的加密消息组
    alt 部分缺失或密文无效
        T->>P: 批量读取缺失组并过滤撤销与待核验
        T->>R: 逐组 SET EX，流水线回填
    end
    T->>P: 同一语句复核会话、摘要边界、版本及失效条件
    opt 关联对象、生成文件、撤销或待核验等需要详细处理
        T->>P: 完整复核，必要时更新摘要与失效记录
    end
    alt 版本不符、未覆盖或缓存故障
        T->>P: 读取权威历史
    end
    T->>T: 重建模型输入，按原流程执行
    T->>P: 原子提交回复、工具序列和索引
    opt 版本仍一致且本轮缓存可用
        T->>R: 提交完成后缓存新组
    end
```

- 参考[阿里云短期记忆实践](https://help.aliyun.com/zh/redis/use-cases/tair-ai-agent-short-term-memory)的会话隔离思路。每轮一个 String，标识含格式版本、账号与会话摘要、实例摘要、隐私版本、轮次序号、来源摘要和完成时间。批量读取的键共享哈希槽。固定身份重写同一条记录，单组丢失时只补这一组。
- 独立 Fernet 密钥保护消息及工具调用数据，密文内绑定完整键和有序消息。按写入时间独立过期，TTL 为 1,800 秒，命中不续期。单组明文或密文超过 256 KiB 不写入。未压缩窗口超过 64 组时整窗从 PostgreSQL 读取，模型上下文不截断。
- 每次恢复都按当前账号读取主库并重新判断依赖、附件和可见性。账号检查点版本仅用于检查本次读取期间是否有变化，不用它作为跨轮缓存键。确认撤销、进入核验、收窄或完成核验时，事务内推进隐私版本，旧键立即不可达。正在生成的回答遇到隐私版本变化时跳过主动写入。
- 删除旁聊或重置后，数据库清单与新实例标识阻止旧结果被使用，再尽力删除对应键。Redis 离线或清理超时时，旧密文可能保留至 TTL 到期。任何缓存网络等待都在业务事务外；读取或写入失败时不重放已完成的工具操作。

### 热命中时的主库读取

正常窗口内，引用和当前页面的可见消息共用已验证的轮次与原始消息序列。用户消息和助理消息各取对应角色按 position 排序的最后一条 ID，防止把工具调用前的助理消息当作最终答复。窗口外目标按序号去重，在同一事务中限定当前对话和已完成状态，批量读取。两个来源执行相同的撤销、角色和附件检查。

当消息组齐全、版本及压缩游标相符，且没有失效来源、遗忘记录、待核验目标、关联对象、失效标记或当前会话的输出文件时，基础恢复只需四条 SQL。Redis 读取前后各有一次账号绑定，另外两条分别查询清单和复核状态。两次绑定之间没有持有数据库连接。条件不满足时沿用完整检查。窗口外引用、文件预览和当前操作对象等按需额外读取。四条是基础恢复的口径，不是整轮对话的上限。

### 单轮读取复用

一次 Web 对话从开始处理消息到写完回复和索引，可能在工具执行或摘要生成后再次检索。复用范围由 Timeline.turn_reads 限定。请求重放直接返回已有回执。会话历史、模型输入、CLI 检查点和 SSE 事件均不携带复用状态。

| 可复用内容 | 本轮何时重新计算 |
|---|---|
| 关联对象的版本摘要、列表类型、日程日期 | 每次刷新都读取当前关联键和工具版本。新键按业务类型补读，工具版本变化时重新读取相关对象。重新判断日期、过期与遗忘。 |
| 最近一次回答检索的词法和向量候选分数 | 账号、记忆或工具版本、可见事实 ID、查询、向量、模型空间或召回上限变化时重新检索。每次仍读取当前事实，重做可见性核验、融合和可选重排。 |

版本由同一条 ORM 查询随关联键或事实返回。MCP 修改和向量补建在原事务内推进对应版本。普通单次检索没有可命中的重复结果。此机制不保存 ORM 对象或数据库连接，不跨轮共享。

## 状态与数据归属

一个 PostgreSQL 数据库对应一个站点和一个本机账号。本机 Web、CLI、Worker 使用 local，生产账号使用 user:<uid>，隔离的合成资料按路径摘要分区。移动站点时保留账号 ID、加密主密钥和附件目录。旧库必须在停写后独立导入，步骤见[开发指南](DEVELOPMENT.md)和[部署说明](DEPLOYMENT.md)。

| 位置 | 关键字段 | 实际约束 |
| --- | --- | --- |
| `users`、`sessions`、`codes`、`sends`、`login_attempts` | 身份、加密配置、凭据摘要和时效 | 注册或首次设密时使用验证码。重置助理保留账号与模型配置。 |
| `files`、附件目录 | 文件 ID、会话、版本与内容 | 元数据与内容按账号和会话授权，备份和恢复必须包含两部分。 |
| `feeds`、`articles`、`prefs`、`reports` | 订阅、文章、投递偏好与报告 | 以来源、GUID 和时间复核文章身份，完成自动投递才标已读。 |
| `control`、`traces` | 开关、epoch 和脱敏记录 | 生产加密，清理后拒绝旧 epoch 的迟到写入。 |
| `forget_tasks`、`forget_targets`、`redacted_turns` | 待核验、内容版本和撤销记录 | 待核验内容可以手动翻阅，助理不可引用。 |
| `search_documents`、`search_postings`、`index_meta` 和各向量表（`fact_vectors`、`web_turn_vectors`、`note_chunks`、`note_chunk_vectors`） | 长度、词项位置、空间元数据与模型向量 | 离线重建不调用模型。在线召回先检查版本和可见性。 |
| `web_turns`、`web_messages`、`conversations`、`title_usage`、`web_sources`、`web_objects`、`web_stale`、`web_advice`、`web_advice_query` | 请求、消息序列、序号、状态、回执、摘要进度、有效来源和归纳依赖 | 每个对话保存一份最新工作状态，历史按序号分页。数据变更后旧状态退出推理，撤销另影响展示和重放。 |
| `checkpoints`、`writes` | 图状态中的 `messages`、`request`、`source`、`day`、`active`、`summary`、`through`、`dependencies`、`batches` | 由 CheckpointSaver 使用异步 ORM 保存。`active` 记录各类最近成功写入的对象，`dependencies` 追踪消息依赖的记忆来源。 |
| `facts`、`expiry`、`task_sources`、`source_expiry` | `id`、`key`、`scope`、`value`、`source`、`fingerprint`、`labels`、`embedding`、`model` 及有效期 | 每个属性和范围选取 ID 最大的有效版本。检索文档以事实 ID 关联词项，向量按模型和维度分组。 |
| `processed`、`repetitions` | 来源 ID、消息摘要、撤销标志、重述与事实 ID 的映射 | 校验消息重放，遗忘时找到原始来源和重复来源。 |
| `exclusions` | 属性、范围、主题词项摘要和撤销边界 | 旧主题的匹配片段排除于自动整理，重新学习需新依据。 |
| `source_cache`、`progress`、`insights`、`runs` | 原始来源缓存版本与向量、引文、有效期、嵌入标识、批次和用量 | 由独立后台写入。前台只读，来源不再有效时立即跳过，后台复核后清理。 |
| `events`、`todos`、`notes` | 日程保存 `day`、`start`、`minutes` 和标题。待办保存标题、`event_id` 和 `done`。笔记保存标题和正文。 | 各自有独立 ID。待办可关联已有日程，写操作由本地 MCP 服务执行。 |
| `operations` | `operation_id`、`request`、`result` | 在同一事务中提交业务写入和回执，同一操作 ID 只接受相同的请求。 |

### 记忆写入和遗忘

[记忆模块](../assistant/memory/facts.py)参考 [Mem0 OSS v3](https://docs.mem0.ai/migration/oss-v2-to-v3#how-the-new-algorithm-works) 的提取与追加写入思路。启用记忆后，新用户输入均进入提取器。模型结合最多 10 条候选记忆和最近 6 条用户消息判断时效、语义及引用关系，临时约束不写入长期偏好。

1. **校验原文与结构化有效期。** 模型用 `record_facts` 返回提取结果，逐条标注 `lifetime`（`persistent` 长期、`temporary` 单次/临时约束、`bounded` 限期及北京时间 `valid_until`）以及整条记录的 `task_only`、`source_until`。每条事实必须引用当前用户原文中的非空片段，引文失配时重试一次，仍失配则中止写入。`temporary` 仅在与已有事实完全相同时登记重述来源，不新增为长期偏好。
2. **区分重述和改回旧值。** 同一属性和范围只与当前版本比较。完全相同的重述登记来源，复用向量。先从早上改到晚上再改回早上，会保留三次变更。Web 通过模型标识和维度隔离向量，验证并确认后按批补建。CLI 按 `index_meta` 中已切换的模型和维度校验读写。过期覆盖恢复的旧版本若缺少当前空间向量，在补建完成前仅参与词法召回。
3. **执行显式遗忘。** 按属性和范围删除匹配事实的全部版本、重述映射和检索词项，标记原始来源、重复来源和遗忘指令为已撤销。后续有新来源时仍可重新学习。
4. **重建受影响的对话。** 终端下次构建历史时排除已撤销的用户消息，从首个受影响的轮次起移除已有助手回复及工具结果，保留其他用户消息。发生历史裁剪时清空旧摘要，最近业务对象只保留 ID。

遗忘针对偏好读取和后续上下文。旧会话检查点和已创建的日程、笔记、待办仍然保留。相似活动的另一条有效偏好也可能被召回。系统要求回复只使用本次任务需要的信息，但[隐私复核](JUDGE_EVALUATION.md#6-条隐私分歧)发现两次追问主动提及无关偏好。

### 长期事实的检索与排序

[检索模块](../assistant/retrieval/ranking.py)在有效版本内分别检索词法与向量候选。标准模式按 RRF 排序，长期事实语义下限为 0.45，精确专名命中可放宽至 0.15。增强模式按重排结果取最多五条，重排超时回到标准模式。旧的峰值归一化和模型专用阈值只供冻结审计复算。

离线合成对照中，61 条记录里 CS4417 的词法排名为 1，向量排名为 61。两路各取 50 条时，普通 RRF 将它排在第 50 位，无法进入前 20。保留精确专名后它进入最终前 5，缺失编号对照未触发保留。该样例支持保留专名候选，无法确定真实服务的最佳阈值或保留数量。`evals/hybrid_probe.py` 中的遗忘组直接调用 `scan_candidates` 与 `classify_candidates` 对合成轮次做离线对照（向量与结构化核验由离线模拟提供），真实 `Timeline`、`forget_tasks` 与 `redacted_turns` 墓碑读写由集成测试 `tests/test_hybrid_seven_lines.py` 覆盖。其余检索组主要测共享内核，七条业务入口另由集成测试覆盖。

离线检索消融在同一批原始候选上比较纯向量、叠加 BM25、再加实体三种排序。公开题以不同证据会话计分。[本机嵌入结果](EVALUATION.md)与[远程嵌入结果](QWEN_EVALUATION.md)分别报告。

### 上下文预算与摘要

[上下文模块](../assistant/context/compose.py)按本地估算控制输入预算：CLI 与离线评测默认 8,192 Token，Web 对话为 16,384 Token（每张当轮图片或预览图额外扣减 1,200）。实际计量使用服务返回的 Token 数。

1. 为系统指令、工具定义、本轮请求和本轮工具记录留出预算。最小请求已经超限时停止执行。
2. 按排序选取能放入预算的记忆，再从最近的完整对话轮次向前选取历史。召回条目只向决策模型展示属性、范围和值，追踪记录保留条目 ID 和来源。本轮记忆操作的回执另行进入系统消息，其中新增事实的回执包含内部记忆 ID。
3. 启用摘要时，将窗口外尚未覆盖的旧轮次与已有摘要合并压缩，用 `through` 标记处理进度。摘要不会回写为偏好。完整历史对照组禁用摘要，历史放不下时直接报错。

![修改日程时的上下文与工具回路](figures/context.svg)

明确指定日期的单次改期、改时长和临时追问约束在提取阶段判为 `temporary`，长期规则（如“每年某日”或“从某日起持续”）判为 `persistent`，限期事实判为 `bounded` 并随 `valid_until` 自动失效。Web 遗忘当轮最终回执使用固定确认，避免模型在确认时复述旧值。

### Web 的连续上下文

网页只在每轮第一次构建上下文时做增量摘要，溢出时多腾出约 30% 的历史空间。按序号标记已覆盖轮次，工具循环只临时裁剪。恢复时检查业务记录的版本和日期，普通业务变动保留历史快照并标记，修改日程前按已观察 ID 和当前事务快照复核。模型负责理解指代和追问。

网页按 `web_sources` 传播撤销。遗忘专用扫描读取完整工具结果、工具调用参数、中间回复和展示数据，独立于普通历史索引的长度限制。向量扫描按每段最多 2400 字、重叠 160 字取每轮最高相似度，只有完整内容与已索引版本一致且不超过单段长度时才复用向量。核验分别处理请求、回复与附件名，任意片段确认泄露即拦截对应目标。待核验时用户可手动浏览，核验后隐藏直接复述的请求及受影响附件。仅回复受影响或仅依赖已撤销来源时保留独立请求。终端继续使用保守的历史过滤。两端在遗忘事务内写入 `exclusions`，只保留属性、范围与主题的匹配摘要、来源和版本边界。已更正的事实和原版本重述不再恢复到窗口。

### 后台整理的证据边界

`assistant/insights/evidence.py` 只读网页有效输入、当前事实与业务记录。事实和重述对应的原话不重复计入，工具写入由实际业务记录代表。笔记按 450 字分段，同一笔记只能算一个独立来源。对话资料保留原始日期，归纳截止时间由结构化提取提供。日程到期和待办完成后停止参与当前建议，历史原件仍在业务库。按来源 ID 和业务对象版本在模型调用前过滤已撤销及待核验记录。

[整理进程](../assistant/insights/worker.py)每分钟检查，前台空闲至少 5 分钟、距上次尝试至少 30 分钟后才整理。启动、来源或配置变化、有未处理批次时核对来源。依据内容版本恢复待处理项，按独立来源优先、每批至多 10 段。调用前、生成向量前和发布前都核对来源。只接受同一话题或有业务关联的独立证据及逐字引文。归纳、处理进度和尝试状态分别保存在归纳模块的 `insights`、`progress` 和 `runs`。退出后按版本续跑，网络调用期间不锁住业务库。

### Web 建议检索

[意图分类](../assistant/insights/intent.py)在 Web 的 observe 节点执行，已执行记忆变更或提取器要求澄清时跳过。没有上轮建议时，先检查有无同一嵌入模型的未过期归纳，无候选不调用。意图识别服务收到本轮文本，有上轮建议时另带固定标记。A 咨询使用本轮向量，B 原始查询或任务跳过归纳，仅在上轮注入过建议时提供 C 追问选项。日程对象有歧义时，咨询和追问不会提前中止，若模型尝试修改日程仍先澄清。分类失败不走关键词兜底，trace 记录原因，收到的有效用量按 intent 阶段计入。工具循环复用路由，每次重新核对候选。

[归纳筛选](../assistant/insights/selection.py)对新问题和追问都要求语义分至少 0.45，标题和结论通过独立 BM25 排名参与 RRF。检查嵌入空间、维度、有效期、来源版本和引文。新问题另按同类业务标题的共享前缀、共享后缀与差异词项做实体消歧（`_distinctive_target_filter`），优先锚定目标来源并拒绝混入同类竞争对象。已完成待办仍用于识别对象，旧状态不能作为建议。

偏好、历史和本轮工具记录优先使用预算，剩余空间最多放两条建议。用过归纳的整轮禁用写工具。`web_advice` 保存实际注入的签名和主题摘要，`web_advice_query` 只保留最后完成轮次的建议原问题向量及模型标识。追问只选上轮签名，连续追问沿用原向量。旧库无向量、模型不匹配或证据失效时提示依据不可用，不改选其他建议。旧建议回复不重新进入自动上下文。终端不读取归纳。

## 本地 MCP 工具契约

| 工具组 | [工具名](../assistant/mcp_server/server.py) | 输入和结果 |
| --- | --- | --- |
| 日程 | `calendar_list`、`calendar_create`、`calendar_update` | 按日期查询占用时段，按 ID 改日期、开始时间或时长。按北京时间处理，拒绝跨天和冲突，修改时排除原事件。 |
| 待办 | `todo_list`、`todo_create`、`todo_complete` | 可关联已有日程，按待办 ID 标记完成。 |
| 笔记 | `note_save`、`note_search`、`note_get` | 空查浏览最近 20 条，非空查询按标题与正文 2:1 的 BM25 和分块向量 MaxSim 融合，返回匹配段落节选。按 ID 读正文，执行图把超过 3,000 字的正文截为节选。 |

**重放分两层处理。** 工具执行器根据消息来源、工具名和参数生成 `operation_id`。同一操作重放时服务返回已保存的结果。调用 `Assistant.turn` 时还可指定稳定的 `source`，记忆组仅在同一会话、同一输入、回执完整且未受遗忘影响时复用最终回复。终端每次输入都会产生新来源。

各次工具写入独立提交。日程已建而待办失败时，终端可显示已确认的写入 ID。核对 `/trace` 和已有业务记录后，只补缺失的待办。

## 评测与复核

- [Always-on 量化](../evals/always_on_bench.py)将同一业务快照、同一提问分别送入无归纳和有归纳的网页执行路径。`--scale` 另以固定回复在 PostgreSQL 上对比检查点与时间线两类持久化方式（历史发布的 SQLite 同盘结果保留在 `docs/results/always-on/`）。[11 轮演练](../evals/always_on.py)独立核对跨天修改和遗忘。
- [任务回放](../evals/run.py)为每次运行创建新目录。每个 worker 使用独立的 PostgreSQL 隔离账号作用域，每条任务开始时重置业务快照，使用临时作用域记忆库和会话检查点。A 组只看当前会话，B 组提供完整历史，C 组使用长期记忆。严格评分检查各步实际状态、工具及必要追问。
- [长对话实验](../evals/context_probe.py)固定为空召回。完整历史的估算预算为 65,536，裁剪与摘要组为 8,192。
- [LongMemEval 检索脚本](../evals/longmemeval.py)排除 ID 以 `_abs` 结尾和证据标注为空的题目，按题型分层抽样。向量化与排序只使用问题和历史文本，答案与标准证据 ID 均不参与。评分时比对检索出的会话和标准证据会话。
- [三模型盲评](JUDGE_EVALUATION.md)复用已核验的合成记录。裁判无法改写硬性业务失败。每张票跨进程最多请求三次，复用回执并遵守同一裁判的限流期限。逐题表与逐票表保留自动判定，分歧复核另列。
- 原始日志、裁判证据和运行数据库只在本机保存。可用 [离线复核命令](DEVELOPMENT.md#汇总与复验)从脱敏表核算发布指标。


## 外部工具、日报与文档

Web 工具按账号动态合并到 LangGraph ToolNode。订阅操作通过当前账号 DAO 执行。调用新工具不复用 MCP 本地业务对象格式，后台归纳建议的只读限制继续生效。Tavily 对固定 API 域名使用账号密钥，任意订阅 URL 需经过公网校验和地址固定。RSSHub 路由仅从内置目录选择。

订阅与日报由 assistant/subscriptions 负责。catalog 管理目录、抓取和偏好，delivery 选择文章并组织投递，dao.py 负责 feeds、articles、prefs、reports 四表访问。网页、引导及工具只传当前资料目录或时间线。Timeline 提供发送时间和主聊阻塞判断。Web 调度归 web/subscriptions/scheduler.py，主聊锁与事件归 web/chat。

订阅持久化采用 SQLAlchemy ORM。每次操作使用独立会话，原 SQLite 的 rowid 排序由显式 row_id 延续。选材、身份复核与标记已读共用相同键定义。

选材与发布复核共用 _VISIBLE，文章身份 (feed, guid, seen) 由 _IDENTITY 定义。选材时同一次查询返回展示字段和身份，后者只在模块内使用。模型输入保持 n、source、title、link、summary 五个字段。发布前新会话复读偏好并批量复核选中文章，自动投递成功后按同一身份批量标记已读。停用与取消、同一来源复订、选源和报告占位保留原条件写入语义。

投递先提交占位，再调用模型。主聊锁内重读偏好，按 feed、guid、seen 和来源启用状态复核选中文章，随后发布。锁外尝试向量化，再结算报告和自动投递的已读状态。抓取、调用模型和嵌入期间不持有订阅连接。发布和结算各自使用独立事务。

Web 生命周期内调度订阅，不依赖 memory-worker。主对话的 greeting、chat、digest 使用独立消息类型。日报按账号和北京时间日期占位，自动选源单独计量，失败不标已读。主对话与旁聊的用户发送时间计入统计，空消息和无法恢复原始发送时间的旧记录不计。GET/POST/PATCH/PUT /api/subscriptions 用于列表、新增、启停或取消及设置；POST /api/subscriptions/digest 请求手动摘要。

POST /api/files 以请求体上传单个文件，查询参数为 conversation_id 和 name。GET /api/files/{id} 及其 download、versions、preview 路径要求同一账号和对话。消息 attachments 携带文件 ID，历史返回附件及生成文件卡片。Office 工具按需加载技能，输出不可变版本。图片在组装实际模型请求时注入，不作为 Base64 持久化到摘要。预览由隔离的 LibreOffice 转换，PDFium 按页渲染，Excel 数据区域单独读取。

## 完整消息序列和请求检查

web_messages 按 web_turns.seq 和组内 position 恢复。旧库只回填已有用户输入及助理回复，保留原始回执和摘要游标；工具记录从升级后开始保存。独立问候、日报以助理消息延续，压缩后通过 history_search、history_read、history_tools 回查。图片历史只提供引用，attachment_view 经当前对话校验后才注入下一次决策请求。日程版本在实际写入事务内核对。

检查器按账号隔离。设置与详情分别为 /api/settings/inspector 和 /api/context/traces。默认关闭，记录逻辑输入与 HTTP 发送时的脱敏正文，不含认证头、图片数据和隐藏推理。生产加密，读取和写入时清除过期数据。显式遗忘清理该账号的检查记录，删除旁聊仅清理该会话。终端保留原检查点。


### 当前页面与按需读取

`POST /api/chat` 接受可选的 `page_context`。浏览器在提交前记录当前虚拟列表实际可见的 `visible_messages`，每项有 `seq` 和 `role`（user 或 assistant）。`quoted_message` 使用相同定位。前端仅报告控件状态和位置，后端按账号、当前对话、已完成状态和遗忘规则还原内容。发送时快照参与各次决策预算，和消息正文分开，不作为长期记忆提取输入。位置过多时先精简可见范围，优先保留手动引用和最后预览。

`last_preview` 包含 file_id、version 和从 1 开始的 page，或 sheet、start、col。历史图片只需文件 ID 和版本。位置保存在当前标签页的会话状态中，成功发送后消费，重试沿用原快照。文件插图与读取都校验来源。引用关系仅持久化序号与角色，读取历史时还原节选，跨会话、无效或已撤销的来源不能重新引用。明确引用其他消息时，不走上轮建议解释的快捷路径。

`web_turns.presentation` 保存新日报条目、问候的取名选项和引用位置。旧记录默认空对象。日报在 `web_messages` 和页面中保存正文，进入决策时序列化为一条 `role=assistant` 的 daily_digest 占位消息。需要详情时，`digest_read` 按 message_id 和从 1 开始的 item 读取，旧日报支持分页全文。压缩后可用 `history_search(digests_only=true)` 定位。占位不创建工具记录，调用时才生成真实工具消息。Office 预览通过 `preview_read` 读取渲染图片或表格区域。检查器展示本轮实际采用的页面快照、自动卡片、工具及真实请求，图片本体不入库。

### 消息重构离线对照（2026-12-24）

运行 `uv run --locked python -m evals.sequence_probe`。同机依次使用 v0.0.5、新版关闭检查器、新版开启检查器。每轮固定待办查询、一次空列表工具结果与同一脚本回复。每个检查点的时间为累计中位数，此处为历史 SQLite 结果。当前回放对旧标签计逻辑页，对 PostgreSQL 计账号行字节，不直接比较二者的磁盘占用。测量期间另有本地回归任务，数据用于观察量级。

| 模式 | 轮次 | 时间线 KiB | 检查库 KiB | 恢复 ms | 整轮 ms | 累计摘要调用 | 末次输入估算 |
|---|---:|---:|---:|---:|---:|---:|---:|
| v0.0.5 | 100 | 132 | 0 | 15.62 | 45.52 | 2 | 7411 |
| v0.0.5 | 500 | 348 | 0 | 22.30 | 54.87 | 22 | 7411 |
| v0.0.5 | 1000 | 608 | 0 | 21.39 | 52.87 | 47 | 7411 |
| 新版关闭 | 100 | 212 | 0 | 18.67 | 54.83 | 4 | 6028 |
| 新版关闭 | 500 | 676 | 0 | 21.42 | 56.50 | 29 | 6062 |
| 新版关闭 | 1000 | 1248 | 0 | 23.29 | 60.05 | 60 | 6695 |
| 新版开启 | 100 | 212 | 5128 | 22.28 | 179.45 | 4 | 6028 |
| 新版开启 | 500 | 676 | 6168 | 24.79 | 219.94 | 29 | 6062 |
| 新版开启 | 1000 | 1248 | 6168 | 22.55 | 201.78 | 60 | 6695 |

该合成查询在旧版每轮跳过提取，新版每轮执行一次结构化提取。检查器测量仅覆盖本机逻辑消息与工具记录，不含生产加密、真实 HTTP 请求、Web 全部工具定义。建模预算为 8192，非生产 Web 的 16384。实际首字延迟、输入输出计费、真实模型语义判定和摘要质量仍需授权后单独测量。

### 页面感知千轮对照（2026-12-24）

执行 `uv run --locked python -m evals.page_probe`。脚本从本机 v0.0.6 标签导出基线，两个版本各在独立临时库运行两组 1,000 轮输入，每十轮调用一次相同的合成待办工具，每组共 1,100 次决策。混合场景每 20 轮插入一份八条资讯的合成日报，普通场景无日报。当前版每轮传入最近最多四条消息的位置。固定脚本模型、16,384 输入预算、相同正文和工具返回，开启各自的 Web 工具定义，关闭长期记忆、检查器及真实服务。

| 场景 | 版本 | 决策输入估算 Token | 摘要输入估算 Token | 摘要调用次数 | 构建中位数 | 构建 P95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 50 份日报 | v0.0.6 | 15,168,677 | 156,745 | 31 | 15.20 ms | 21.18 ms |
| 50 份日报 | 页面感知 | 14,994,260 | 93,603 | 22 | 7.24 ms | 10.39 ms |
| 普通聊天 | v0.0.6 | 14,800,839 | 83,779 | 19 | 16.01 ms | 21.29 ms |
| 普通聊天 | 页面感知 | 15,013,566 | 87,320 | 21 | 6.65 ms | 9.36 ms |

按项目内 UTF-8 长度估算，累计决策与摘要输入在混合场景减少 1.55%，普通聊天增加 1.45%。页面和工具说明有固定开销，窗口节约的空间也会容纳更多近期消息。此处统计仅含前台上下文，不计后台生成日报的费用。

耗时按轮合计历史恢复与各次构建，包括离线摘要，不含网络、真实推理及界面渲染。首轮混合场景基线与新版本中位数分别为 25.68 ms 和 34.73 ms。发现空遗忘集合仍会处理每条正文后，在集合为空时跳过无效匹配，表中使用同机重跑结果。基线也有波动，不能据此推断线上首字延迟。已有遗忘记录时仍完整执行过滤。
