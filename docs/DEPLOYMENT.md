# 夸夸（kuakua）生产部署

应用仓库名为 digital-assistant，使用华为云北京四私有镜像库 `kuakua/digital-assistant`。域名为 `kuakua.liuliurq.com`。镜像和服务器职责分开，常规发版不会替换网关和宿主脚本。

## 首次安装

- 在阿里云宝塔 Nginx 的站点目录单独安装 deploy/gateway/nginx.conf。首次签证前仅加载其中 80 端口配置，保留 ACME 路径。以 /var/www/assistant-acme 为 webroot 用 Certbot 签发，续签后通过 nginx -t 再平滑重载。
- 阿里云 deploy 运行 assistant-tunnel.service。/etc/assistant-tunnel.env 设置 TARGET 和 PORT，目标为华为云 assistant-tunnel 账号及 SSH 端口。隧道私钥、经可信渠道核对的服务器公钥分别放在 /home/deploy/.ssh/assistant-tunnel 和 assistant-known-hosts。华为云目标账号仅允许来自网关的本地转发，PermitOpen 仅允许 127.0.0.1:8080，MaxSessions 为 0。
- 华为云 Ubuntu 24.04 安装 docker.io、docker-compose-v2，创建无特权 deploy 用户。将审核过的 deploy 目录复制到临时目录，以 root 执行 bash scripts/bootstrap.sh，然后移除安装副本。主目录 /opt/digital-assistant 仅 root 可访问，data 属于 UID 10001。仅使用独立 Actions 公钥，authorized_keys 条目前缀为 `restrict,command="sudo -n /opt/digital-assistant/bin/deploy.sh"`。日常本地维护密钥与流水线隔离。
- 服务器 .env 保留首次生成的 APP_ENCRYPTION_KEY 和 PUBLIC_ORIGIN。填入 TURNSTILE_SITE_KEY、TURNSTILE_SECRET_KEY、RESEND_API_KEY 和 RESEND_FROM，权限 0600。站点名需匹配 Turnstile，发信域名需通过 Resend 验证。主密钥单独离线备份，替换后旧模型配置无法解密。
- 用 SWR 只读凭据通过 docker --config /opt/digital-assistant/registry login 和 --password-stdin 登录。发布前校验 Compose 模板 SHA-256，不一致时直接终止。更新宿主模板和脚本时重新执行 bootstrap.sh，已保存的发行版本继续使用各自的 Compose 快照。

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
