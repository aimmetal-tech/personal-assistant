# 夸夸（kuakua）生产部署

应用仓库名为 digital-assistant，使用华为云北京四私有镜像库 `kuakua/digital-assistant-backend` 和 `kuakua/digital-assistant-frontend`。域名为 `kuakua.liuliurq.com`。镜像和服务器职责分开，常规发版不会替换网关和宿主脚本。

## 首次安装

- 在阿里云宝塔 Nginx 的站点目录单独安装 deploy/gateway/nginx.conf。首次签证前仅加载其中 80 端口配置，保留 ACME 路径。以 /var/www/assistant-acme 为 webroot 用 Certbot 签发，续签后通过 nginx -t 再平滑重载。
- 阿里云 deploy 运行 assistant-tunnel.service。/etc/assistant-tunnel.env 设置 TARGET 和 PORT，目标为华为云 assistant-tunnel 账号及 SSH 端口。隧道私钥、经可信渠道核对的服务器公钥分别放在 /home/deploy/.ssh/assistant-tunnel 和 assistant-known-hosts。华为云目标账号仅允许来自网关的本地转发，PermitOpen 仅允许 127.0.0.1:8080，MaxSessions 为 0。
- 华为云 Ubuntu 24.04 安装 docker.io、docker-compose-v2，创建无特权 deploy 用户。将审核过的 deploy 目录复制到临时目录，以 root 执行 bash scripts/bootstrap.sh，然后移除安装副本。主目录 /opt/digital-assistant 仅 root 可访问，data 属于 UID 10001。仅使用独立 Actions 公钥，authorized_keys 条目前缀为 `restrict,command="sudo -n /opt/digital-assistant/bin/deploy.sh"`。日常本地维护密钥与流水线隔离。
- 服务器 .env 保留首次生成的 APP_ENCRYPTION_KEY 和 PUBLIC_ORIGIN。填入 TURNSTILE_SITE_KEY、TURNSTILE_SECRET_KEY、RESEND_API_KEY 和 RESEND_FROM，权限 0600。站点名需匹配 Turnstile，发信域名需通过 Resend 验证。主密钥单独离线备份，替换后旧模型配置无法解密。
- 用 SWR 只读凭据执行 `docker --config /opt/digital-assistant/registry login swr.cn-north-4.myhuaweicloud.com --username "$SWR_USERNAME" --password-stdin`，从标准输入提供密码。发布前校验 Compose 模板 SHA-256，不一致时直接终止。更新宿主模板和脚本时重新执行 bootstrap.sh，已保存的发行版本继续使用各自的 Compose 快照。

## 首次启用 PostgreSQL

前端 Node 独占 127.0.0.1:8080。保留原 SSH 隧道和 Nginx 的 Host、X-Forwarded-For 覆盖规则。Node 只接收 PUBLIC_ORIGIN、TRUSTED_PROXY 和内部 API_ORIGIN=http://backend:8080，后端和数据库不发布端口。

### 准备服务器

以下操作由 root 在 /opt/digital-assistant 的 Bash 终端完成。全新安装按上节生成配置，跳过所有旧站专用步骤。升级旧站时，**先保留旧部署文件，再安装新版脚本**。暂停已启用的 assistant-backup.timer，等待正在运行的 assistant-backup.service 结束，禁止其他人同时发版。旧站仍可服务，暂不创建 postgres-write-enabled。

```bash
# 仅旧站，在安装新版 bootstrap.sh 之前执行
cd /opt/digital-assistant
set -euo pipefail
umask 077
exec 9>deployment.lock
flock 9
snapshot=$(mktemp -d "$PWD/backups/sqlite-cutover.XXXXXXXX")
cp -a .env bin compose.yaml releases current "$snapshot/"
if [[ -f active.site ]]; then cp -a active.site "$snapshot/"; fi
printf '旧站备份位置 %s\n' "$snapshot"
flock -u 9
exec 9>&-
```

安装新版 bootstrap.sh 后，现有 .env 需要补入 POSTGRES_PASSWORD 和 APP_DB_PASSWORD，各用一次 `openssl rand -hex 32` 生成，保留原 APP_ENCRYPTION_KEY。新旧安装都要先设置 TRUSTED_PROXY=127.0.0.1。用以下命令只启动数据库，临时镜像名仅供 Compose 解析，不会启动应用。用输出的宿主网桥网关单一 IP 替换 .env 的 TRUSTED_PROXY，网桥变化时复核。

```bash
cd /opt/digital-assistant
export DOCKER_CONFIG="$PWD/registry"
BACKEND_IMAGE=setup FRONTEND_IMAGE=setup docker compose -p digital-assistant up -d --wait postgres
docker network inspect digital-assistant_default --format '{{(index .IPAM.Config 0).Gateway}}'
```

新卷通过 postgres/init.sh 初始化角色和扩展，已有卷不会重复运行。仅 migrate 使用 da_owner 执行 DDL。backend 和 worker 使用 da_app。修改 .env 不能替代数据库密码轮换。

### 旧站停写导入

1. 推送新版本标签。先批准 production 的 publish，记录 Actions Summary 中的标签、backend 与 frontend 的完整 sha256 摘要。**暂不批准 deploy**。没有环境审核时，首次 deploy 会被未开闸的受限脚本拒绝，退出码 67。保留本次运行，完成导入后只重跑失败的 deploy，复用已发布的镜像。
2. 在网关暂停外部业务流量，保留公网 /readyz 供发布探测。保持同一 Bash 会话，使用上面记录的 snapshot 绝对路径。按本次 publish 输出填入 VERSION、BACKEND_DIGEST、FRONTEND_DIGEST。先拉取镜像再停服务。旧 Compose 必须使用 current 下的历史模板和单镜像 digest。
3. 下列脚本在锁内停旧服务、备份完整 data 并校验只读快照。检查备份空间足够，快照内各账号文件保留原 UID 10001 权限。数据库迁移和导入期间禁止外部写入。backend 一次性容器继承当前 .env 的主密钥和 da_app 连接，/legacy 只读，/data 仍指向原附件目录。同名附件会比对摘要。

```bash
cd /opt/digital-assistant
set -euo pipefail
umask 077
: "${snapshot:?}" "${VERSION:?}" "${BACKEND_DIGEST:?}" "${FRONTEND_DIGEST:?}"
export DOCKER_CONFIG="$PWD/registry"
repo=swr.cn-north-4.myhuaweicloud.com/kuakua/digital-assistant
export BACKEND_IMAGE="$repo-backend@$BACKEND_DIGEST"
export FRONTEND_IMAGE="$repo-frontend@$FRONTEND_DIGEST"
docker pull "$BACKEND_IMAGE"
docker pull "$FRONTEND_IMAGE"
exec 9>deployment.lock
flock 9
[[ ! -e $snapshot/running && ! -e $snapshot/data && ! -e $snapshot/data.pending ]] || {
  echo '已有停写记录或快照，请核对后从导入步骤重试' >&2
  exit 1
}
export APP_IMAGE="$repo@$(cat current/digest)"
old=(docker compose --project-directory "$PWD" --env-file .env -p digital-assistant -f current/compose.yaml)
"${old[@]}" ps -q --status running web worker > "$snapshot/running"
"${old[@]}" stop web worker
bin/backup.sh --check-stopped
cp -a data "$snapshot/data.pending"
mv -T "$snapshot/data.pending" "$snapshot/data"
```

### 从已完成的快照导入或重试

首次导入继续使用持锁会话。若导入中断且原会话已退出，保持维护和停写，重新进入 /opt/digital-assistant，执行 `set -euo pipefail` 和 `umask 077`，恢复上面的 snapshot、版本、双摘要及镜像环境变量，执行 `exec 9>deployment.lock` 和 `flock 9` 后从下方继续。保留原 running 记录，不重复停服和复制快照。如果只留下 data.pending，先确认旧站从未恢复写入，复核停写后将 data 完整复制到新的临时目录，成功后改名为快照下的 data。若旧站已恢复写入，必须重新取快照并使用干净的目标库。

```bash
[[ -f $snapshot/running && -d $snapshot/data ]]
bin/backup.sh --check-stopped
dc=(docker compose -p digital-assistant)
"${dc[@]}" run --rm --no-deps migrate
importer=("${dc[@]}" run --rm --no-deps -T -v "$snapshot/data:/legacy:ro" backend python -m migrations.import_sqlite /legacy /data --site)
"${importer[@]}" --check-only > "$snapshot/check.json"
"${importer[@]}" > "$snapshot/import.json"
python3 - "$snapshot" <<'PY'
import json, pathlib, sys
folder = pathlib.Path(sys.argv[1])
counts = [json.loads((folder / name).read_text())["rows"] for name in ("check.json", "import.json")]
if counts[0] != counts[1]:
    raise SystemExit("导入汇总不一致")
print(counts[0])
PY
```

检查账号、业务记录数量和附件核验结果。任何命令失败均不得开闸。导入器按账号提交，重跑时遇到数据不一致会拒绝覆盖。开闸前如需撤回，在持锁状态下恢复快照中的旧 .env、脚本、模板和站点配置，按 `"$snapshot/running"` 记录的容器 ID 逐一执行 docker start，恢复网关和原定时器。若已恢复 SQLite 写入，后续切换须重新停写取快照，并用未污染的新 PostgreSQL 目标库导入。

核对通过后才在持锁会话执行以下操作，标记只批准本次版本和这一对摘要。释放锁之后再批准 deploy 或只重跑失败的 deploy。不得重新构建并复用先前的批准。脚本会拒绝仍有旧服务运行或与批准版本不符的切换。

```bash
printf '%s %s %s\n' "$VERSION" "$BACKEND_DIGEST" "$FRONTEND_DIGEST" > postgres-write-enabled.next
mv -T postgres-write-enabled.next postgres-write-enabled
flock -u 9
exec 9>&-
```

开闸后即使发布失败也不得重启 SQLite。保持维护状态，使用匹配当前数据库的 PostgreSQL 版本向前修复。若首次切换需更换镜像，在仍无成功 PostgreSQL 版本的情况下重新审核并更新标记，不再导入旧数据。发布成功后验证登录、业务读写和附件访问，恢复外部流量和定时器。旧站快照含敏感数据，独立保管，不受七天自动清理规则管理。

## GitHub Actions

启用前在仓库 Settings → Environments 创建 production。只允许 main 分支和 v* 标签。用 Rulesets 限制版本标签的创建、更新和删除权限给发布维护者，保护 main。下表中的 SSH 和镜像仓库凭据存放在 production 环境级 Secrets 中。当前 PR 和 CI 工作流不引用这些凭据或仓库级 `ENV_FILE`。

| Environment secret | 内容 |
|---|---|
| SWR_USERNAME、SWR_PASSWORD | kuakua-push 的北京四登录名及派生登录密码 |
| DEPLOY_HOST、DEPLOY_PORT、DEPLOY_USER | 华为云 SSH 地址、端口和 deploy |
| DEPLOY_SSH_KEY | 专用 assistant-actions-deploy 私钥全文 |
| DEPLOY_KNOWN_HOSTS | 已通过现有可信 SSH 验证的 [地址]:端口 与服务器公钥 |

发布时在已合入 main 的提交上创建并推送 vX.Y.Z 标签。CI、容器检查通过后推送版本和完整提交 SHA 标签，按摘要切换，生产任务串行执行。失败先检查 Actions Summary、服务器 current 及容器状态。相同版本禁止替换为不同摘要。需要重新部署或恢复时，在 main 上运行 Redeploy or roll back，输入最近 5 个成功版本之一。

同一标签发布两个镜像，服务器按版本保留 backend、frontend 摘要、Compose 快照和 schema 文件中的 Alembic revision。持锁停止三个应用服务，保留 PostgreSQL 在线，复核停写并备份后由 migrate 执行 Alembic，随后检查服务健康、本机和公网就绪接口。手动回退须与数据库当前 revision 完全一致，版本不符时在停机前拒绝。发布失败时也只恢复相同 revision 的旧镜像和站点设置。首次失败、版本改变或无法读取数据库版本时保持停写，排查后向前修复。不会自动降级数据库。

## 备份和故障演练

将 deploy/backup 的两个单元安装到华为云 /etc/systemd/system，再执行 systemctl daemon-reload 和 systemctl enable --now assistant-backup.timer。每天北京时间 03:20 备份，保留七天。每份含 pg_dump 自定义归档 assistant.dump、附件 files.tar 和 SHA256SUMS。应用配置和主密钥单独保管。

定时任务与发布共用 deployment.lock。手动执行 bin/backup.sh 与定时任务行为相同。脚本记录此项目中正在运行的 backend 和 worker 容器 ID，停止这些容器后复核 web、backend 和 worker 均已停写。若仍有活动或重启中的写入方，终止备份。复核通过后依次执行 pg_dump 和附件归档。归档结束立即恢复原先运行的容器，再检查归档目录并生成校验文件。期间前端仍可打开，API 和后台任务短暂不可用。备份失败或收到终止信号时也会尝试恢复，不会启动原本停机的服务。仅发布脚本在持锁且已完成停写时调用 bin/backup.sh --deployment，备份失败时不执行迁移，恢复原版本。运维手工导入和直接写库操作也需避开备份窗口。

### 隔离冷恢复

使用独立 PG18 容器和空卷验证，禁止将 pg_restore 指向运行中的业务库。将 backup 设为备份绝对路径。下列命令不发布端口，容器内角色使用临时随机密码。

```bash
cd /opt/digital-assistant
set -euo pipefail
umask 077
: "${backup:?}"
(cd "$backup" && sha256sum -c SHA256SUMS)
restore=$(mktemp -d "$PWD/backups/restore.XXXXXXXX")
pg=$(docker run -d --network none -e POSTGRES_USER=da_owner -e POSTGRES_DB=assistant \
  -e POSTGRES_PASSWORD="$(openssl rand -hex 32)" -e APP_DB_PASSWORD="$(openssl rand -hex 32)" \
  -v "$PWD/postgres/init.sh:/docker-entrypoint-initdb.d/10-assistant.sh:ro" \
  pgvector/pgvector:pg18-bookworm@sha256:a4ef0e037c156e06c65a59e5633ef42cb70bf7c4008a48b2d36ebad76aa34784)
printf '隔离容器 %s，恢复目录 %s\n' "$pg" "$restore"
for attempt in {1..60}; do
  if docker exec "$pg" pg_isready -h 127.0.0.1 -U da_owner -d assistant; then break; fi
  sleep 1
done
docker exec "$pg" pg_isready -h 127.0.0.1 -U da_owner -d assistant
docker exec "$pg" createdb -U da_owner cold_restore
docker exec -i "$pg" pg_restore -U da_owner -d cold_restore --exit-on-error < "$backup/assistant.dump"
docker exec "$pg" psql -X -v ON_ERROR_STOP=1 -U da_owner -d cold_restore -c 'SELECT version_num FROM alembic_version' -c 'SELECT count(*) FROM users'
docker exec "$pg" psql -X -v ON_ERROR_STOP=1 -U da_app -d cold_restore -c 'SELECT count(*) FROM notes'
tar -xf "$backup/files.tar" -C "$restore"
chown -R 10001:10001 "$restore"
```

核验 revision、账号数量和附件，da_app 未设置账号时可见笔记应为 0。纯演练结束后仅移除记录的隔离容器和匿名卷 `docker rm -fv "$pg"`，妥善保管恢复出的附件。实际灾难切换须先停写并另存当前库与附件，使用匹配 revision 的应用版本，将已核验的数据库与附件成对恢复。

在仓库根目录用临时 Linux 容器运行以下命令。脚本模拟 Docker 和 HTTP 的失败，验证旧服务停写与版本门禁、双摘要切换、备份失败时阻止迁移、跨 revision 回退拒绝、七天备份保留和配置隔离。发布 CI 另用 `bash deploy/scripts/smoke.sh backend:check frontend:check` 在独立 Compose 项目真实迁移并把备份恢复到空库。两个测试账号各有一条 ID 为 1 的笔记，恢复后使用 da_app 确认各自只能读到本账号的内容，无账号作用域时读取结果为空。不要直接在生产服务器运行演练脚本。

```sh
docker run --rm --network none -v "$PWD/deploy:/src:ro" python:3.12-slim bash /src/scripts/rehearse.sh
```


## Web 会话缓存（可选）

默认关闭。Redis 仅保存可重建的缓存，PostgreSQL 仍是业务数据来源。backend 不等待缓存就绪。自建服务 assistant-redis 使用独立网络，不复用 RSSHub 的 Redis，不写 RDB 或 AOF，按 256 MiB、allkeys-lru 淘汰。不纳入备份，恢复数据库时先停写并重建缓存容器，外部缓存换用新密钥。

用 `openssl rand -hex 32` 生成 REDIS_PASSWORD，另用 `openssl rand -base64 32 | tr '+/' '-_'` 生成独立 Fernet 密钥 REDIS_CACHE_ENCRYPTION_KEY。不要复用 APP_ENCRYPTION_KEY。以下地址中的 PASSWORD 换成生成的十六进制密码。

- 本机在项目 .env 设置 REDIS_PASSWORD、REDIS_URL=`redis://:PASSWORD@127.0.0.1:6379/0` 和 REDIS_CACHE_ENCRYPTION_KEY，用 `docker compose up -d assistant-redis` 单独启动。仅绑定 127.0.0.1，可用 REDIS_PORT 修改默认 6379，地址端口同步修改。Web 也可通过进程环境同时提供地址与加密密钥。
- 生产先通过 bootstrap.sh 同步模板和发布脚本。仅在服务器 .env 设置 COMPOSE_PROFILES=cache（同时渲染 Office 用 office,cache）、REDIS_PASSWORD、REDIS_URL=`redis://:PASSWORD@assistant-redis:6379/0` 和 REDIS_CACHE_ENCRYPTION_KEY。不要写入 GitHub ENV_FILE。只有 backend 获取连接地址与加密密钥，Redis 不发布端口。发布脚本在停写前检查候选模板启用的缓存密码格式和镜像，缺少镜像时按固定摘要拉取，拉取失败保留原服务。回滚至不含缓存的模板时跳过检查。
- 使用独立托管 Redis 或兼容的 Tair 实例时只配置 REDIS_URL 与 REDIS_CACHE_ENCRYPTION_KEY，不启用 cache，按服务要求填写连接地址。轮换缓存密钥会使旧缓存失效。

停用时清空两个应用变量，从 COMPOSE_PROFILES 移除 cache，按原流程重新发布。若之前启用过自建缓存，在应用切换后通过对应模板执行 `docker compose --profile cache stop assistant-redis`（生产指定原项目、模板与镜像变量）。

## RSSHub

在已运行 Mihomo（127.0.0.1:7890）的 Ubuntu 主机执行 `sudo bash deploy/rsshub/install.sh`。需要 Docker Compose、systemd、Python 3、openssl 和空闲的 172.30.87.0/24。三份镜像按摘要固定，镜像仓库不可直连时先经代理预拉。凭据位于 /opt/rsshub/.env，不提交。转发仅绑定 br-kuakua-rss 的 17890 端口。使用 `cd /opt/rsshub && docker compose ps` 查看状态。升级保留 .env 和原 Compose 文件，回滚使用旧文件与对应摘要重新 up。只停止独立订阅服务可在该目录执行 `docker compose down`。

将 /opt/rsshub/.env 中的 RSSHUB_KEY 通过受限配置写入应用 .env，设置 RSSHUB_URL=http://rsshub:1200、FEED_EXTERNAL=true、FEED_NETWORK=kuakua-feeds、TOOLS_PROXY=http://172.30.87.1:17890。浏览器令牌仅供订阅服务使用。生产应用仍按发布流程更新 Compose 模板。

## Office 预览

部署前在生产机预拉 Compose 中 renderer 的固定摘要镜像，在应用环境设置 `COMPOSE_PROFILES=office` 与 `OFFICE_RENDER_URL=http://renderer:3000`。渲染服务只连接内部网络 `documents`，不发布端口。单并发，限制 1 GiB，关闭远程下载、浏览器和 Webhook，并限制 LibreOffice 外链。镜像含 Noto CJK。通过 `docker compose --profile office config -q` 核对。上线文件上传前同时更新 HTTPS 网关的 /api/files 限制和备份脚本。恢复需将数据库与同份备份的 files 目录一起恢复，预览可重新生成。

本机可单独运行 `docker run -d --name kuakua-render -p 127.0.0.1:13000:3000 --memory 1g gotenberg/gotenberg:8@sha256:53073e798c8ef39ea2187e44cb67bab77894ea2509100b94c4fe3b461f7b2996 gotenberg --api-disable-download-from --webhook-disable --chromium-disable-routes --libreoffice-deny-private-ips --libreoffice-deny-public-ips --api-body-limit=32MB --api-timeout=60s`，配置 OFFICE_RENDER_URL=http://127.0.0.1:13000 后启动 Web。指定该环境变量运行 `uv run --locked python -m pytest tests/test_office.py` 才会执行真实渲染用例。未配置时仍可下载文件。

## Web 统一模型

首次启用前，按上面的安装步骤用 bootstrap.sh 同步本版部署、备份脚本、数据库初始化脚本和 Compose 模板，保留现有 SSH 强制命令和服务器 `.env`。首次用新版工作流发布支持统一模型的镜像。旧脚本拒绝带配置的新请求，保留版本的 Compose 缺少任一站点变量时也会在停服前拒绝非空配置。不要改写历史模板。

在仓库 Settings → Secrets and variables → Actions → Repository secrets 编辑仓库级 Secret `ENV_FILE`。当前仅 `release.yml` 和 `rollback.yml` 的 production 作业在受限部署步骤引用它。production 环境保护规则只约束声明该环境的作业。有仓库写权限的人可以通过其他工作流引用仓库级 Secret，因此只应授予可信人员写权限。

复制 [.env.example 第 29–40 行](../.env.example#L29-L40)，按下表填写所需组。每行 `KEY=value`，支持 LF、CRLF 和空行。第一个等号之后按字面传递，保留空格、等号、引号、反斜杠、`#` 和 `$`，无需加引号或转义。不写注释或 export。重复、未知、格式错误或仅空行的内容会被拒绝。

- 保存 Secret 不会触发部署。下次标签发布或在 main 手动运行 Redeploy or roll back 时，production 的受限步骤经 SSH 标准输入传入本次配置。指定当前版本即可重新部署。手动回滚也使用本次 Secret，若要恢复历史站点设置，先填写对应值。
- 非空时统一接管全部 12 项，遗漏和 `KEY=` 均传空字符串，协议等仍按应用默认值处理。清空或删除整个 Secret 后，下次部署恢复服务器 `.env` 模式。服务器主密钥、认证等配置始终留在原文件。
- backend 和 worker 使用同一组变量。服务器仅在 `active.site`（root，0600）保留当前覆盖值供失败恢复，切换失败按原配置启动旧版本。勿将 Compose 展开结果写入日志。手动重建容器也应走上述工作流。本机预览时给 Web 和 memory-worker 注入相同变量。

| 用途 | 服务端变量 |
| --- | --- |
| 对话 | `SITE_LLM_BASE_URL`、`SITE_LLM_API_KEY`、`SITE_LLM_MODEL`，`SITE_LLM_PROTOCOL` 默认 anthropic，也支持 openai-completions、openai-responses |
| 向量 | `SITE_EMBEDDING_API_KEY` 仅接受千问北京按量密钥，固定 qwen3.7-text-embedding-flash 和 1024 维 |
| 可选重排 | `SITE_RERANK_BASE_URL`、`SITE_RERANK_API_KEY`、`SITE_RERANK_MODEL`，`SITE_RERANK_PROTOCOL` 默认 auto |
| 可选意图分类 | `SITE_DASHSCOPE_BASE_URL`（如 https://dashscope.aliyuncs.com/compatible-mode/v1）、`SITE_DASHSCOPE_API_KEY`，`SITE_DASHSCOPE_INTENT_MODEL` 默认 tongyi-intent-detect-v3 |

意图分类仅由站长提供。升级时将站点专用的地址和密钥注入上述 `SITE_DASHSCOPE_*` 变量。本机 Web 同样只读取进程里的这组变量，旧用户配置、普通 `DASHSCOPE_*` 和项目 `.env` 不会自动接管。地址或密钥缺失、请求失败时跳过当轮建议归纳，聊天和工具保持可用。独立评测继续使用原有配置。

未启用的组留空。对话、向量和重排三组均优先使用账号自定义配置，恢复统一模型只清除对应绑定。配置错误不会换用另一组凭据。识图及向量验证使用合成输入，确认后会向千问发送需补建的资料。站点承担统一模型调用费用，轮换对话或向量密钥后需重新验证对应组。站点密钥不会复制到用户或服务商记录。
