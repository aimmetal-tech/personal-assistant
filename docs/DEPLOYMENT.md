# 夸夸（kuakua）生产部署

应用仓库名为 digital-assistant，使用华为云北京四私有镜像库 `kuakua/digital-assistant`。域名为 `kuakua.liuliurq.com`。镜像和服务器职责分开，常规发版不会替换网关和宿主脚本。

## 首次安装

- 在阿里云宝塔 Nginx 的站点目录单独安装 deploy/gateway/nginx.conf。首次签证前仅加载其中 80 端口配置，保留 ACME 路径。以 /var/www/assistant-acme 为 webroot 用 Certbot 签发，续签后通过 nginx -t 再平滑重载。
- 阿里云 deploy 运行 assistant-tunnel.service。/etc/assistant-tunnel.env 设置 TARGET 和 PORT，目标为华为云 assistant-tunnel 账号及 SSH 端口。隧道私钥、经可信渠道核对的服务器公钥分别放在 /home/deploy/.ssh/assistant-tunnel 和 assistant-known-hosts。华为云目标账号仅允许来自网关的本地转发，PermitOpen 仅允许 127.0.0.1:8080，MaxSessions 为 0。
- 华为云 Ubuntu 24.04 安装 docker.io、docker-compose-v2，创建无特权 deploy 用户。将审核过的 deploy 目录复制到临时目录，以 root 执行 bash scripts/bootstrap.sh，然后移除安装副本。主目录 /opt/digital-assistant 仅 root 可访问，data 属于 UID 10001。仅使用独立 Actions 公钥，authorized_keys 条目前缀为 `restrict,command="sudo -n /opt/digital-assistant/bin/deploy.sh"`。日常本地维护密钥与流水线隔离。
- 服务器 .env 保留首次生成的 APP_ENCRYPTION_KEY 和 PUBLIC_ORIGIN。填入 TURNSTILE_SITE_KEY、TURNSTILE_SECRET_KEY、RESEND_API_KEY 和 RESEND_FROM，权限 0600。站点名需匹配 Turnstile，发信域名需通过 Resend 验证。主密钥单独离线备份，替换后旧模型配置无法解密。
- 用 SWR 只读凭据通过 docker --config /opt/digital-assistant/registry login 和 --password-stdin 登录。发布前校验 Compose 模板 SHA-256，不一致时直接终止。更新宿主模板和脚本时重新执行 bootstrap.sh，已保存的发行版本继续使用各自的 Compose 快照。

## 账号升级

首次启动会给现有账号库增加密码哈希字段和登录限流表。旧用户在登录页选择「注册或设置密码」，验证邮箱并设密后继续使用原账号和资料。新用户注册时走同一验证流程。日常登录使用邮箱和密码，只有注册及首次设密需要 Turnstile 和 Resend。回滚到旧版镜像会恢复邮箱验证码登录。

发版前在宝塔站点同步 `deploy/gateway/nginx.conf` 的认证路由限流规则，运行 `nginx -t` 后平滑重载。镜像发布流程与网关更新独立。网关规则同时覆盖旧版验证码确认接口，支持回滚。

## GitHub Actions

启用前在仓库 Settings → Environments 创建 production。只允许 main 分支和 v* 标签。用 Rulesets 限制版本标签的创建、更新和删除权限给发布维护者，保护 main。PR 和 CI 无生产凭据。

| Environment secret | 内容 |
|---|---|
| SWR_USERNAME、SWR_PASSWORD | kuakua-push 的北京四登录名及派生登录密码 |
| DEPLOY_HOST、DEPLOY_PORT、DEPLOY_USER | 华为云 SSH 地址、端口和 deploy |
| DEPLOY_SSH_KEY | 专用 assistant-actions-deploy 私钥全文 |
| DEPLOY_KNOWN_HOSTS | 已通过现有可信 SSH 验证的 [地址]:端口 与服务器公钥 |

发布时在已合入 main 的提交上创建并推送 vX.Y.Z 标签。CI、容器检查通过后推送版本和完整提交 SHA 标签，按摘要切换，生产任务串行执行。失败先检查 Actions Summary、服务器 current 及容器状态。相同版本禁止替换为不同摘要。需要重新部署或恢复时，在 main 上运行 Redeploy or roll back，输入最近 5 个成功版本之一。

服务端使用全局文件锁，切换前停止双容器并备份，120 秒内检查两个容器健康，再从本机及公网探测就绪接口。失败恢复上一版本，首次失败没有上一版本时保持停机。回滚只切换代码与配置，数据库保持原状。只允许向后兼容的数据结构变更。日常备份通过 SQLite 在线备份逐库生成，不提供跨库同时刻快照或异地容灾。

## 备份和故障演练

将 deploy/backup 的两个单元安装到华为云 /etc/systemd/system，再执行 systemctl daemon-reload 和 systemctl enable --now assistant-backup.timer。每天北京时间 03:20 备份，保留七天。恢复前停应用，另存当前数据，核对副本后恢复目录和 UID 10001 权限。应用配置和主密钥单独保管。

在仓库根目录用临时 Linux 容器运行以下命令。脚本模拟 Docker 和 HTTP 的失败，执行真实的切换及 SQLite 备份脚本。不要直接在生产服务器运行演练脚本。

```sh
docker run --rm --network none -v "$PWD/deploy:/src:ro" python:3.12-slim bash /src/scripts/rehearse.sh
```


## RSSHub

在已运行 Mihomo（127.0.0.1:7890）的 Ubuntu 主机执行 `sudo bash deploy/rsshub/install.sh`。需要 Docker Compose、systemd、Python 3、openssl 和空闲的 172.30.87.0/24。三份镜像按摘要固定，镜像仓库不可直连时先经代理预拉。凭据位于 /opt/rsshub/.env，不提交。转发仅绑定 br-kuakua-rss 的 17890 端口。使用 `cd /opt/rsshub && docker compose ps` 查看状态。升级保留 .env 和原 Compose 文件，回滚使用旧文件与对应摘要重新 up。只停止独立订阅服务可在该目录执行 `docker compose down`。

将 /opt/rsshub/.env 中的 RSSHUB_KEY 通过受限配置写入应用 .env，设置 RSSHUB_URL=http://rsshub:1200、FEED_EXTERNAL=true、FEED_NETWORK=kuakua-feeds、TOOLS_PROXY=http://172.30.87.1:17890。浏览器令牌仅供订阅服务使用。生产应用仍按发布流程更新 Compose 模板。

## Office 预览

部署前在生产机预拉 Compose 中 renderer 的固定摘要镜像，在应用环境设置 `COMPOSE_PROFILES=office` 与 `OFFICE_RENDER_URL=http://renderer:3000`。渲染服务只连接 internal 网络，不发布端口。单并发，限制 1 GiB，关闭远程下载、浏览器和 Webhook，并限制 LibreOffice 外链。镜像含 Noto CJK。通过 `docker compose --profile office config -q` 核对。上线文件上传前同时更新 HTTPS 网关的 /api/files 限制和备份脚本。恢复需将 files.sqlite 与同份备份的 files 目录一起恢复，预览可重新生成。

本机可单独运行 `docker run -d --name kuakua-render -p 127.0.0.1:13000:3000 --memory 1g gotenberg/gotenberg:8@sha256:53073e798c8ef39ea2187e44cb67bab77894ea2509100b94c4fe3b461f7b2996 gotenberg --api-disable-download-from --webhook-disable --chromium-disable-routes --libreoffice-deny-private-ips --libreoffice-deny-public-ips --api-body-limit=32MB --api-timeout=60s`，配置 OFFICE_RENDER_URL=http://127.0.0.1:13000 后启动 Web。指定该环境变量运行 `uv run --locked python -m pytest tests/test_office.py` 才会执行真实渲染用例。未配置时仍可下载文件。

## Web 统一模型

在服务器受限的 `.env` 中按组设置，变量清单见根目录 `.env.example`。Compose 将相同的组注入 web 和 worker。修改后同时重建这两个容器。本机预览真实服务时，向 Web 和 memory-worker 进程注入同一组变量。不要把带密钥的 Compose 展开结果写入日志。

| 用途 | 服务端变量 |
| --- | --- |
| 对话 | `SITE_LLM_BASE_URL`、`SITE_LLM_API_KEY`、`SITE_LLM_MODEL`，`SITE_LLM_PROTOCOL` 默认 anthropic，也支持 openai-completions、openai-responses |
| 向量 | `SITE_EMBEDDING_API_KEY` 仅接受千问北京按量密钥，固定 qwen3.7-text-embedding-flash 和 1024 维 |
| 可选重排 | `SITE_RERANK_BASE_URL`、`SITE_RERANK_API_KEY`、`SITE_RERANK_MODEL`，`SITE_RERANK_PROTOCOL` 默认 auto |
| 可选意图分类 | `SITE_DASHSCOPE_BASE_URL`（如 https://dashscope.aliyuncs.com/compatible-mode/v1）、`SITE_DASHSCOPE_API_KEY`，`SITE_DASHSCOPE_INTENT_MODEL` 默认 tongyi-intent-detect-v3 |

意图分类仅由站长提供。升级时将站点专用的地址和密钥注入上述 `SITE_DASHSCOPE_*` 变量。本机 Web 同样只读取进程里的这组变量，旧用户配置、普通 `DASHSCOPE_*` 和项目 `.env` 不会自动接管。地址或密钥缺失、请求失败时跳过当轮建议归纳，聊天和工具保持可用。独立评测继续使用原有配置。

未启用的组留空。对话、向量和重排三组均优先使用账号自定义配置，恢复统一模型只清除对应绑定。配置错误不会换用另一组凭据。识图及向量验证使用合成输入，确认后会向千问发送需补建的资料。站点承担统一模型调用费用，轮换对话或向量密钥后需重新验证对应组。站点密钥不会复制到用户或服务商记录。
