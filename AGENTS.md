# 私人助理

## 接手与交付

先读 [交接](docs/HANDOFF.md) 和 [清单](docs/CHECKLIST.md)，交付时同步实际完成和待验证内容。架构见 [设计](docs/DESIGN.md)，网页使用见 [README](README.md)，命令行与评测见 [开发指南](docs/DEVELOPMENT.md)，部署、备份、Office 渲染和 RSSHub 见 [部署说明](docs/DEPLOYMENT.md)。

新增、删除、移动、重命名文件或目录，或职责、边界、入口、数据流、验证命令、交付路径变化时，在同一修改中同步本文件，结构用 ASCII Tree。

```text
digital-assistant/
├── frontend/
│   ├── src/                 React 入口、路由、主题、API 与 SSE
│   │   ├── api/             client.ts、generated.ts 与接口测试
│   │   └── components/      登录、引导、聊天、文件预览与设置
│   ├── scripts/api.mjs      OpenAPI 离线类型生成与比对
│   ├── server/              Fastify 静态服务与同源 API 代理
│   ├── Dockerfile           独立 Node 运行镜像
│   ├── dist/                构建产物
│   └── e2e/                 Playwright 浏览器回归
├── web/
│   ├── __init__.py
│   ├── accounts/  __main__.py, account.py, dao.py, worker.py
│   ├── application/  app.py, dependencies.py, exceptions.py, lifespan.py, openapi.py, startup.py
│   ├── auth/  do.py, dto.py, dao.py, portal.py
│   ├── chat/  dto.py, events.py, routes.py, runtime.py
│   ├── conversations/  dto.py, routes.py, titles.py
│   ├── documents/  dto.py, routes.py
│   ├── inspection/  dto.py, routes.py
│   ├── memory/  dto.py, routes.py, scheduler.py
│   ├── onboarding/  dto.py, profile.py, routes.py
│   ├── reset/  dto.py, reset.py
│   ├── settings/  dto.py, embedding.py, models.py, providers.py, routes.py
│   └── subscriptions/  dto.py, routes.py, scheduler.py
├── assistant/
│   ├── __init__.py, __main__.py
│   ├── agent/  execution.py, graph.py, webtools.py
│   ├── checkpoints/  do.py, dao.py, saver.py
│   ├── cli/  check.py, main.py
│   ├── context/  compose.py, messages.py
│   ├── database/  base.py, engine.py, session.py, do.py, dao.py, redis.py
│   ├── conversations/  dao.py, dto.py, history.py, page.py, presentation.py, short_term.py, timeline.py
│   ├── documents/  do.py, dao.py, files.py, office/, skills/
│   ├── insights/  do.py, dao.py, dto.py, evidence.py, intent.py, selection.py, worker.py
│   ├── inspection/  do.py, dao.py, traces.py
│   ├── mcp_server/  do.py, dao.py, __main__.py, client.py, server.py
│   ├── memory/  do.py, dao.py, dto.py, backfill.py, facts.py, forgetting.py, maintenance.py, visibility.py
│   ├── models/  chat.py, embeddings.py, endpoints.py, errors.py, media.py, rerank.py, settings.py, verification.py
│   ├── network/  outbound.py
│   ├── retrieval/  do.py, dao.py, bm25.py, lexical.py, projections.py, ranking.py
│   ├── search/  tavily.py
│   └── subscriptions/  do.py, dao.py, catalog.py, delivery.py
├── compose.yaml, alembic.ini  本机 PostgreSQL 和架构迁移
├── migrations/               Alembic 环境、模板和离线导入
│   ├── import_sqlite.py, legacy.py, snapshot.py, embedding_cache.py
│   └── versions/             初始表结构与租户隔离策略
├── tests/                   架构、离线回归与隔离预览
│   ├── accounts.py           清理独立测试库的合成账号
│   ├── test_checkpoints.py   CLI 检查点与待执行写入
│   ├── test_import.py        旧库只读导入、附件与重试
│   ├── test_short_term.py, test_redis_web.py   加密消息、故障和 Web 生命周期
│   ├── test_redis_client.py  可选缓存连接与配置隔离
│   ├── test_database.py      账号隔离与事务
│   └── http_contract.json    拆分前的业务 API 路径与方法
├── evals/                   合成用例、对照实验、独立裁判与报告
│   ├── dao.py                合成数据准备与存储测量
│   └── short_term_probe.py   Redis 冷热恢复与整轮对照
├── docs/                    设计、交接、验收、部署与脱敏结果
│   └── DEVELOPMENT.md       命令行、开发验收与评测复现
├── Dockerfile              独立后端与迁移镜像
├── deploy/                 网关、订阅服务和 Office 渲染
│   ├── compose.yaml         前端、API、Worker、迁移任务及 PostgreSQL
│   ├── scripts/             安装、发布、备份与独立演练
│   └── postgres/init.sh      创建 da_app 非管理角色与向量扩展
├── .github/workflows/       CI、隔离的 Playwright 分片、发布与回滚
├── pyproject.toml, uv.lock  Python 3.12 与依赖锁
├── .env.example             站点模型、意图分类与评测配置模板
└── .local/                  本机资料和评测运行数据，禁止提交
```

## 生产部署

- 可选 cache 配置使用独立的 assistant-redis，默认关闭，不与 RSSHub 共享。仅后端使用 REDIS_URL 和独立 REDIS_CACHE_ENCRYPTION_KEY，不放入 ENV_FILE。详见部署说明。

- `deploy/scripts/remote.sh` 仅从 production 部署步骤读取仓库 Secret `ENV_FILE`，经 SSH 标准输入交给受限 `deploy.sh`。非空时整组覆盖 12 个站点变量，服务器 `.env` 保持原样，`active.site` 仅供失败恢复。首次安装与手动回滚见部署说明。
- 发布以同一版本的前端和后端摘要成对切换。旧站首次切换需先停写、校验 SQLite 离线导入，再按部署说明批准该镜像对。开写后只允许回退到相同 Alembic revision 的 PostgreSQL 版本，或向前修复。
- 在隔离 Linux 环境执行 `bash deploy/scripts/rehearse.sh` 验证停写、配置传输、回退及版本保留。用 `bash deploy/scripts/smoke.sh backend:check frontend:check` 验证临时 Compose、备份和冷恢复。定时备份与部署共用锁，写入进程停止后成对归档数据库和附件。

## 安装、验证与启动

从根目录执行。前端独立生成 `frontend/dist/`，运行 `pnpm -C frontend run start` 启动 Node，默认 3000 端口，转发到 127.0.0.1:8000。浏览器测试前先构建前端。按开发指南单独初始化测试库并设置 TEST_DATABASE_URL、PREVIEW_DATABASE_URL、PREVIEW_SITE_DATABASE_URL，三个地址使用不同的数据库。

```sh
uv sync --locked
docker compose up -d --wait postgres
uv run alembic upgrade head
pnpm -C frontend install --frozen-lockfile
pnpm -C frontend build
pnpm -C frontend api:check
pnpm -C frontend lint
pnpm -C frontend run format:check
pnpm -C frontend test
pnpm -C frontend e2e
uv run --locked python -m pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
```

- 旧库按开发指南停写并完整备份，使用 uv run --locked python -m migrations.import_sqlite SOURCE TARGET --check-only 预检，全站追加 --site。去掉 --check-only 执行迁移。核对前禁止开放新写入。
- 完整 Office 验收先将 `OFFICE_RENDER_URL` 指向独立 Gotenberg，再跑后端和浏览器测试。未配置时实际转换场景跳过。
- `uv run --locked python -m tests.preview` 启动隔离 API 预览，模拟连接、问候和命名回复。设置 `PREVIEW_FIXTURES=1` 注入合成历史。浏览器测试使用 18766/19766 无默认和 18767/19767 统一模型两套前后端预览。CI 在独立运行器按用例分片，每片单进程执行。复现时在 pnpm -C frontend e2e 后追加 --fully-parallel --workers=1 --reporter=list --shard=1/2 或 --shard=2/2。
- `uv run web` 只启动本机 FastAPI（8000），`uv run --locked python -m assistant` 启动终端，两者共用 `.local/profile/`。另开终端运行 `uv run memory-worker` 启动后台整理。
- 本地工具服务用 `uv run --locked python -m assistant.mcp_server .local/profile`，stdout 仅用于 MCP 协议。
- 每轮功能闭环执行相关测试、Lint、格式检查和 Codex 子智能体代码审核，修复后复验。提交前检查 `git status --short`、`git diff`、`git diff --cached`，只提交本轮文件，采用 Conventional Commits。必要检查受阻时记录阻碍和未验证项。

## 账号与模型

- 每个账号独立保存资料和业务数据。首次进入完成引导，每轮 Web 对话携带当前资料。聊天与 `/settings` 切换时保留会话、历史和 SSE。草稿只存于 React 内存，按用途和服务商隔离，切页和前后退保留。取消或保存只清对应草稿，刷新、退出、换账号或重置后清空。
- 编辑地址或协议时保留本次手填密钥，已存密钥仅限同址复用。连接信息保存成功后清除该服务商各用途草稿的旧检测列表，保留手填模型和协议。密钥不进 URL、浏览器持久存储、公开响应或日志。
- Web 仅配置必需的对话、向量和可选重排。前后台按组优先使用账号自定义，否则使用对应 `SITE_*` 站点配置，可逐组恢复。禁止跨组拼接地址、密钥、协议和模型，失败不自动换源。站点密钥只在运行时使用，不写入账号或服务商库，不发给个人地址。
- 本机网页保存到 `~/.personal_assistant/config.json`，无站点配置时沿用本机行为。生产账号不继承 CLI 或评测配置。终端按服务优先读环境变量，CLI 与离线评测兼容 Ollama。使用 `--deepseek` 时专用密钥仅用于官方 `deepseek-flash`。
- 本机及生产 Web 建议分类仅用站长提供的 `SITE_DASHSCOPE_BASE_URL`、`SITE_DASHSCOPE_API_KEY` 和可选 `SITE_DASHSCOPE_INTENT_MODEL`。不回退到旧账号、普通变量或项目 `.env`。只发送本轮问句和上轮建议标记，追问复核原建议。未配置或分类失败跳过归纳，聊天与工具照常。
- 对话模型用两张合成图片验证。Web 向量固定为千问北京按量 `qwen3.7-text-embedding-flash`，1024 维，禁用 Token Plan。旧账号补测，签名失效后重新验证。向量验证通过并获用户确认后才可补建旧资料。补建暂停或配置变化时结束本轮，不沿用旧配置续跑遗忘。后台整理前复核实际配置、验证和授权，只读原始资料，独立写入归纳表。每批补建在读完记录和发送前复查授权。
- 「设置 → 个人资料 → 重置夸夸」须二次确认，仅在隔离资料上测试。清除当前用户的助理资料、订阅、文件与业务数据（含记忆和归纳），保留登录账号、模型和服务商配置、模型密钥、有效验证与后台整理开关，随后重新引导。重置成功、SSE 的 reset 事件或旧实例冲突都返回首页，避免并发响应让页面停留在设置。

## 后端模块边界

- PostgreSQL 使用 DTO、DAO 和 DO，只有 DAO 执行业务 ORM 操作，跨功能访问映射类限于 DAO。命令行检查点共用账号事务和 ORM，SQLite 仅由 migrations 离线读取或在临时目录规范化。测试设置 TEST_DATABASE_URL 到独立已迁移的 *_test 库，不能使用生产资料。未指定时只运行无需数据库的单元用例。

- 长驻入口用 pooled_connections 管理当前事件循环的异步连接池。每次 ORM 事务独立设置账号，提交或回滚后释放，MCP 和独立调用未进入池作用域时使用 NullPool。
- 请求和响应模型放在对应 Web 模块的 dto.py。契约更改后运行 `pnpm -C frontend api:generate`，提交生成类型，并用 `pnpm -C frontend api:check` 核对。

- 新功能放在 assistant 或 web 对应业务目录。Assistant 不导入 Web，业务不依赖启动入口，跨功能依赖不得成环。迁移时同步更新 tests/test_architecture.py 和实际调用点。
- 会话标题、列表及消息定位归 assistant/conversations，Web 通过会话操作获取。遗忘时事实、来源撤销、检查器清理和待核验任务在同一事务提交，外部核验在事务外执行。
- models 选择模型协议与 HTTP 客户端，network 只提供出站连接。
- 账号列表、配置与后台开关归 web/accounts，登录、验证码、限速和 SSE 会话有效性查询归 web/auth。账号命名空间为 user:<uid>，与本机 local 和离线资料隔离。
- Docker 后端源码白名单包含 assistant、web、migrations、alembic.ini 和 documents/skills 中的 SKILL.md。打包后检查安装环境中的入口及资源。

- 网页回复通过 Timeline.reply_status 一次读取消息序号、该来源的撤销标志和账号待核验状态。建议路由同时查询前一轮签名和有效候选，追问仍按原签名复核。
- 时间线每次刷新独立读取撤销、过期与被覆盖来源。生成向量前后分别读取消息和有序工具摘录，写入时保留锁和可见性复核。
- 跨轮短期记忆归 conversations/short_term.py。仅缓存已完成的加密消息组，保留 30 分钟。版本、遗忘和授权由 PostgreSQL 复核，故障时走原路径。测试使用独立 TEST_REDIS_URL，禁止共用真实实例。
- 历史刷新按业务类型批量读取关联对象，保留列表顺序、日期过滤、账号隔离与逐版本遗忘判定。
- Web 对话的 turn_reads 仅在单轮内复用关联对象摘要和长期记忆的词法、向量候选分数。工具保存由 MCP DAO 在写入事务内更新 tools 版本。复用前核对版本和当前可见事实，过期、遗忘、权限和重排结果不缓存。结束、异常或取消时清空。
- Redis 热恢复先在一个 PostgreSQL 语句快照中复核当前会话、版本、压缩边界、记忆失效来源和待处理状态。只有确认无遗漏、无须进一步检查的对象、遮蔽或生成文件时才能直接复用，其他情况走完整复核。
- 恢复历史引用和页面位置时优先使用本次校验过的消息组。窗口外目标按会话批量补读，按 position 选取对应角色最后一条消息，统一执行可见性检查。
- 时间线组装同阶段的短事务，文档与会话 DAO 使用调用方的 Session。历史分页取数后再处理引用，禁止在模型或工具等待期间持有事务。

## 订阅与日报

- Web、引导和工具通过 subscriptions 调用业务操作。订阅数据映射归 do.py，ORM 语句归 dao.py。每个操作使用独立会话。抓取、模型和向量等待期间释放订阅连接。用户消息发送时间与主聊状态通过 Timeline 查询。
- web/subscriptions/scheduler.py 按账号调度，web/chat/runtime.py 管理主聊锁，web/chat/events.py 负责 SSE。发布前在主聊锁内复核偏好及文章身份，自动投递成功才标已读。

## 数据与评测

- 禁止提交密钥、对话、原始数据、模型文件、依赖目录和构建或运行产物。真实对话、模型验证、开场与命名、后台整理、`uv run --locked python -m assistant --check` 和在线评测会调用服务，可能产生费用。测试使用隔离资料和模拟服务。
- 跨轮缓存验收用独立 TEST_DATABASE_URL 和 TEST_REDIS_URL，执行 uv run --locked python -m evals.short_term_probe --samples 30。只统计合成账号，检查 performance_checks，未达标不默认启用。
- LongMemEval 新向量缓存为 .local/data/embeddings-v1/，迁移工具按需只读旧 embeddings.sqlite，复核不补齐缺失向量。
- 每次独立评测在 `.local/runs/` 使用单独目录。持续对话将每批次或每个用例的复核依据写入 assessment.json，旧批次只读原数据库。正式题和独立题不用于调参，公开题答案仅用于评分。复验和独立题合报须同版本，报告导出至新目录。Judge 仅用于评测，三裁判共用独立端点，只发送必要合成证据，同批复用回执，保留原判和分歧，旧批按原清单复算。
- 详见 [基础评测](docs/EVALUATION.md)、[持续对话](docs/ALWAYS_ON_EVALUATION.md)、[意图对比](docs/INTENT_EVALUATION.md) 和 [裁判复核](docs/JUDGE_EVALUATION.md)。离线复核用对应的 `--recheck`，历史回放和页面对照所需标签见开发指南。
