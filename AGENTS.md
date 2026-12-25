# 私人助理

```text
digital-assistant/
|-- frontend/
|   |-- package.json, pnpm-lock.yaml, components.json  React 19 与 shadcn/ui
|   |-- index.html, vite.config.ts, tsconfig.json, eslint.config.js
|   |-- e2e/, playwright.config.ts  Chromium 登录、首次引导、千轮分页、重置与移动端检查
|   `-- src/
|       |-- main.tsx, App.tsx, index.css   页面入口和主题
|       |-- kuakua.webp, kuakua-idle.webp   夸夸静态和动态头像
|       |-- lib/                           API、SSE 订阅与重连、主题与合并样式
|       `-- components/
|           |-- Avatar.tsx                 头像与减少动态效果偏好
|           |-- Guide.tsx, ProfileFields.tsx  八步引导与可编辑个人资料
|           |-- Plane.tsx, ui/             纸飞机和 shadcn/ui
|           |-- auth/                      密码登录、邮箱验证和新密码二次确认
|           |-- chat/                      主对话与旁聊导航、左栏联动过渡、64px 顶部操作区、消息与输入框共用内容列、上下渐变模糊和浮动输入框、历史分页、虚拟滚动、开场问候、三点等待气泡和待处理消息
|           |   |-- AgentBadge.tsx         头像、助理简介、模型流式阶段动画和空闲轮换
|           |   |-- Reply.tsx              Agent Markdown 气泡、短回复自适应与新回复渐入
|           |   |-- Quote.tsx              按角色引用消息、移动操作菜单和引用预览
|           |   `-- NameChoices.tsx        对话内点选名字与自定义命名
|           `-- settings/                  个人资料、重置夸夸、模型选择、服务商与独立草稿
|-- tests/preview.py              独立回环登录预览与模拟对话、标题与连接测试（跳过公网 IP 判定）与千轮合成资料
|-- assistant/outbound.py         公网地址校验及连接固定，Anthropic Messages 使用 httpx2，OpenAI 及其他服务使用 httpx
|-- assistant/endpoints.py        统一 Base URL 校验、智能 /v1 规范化、DeepSeek 适配与多协议 Endpoint 派生
|-- web/profile.py                个人资料、引导进度、双图识别验证、旁聊自动标题、开场与命名回复生成、命名识别
|-- web/providers.py              服务商库（Base URL + 协议）、模型列表检测与旧四路径配置迁移
|-- tests/test_providers.py       密钥、绑定、Endpoint 规范化、多协议流式与双客户端出站回归
|-- deploy/rsshub/                独立 RSSHub、Redis、Browserless 部署及受限桥接代理
|-- deploy/backup/                华为云每日 SQLite 备份服务和定时器
|-- deploy/scripts/rehearse.sh    断网容器内模拟切换、恢复并检查真实 SQLite 副本
|-- .github/workflows/release.yml, rollback.yml  标签发布与手动重发或回滚
|-- deploy/scripts/backup.sh, deploy.sh, remote.sh  备份、版本切换与受限 SSH 调度
|-- docs/DEPLOYMENT.md            双云配置、凭据和发布流程
|-- deploy/gateway/               宝塔 Nginx 站点、认证入口限流及 SSH 转发单元
|-- deploy/scripts/bootstrap.sh   华为云目录、Compose 和应用主密钥
|-- Dockerfile, .dockerignore, .gitattributes  非 root 生产镜像和 Linux 换行
|-- deploy/compose.yaml, scripts/smoke.sh  双容器与隔离检查
|-- web/accounts.py               生产账号配置加密、独立资料目录、单进程轮询整理
|-- web/auth.py                   邮箱验证、首次设密、密码登录限流和会话
|-- tests/test_auth.py            离线注册、旧库迁移、密码登录和会话验证
|-- .github/workflows/ci.yml      PR、main 和发布复用的离线检查
|-- assistant/feeds.py, webtools.py       RSS/Atom、自动选源、账号订阅、时间统计及 Web 工具
|-- tests/test_feeds.py                   订阅去重、时间与地址边界
|-- web/digests.py                 每日资讯选时、生成、去重与推送调度
|-- frontend/src/components/settings/Subscriptions.tsx  订阅与推送时间
|-- assistant/search.py            Tavily 密钥、查询与正文提取
|-- assistant/files.py             图片与 Office 校验、版本索引和文件存储
|-- frontend/src/components/chat/FileCard.tsx  版本下载、分页预览、幻灯片和工作表切换
|-- assistant/office/              受限 Office 工具、版本写入与结构检查
|-- assistant/skills/word/SKILL.md  Word 内容与格式操作规范
|-- tests/test_office.py           Office 技能调用与文档往返验证
|-- assistant/skills/powerpoint/SKILL.md  幻灯片内容、母版与布局规范
|-- assistant/skills/excel/SKILL.md  工作簿、公式、分析与图表规范
|-- assistant/office/preview.py    LibreOffice 转换、PDF 分页、只读表格与版面检查
|-- tests/test_sequence.py         消息迁移、工具配对、主动消息回放
|-- assistant/presentation.py       已发布日报、取名选项和用户/助理文件的上下文占位符
|-- assistant/page.py               发送时页面位置校验、当前对话可见消息与预览快照
|-- tests/test_page_context.py      页面占位、压缩后回查、真实工具轨迹与自动注入区分
|-- frontend/src/components/chat/pageContext.ts  可见区域、预览位置和发送快照
|-- assistant/history.py            当前会话固定窗口检索分页、工具记录、已发布日报、图片与 Office 预览回查和文件来源校验
|-- assistant/inspector.py           请求与工具脱敏、生产加密、清理与保留限制
|-- frontend/src/components/chat/Inspector.tsx  开发者设置与上下文详情
|-- tests/test_inspector.py           捕获、加密、清理测试
|-- AGENTS.md
|-- README.md
|-- .gitignore                    排除本地配置、环境、运行数据和缓存
|-- .env.example                  百炼 Web 意图识别与对比评测配置，密钥仅填入本地 .env
|-- docs/
|   |-- PLAN.md, DESIGN.md        原定计划与当前实现的技术设计
|   |-- ALWAYS_ON_PLAN.md         单一对话与后台记忆整理的两阶段开发计划
|   |-- CHECKLIST.md, HANDOFF.md  开发清单与接手状态
|   |-- ALWAYS_ON_EVALUATION.md   归纳配对量化、同盘长对话与阶段验收
|   |-- INTENT_EVALUATION.md      百炼意图分类的准确率、延迟、费用与误判分析
|   |-- EVALUATION.md, RESUME.md  首轮实测报告与可追溯的简历材料
|   |-- QWEN_EVALUATION.md        Qwen 验收、排名归因与两轮模型比较
|   |-- DEEPSEEK_EVALUATION.md    DeepSeek 1214 验收、费用和同版双模型复验
|   |-- JUDGE_EVALUATION.md       盲评、独立校准、隐私分歧复核、一致性与重试用量
|   |-- results/                  脱敏逐项指标与清单
|   |   |-- intent.json           合成题逐次分类、计时、用量和汇总
|   |   |-- always-on/            online.json 首轮、online-entity.json 消歧复验、scaling.json 同盘回放、latency.csv 逐轮计时
|   |   |-- qwen/                 Qwen 六份脱敏 CSV 与一份 JSON 汇总清单
|   |   |-- deepseek-1214/        DeepSeek 四份脱敏 CSV 与一份 JSON 汇总清单
|   |   |-- judge/                calibration 与 dual-178 分别保存脱敏逐项表、逐票表和汇总
|   |   `-- revisions/            按源码提交和模型分别保存 C 组复验与独立题
|   `-- figures/                  architecture.svg、context.svg 与 hybrid_core.svg 架构和流程图
|-- pyproject.toml, uv.lock       Python 3.12，uv 管理
|-- web/
|   |-- __init__.py, server.py    账号隔离重置、对话管理与 SSE 活动推送、标题任务、并发调度、请求去重、待处理状态和独立的模型配置锁
|   `-- dist/                     哈希静态资源和 React 入口，测试前执行前端构建
|-- assistant/
|   |-- __init__.py               可安全显示的应用错误
|   |-- __main__.py               服务自检、交互入口、会话切换和追踪
|   |-- settings.py               用户配置、环境变量、千问北京按量嵌入/Rerank/意图配置校验和三裁判名单校验
|   |-- lexical.py                纯 Python 中文词法分词、按账号隔离 labels、精确专名识别、安全 FTS5 MATCH 与切块
|   |-- rerank.py                 可选异步 Cross-Encoder 精排（百炼 gte-rerank / BGE / Cohere / Jina）、公网固定连接与超时回退
|   |-- indexing.py               零外部请求本地结构迁移、按账号隔离词典、无损多空间切换与断点续跑后台分批补建
|   |-- forgetting.py             语义遗忘血缘撤销、完整回放内容的词法与分块向量 50∪50 扫描、请求与回复独立核验、按任务隔离 forget_targets、断点核验与墓碑持久化
|   |-- graph.py                  LangGraph 节点、工具循环、Web 活动状态与资料注入和压缩后重新检索共享记忆
|   |-- timeline.py               多对话迁移、完整消息序列、web_messages_fts/向量索引、按请求、回复和附件过滤 redacted_turns 与中断恢复
|   |-- intent.py                 意图服务配置校验与单标签分类，只决定 Web 建议检索
|   |-- model.py                  Anthropic Messages / OpenAI Chat Completions / OpenAI Responses 对话配置、流式阶段、完整工具参数和分步用量
|   |-- embeddings.py             Ollama 与远程嵌入、千问 1024 维最小合成验证、向量校验和模型标识
|   |-- context.py                完整执行组、页面快照和引用预算、Web 回复策略、滑动窗口和增量摘要
|   |-- memory.py                 双路 observe 30+30→10 对齐与 recall 50+50→20→5、按活跃空间校验 CLI 读写、版本/有效期/重复来源与语义遗忘
|   |-- retrieval.py              统一混合检索内核（sqlite-vec vec0 / NumPy 前置过滤、BM25、RRF 精确专名保留位）与旧审计兼容导出
|   |-- evidence.py               只读来源快照、遗忘墓碑过滤与三路提纯证据图（event_id + 向量 kNN + BM25，无手工 NOISE）
|   |-- dreams.py                 独立记忆进程、source_cache 增量向量缓存、同源提纯图选择与校验、复用后台补建与遗忘续跑
|   |-- insights.py               Web 建议双路 20+20→RRF 15 与标题+归纳+引文精排（最多 2 条）、追问锁定原签名与原向量
|   |-- mcp_server.py             本地日程、待办和笔记（同事务 notes_fts 2:1、600/80 分块 MaxSim、词法降级与幂等写入）
|   `-- tools.py                  stdio 客户端、按账号 env 透传配置（密钥不进命令行）和工具发现
|-- evals/
|   |-- __init__.py
|   |-- cases/                    dev.jsonl 开发题、paired.jsonl 正式题、holdout.jsonl 独立题
|   |   |-- always_on.jsonl        持续对话独立合成资料与近似主题干扰项
|   |   `-- intent.jsonl           100 条独立合成意图题与预设标签
|   |-- hybrid_probe.py           离线五组混合检索与语义遗忘合成对照（同义、伪词、专名 61 条复现、相邻实体、同义遗忘）
|   |-- intent.py                 两模型交替串行分类与离线复算
|   |-- run.py                    隔离业务快照，三组回放与状态判分
|   |-- manifest.py               记录代码提交、源码修改状态与依赖锁摘要
|   |-- context_probe.py          长对话裁剪与增量摘要对比
|   |-- sequence_probe.py         v0.0.5 与新版消息回放和检查器对照
|   |-- page_probe.py             v0.0.6 与当前页面感知版普通聊天和日报混合千轮对照
|   |-- timeline_probe.py         持续对话离线回放、新旧存储与遗忘对照
|   |-- always_on.py              隔离合成演练和原记录离线复核
|   |-- always_on_bench.py        同盘长对话和后台归纳开关配对量化
|   |-- judge/                    三裁判独立盲评，仅处理冻结的合成记录
|   |   |-- __init__.py
|   |   |-- __main__.py           接口自检、校准、续跑和离线汇总入口
|   |   |-- calibration.py        12 条独立校准样例与预设判定
|   |   |-- records.py            来源校验、硬性约束和盲评数据
|   |   |-- rubric.py             评分说明、结构校验和按维度多数表决
|   |   |-- client.py, runner.py  专用凭据、限流重试、缓存和恢复
|   |   `-- report.py             用量、一致性和脱敏结果导出
|   |-- report.py                 核对冻结清单，按快照复算，导出三组对照或单独复验
|   |-- rank_audit.py             只读向量缓存，离线核对公开题排名与分项得分
|   `-- longmemeval.py            清洗版公开题抽取及证据会话检索
|-- tests/
|   |-- conftest.py               离线测试用固定向量、用户配置隔离
|   |-- test_web.py               本机访问、服务商密钥复用与脱敏、历史恢复与自定义裁判回放
|   |-- test_cli.py               接口自检、SDK 客户端构造、响应错误分类、故障脱敏和终端恢复
|   |-- test_embeddings.py        接口协议、批量顺序、配置与索引隔离
|   |-- test_eval.py              评分器、数据隔离和标签检查
|   |-- test_intent.py            意图分类请求、逐题配对与发布结果复核
|   |-- test_evidence.py          离线复核发布表、逐题排名与跨轮模型比较
|   |-- test_report.py            配对、用量、判分复核与新旧清单兼容
|   |-- test_judge.py             业务约束、投票、盲评输入与汇总
|   |-- test_judge_transport.py   裁判协议、退避重试和断点恢复
|   |-- test_judge_evidence.py    离线核对发布票、原判分、通过率、一致性和用量
|   |-- test_rank_audit.py        排名变化、同会话多片段及只读缓存复算
|   |-- test_graph.py             图状态恢复和真实 MCP 联调
|   |-- test_timeline.py          中断、并发请求和时间线恢复
|   |-- test_dreams.py            整理来源、失效、进程恢复和归纳注入对照
|   |-- test_always_on.py         11 轮脚本模型回放和验收判据反例
|   |-- test_always_on_bench.py   配对初始状态、判分反例和两份发布表离线复核
|   |-- test_memory.py            记忆版本、排序与压缩
|   |-- test_lexical_rerank.py    纯 Python 中文分词、vec0/NumPy 前置过滤、61 条专名保留位、四协议 Rerank mock 与出站固定
|   |-- test_hybrid_config_migration.py  Web 千问按量 Embedding 必填校验、Rerank 配置、零网络迁移、无损空间切换与跨账号断点补建
|   |-- test_hybrid_seven_lines.py 七条业务线端到端验收（记忆、建议、千轮历史、MCP 笔记、语义遗忘、后台图谱、日报兴趣）
|   `-- test_tools.py             跨进程读写与重放
`-- .local/                      运行与评测数据，禁止提交
```

- 从根目录执行 `pnpm -C frontend install --frozen-lockfile` 和 `pnpm -C frontend build` 生成 web/dist，再跑 Web 测试。前端目录运行 `pnpm lint`、`pnpm run format:check`、`pnpm test` 和 `pnpm e2e`。根目录运行 `uv run --locked python -m tests.preview` 可在 8766 预览，PREVIEW_FIXTURES=1 注入隔离历史。
- 完整 Office 验收设置 OFFICE_RENDER_URL 指向独立 Gotenberg 服务后执行后端和浏览器测试，未设置时跳过实际转换场景。预览服务启动与 RSSHub 安装见 docs/DEPLOYMENT.md。
- 从根目录执行 `uv sync --locked`。运行 `uv run --locked python -m pytest -q`、`uv run --locked ruff check .` 和 `uv run --locked ruff format --check .`。
- `uv run --locked python -m assistant --check` 用合成输入实测两个服务，可能产生费用。`uv run --locked python -m assistant` 启动本地助理。网页时间线和终端检查点、有效记忆、业务记录保存在 .local/profile 下三个来源库，后台另写归纳库。工具循环回到上下文构建，只有新用户输入触发提取。
- `assistant`、`evals.run` 和 `evals.context_probe` 支持 `--deepseek`，专用密钥只用于官方 `deepseek-flash`，默认聊天配置和嵌入配置保持独立。
- 本地工具服务用 `uv run --locked python -m assistant.mcp_server .local/tools.sqlite`。每个用户和每次独立评测分配单独的数据目录。stdout 只用于 MCP 协议。
- `uv run web` 自动打开本机网页。与终端共用 .local/profile。网页保存的配置和密钥位于 ~/.personal_assistant/config.json，未保存的服务沿用环境变量或本机 Ollama。终端按服务优先读取环境变量。
- 设置 → 个人资料 → 重置夸夸需要二次确认。仅清除当前用户的助理配置、订阅、文件与业务库（包括记忆和归纳），保留登录账号、模型及服务商配置、模型密钥、有效的识图验证和后台整理开关。重置后重新引导。仅在隔离资料上测试重置。
- Web 用户首次进入需完成引导。添加或更换 Web 对话模型时发送两张合成图片验证，旧账号补测，产生模型用量。个人资料按账号保存，每轮 Web 对话携带，可在设置清空。完成引导进入聊天后由模型询问助理名字，选定名字后模型生成确认回复，两次均产生模型用量。tests.preview 离线测试替代连接、问候和命名回复。
- 日常聊天配置大模型和嵌入模型。Web 建议检索单独配置意图识别模型，按网页、进程环境、根目录 `.env` 的顺序整组读取。默认使用 `tongyi-intent-detect-v3`，只发送本轮问句和上轮建议标记。分类失败跳过归纳。Judge 仅用于评测，三个模型共用一个独立端点，旧批次按各自清单复算。禁止提交密钥、对话、原始数据、模型文件和运行目录。新增路径、模块边界、命令和交付物时同步更新此树。
- `uv run memory-worker` 单独启动后台整理，每分钟检查，网页空闲 5 分钟、自动尝试间隔至少 30 分钟。只读原始资料，独立写入 .local/profile/dreams.sqlite。真实整理会调用日常模型，测试使用隔离资料。
- 接手时先查看 docs/HANDOFF.md 和 docs/CHECKLIST.md。每次交付同步实际完成状态与仍需验证的内容。
- `uv run --locked --env-file .env python -m evals.intent --live` 向配置的百炼端点发送合成题并产生用量。用 `uv run --locked python -m evals.intent --recheck docs/results/intent.json` 离线复算。
- 用 `uv run --locked python -m evals.always_on --live` 进行 11 轮隔离合成实测，会调用日常模型。`--recheck <运行目录>` 只读复核本地合成记录，不发起模型请求。
- `uv run --locked python -m evals.always_on_bench --scale` 离线测 SQLite 增长与延迟。`--live` 对 8 组独立资料运行 8 个整理批次和 32 轮前台请求，会调用日常服务。`--recheck <运行目录>` 在本机复算同批结果，原始记录不得提交。
- 评测命令见 README.md。助理评测每次在 .local/runs/ 下生成独立目录，裁判同一批次复用回执。正式任务和独立题不能用于调参，公开题的答案标注仅用于评分。
- 用 `uv run --locked python -m evals.report` 导出到新目录。单独复验可用 `--recheck` 或 `--holdout`，两者同报时必须是同一版本。用 `uv run --locked python -m pytest -q tests/test_evidence.py` 离线核算已发布的脱敏表。
- `uv run --locked python -m evals.judge` 提供 `check`、`run --preset calibration`、`run --preset dual-178`、`report --run`。先用开发样例校准，正式运行前加 `--dry-run` 核验来源。只向专用裁判服务发送必要的合成证据，保留原评分。用 `uv run --locked python -m pytest -q tests/test_judge_evidence.py` 离线复算发布表。
- docs/results/judge/ 保留原始自动判定和分歧标记。docs/JUDGE_EVALUATION.md 按模型、题号另列复核依据与结论，区分泄露已撤销信息和主动提及无关记忆。
- 每轮完成后通过测试、Lint、格式和 Codex 子智能体代码审核。检查状态、工作区及暂存差异，只提交本轮文件，采用 Conventional Commits。

- 运行 `uv run --locked python -m evals.sequence_probe` 进行本机合成消息对照，需本地 v0.0.5 标签。设置 → 开发者选项可开启后续 Web 请求检查。
- 运行 `uv run --locked python -m evals.page_probe` 使用本地 v0.0.6 标签进行两组千轮合成页面对照，使用离线脚本模型。
- 运行 `uv run --locked python -m evals.hybrid_probe` 执行离线五组混合检索与语义遗忘合成对照（同义、伪词、CS4417 61 条专名保留位、相邻实体、同义遗忘）。新版 Web 必填对话模型与千问 AI 平台北京地域按量 Embedding Key（`qwen3.7-text-embedding-flash`，1024 维，禁止 Token Plan），可选 Cross-Encoder 重排（支持百炼 gte-rerank / BGE / Cohere / Jina）。CLI 与离线评测继续兼容本地 Ollama 与既有嵌入配置。
