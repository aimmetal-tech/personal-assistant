#!/usr/bin/env bash
set -euo pipefail
umask 077
install -d -m 700 /opt/rsshub
if [[ ! "$(dirname "$0")/compose.yaml" -ef /opt/rsshub/compose.yaml ]]; then
    install -m 600 "$(dirname "$0")/compose.yaml" /opt/rsshub/compose.yaml
fi
cd /opt/rsshub
if [[ ! -f .env ]]; then
    printf 'RSSHUB_KEY=%s\nBROWSERLESS_TOKEN=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" > .env
fi
if ! docker network inspect kuakua-feeds >/dev/null 2>&1; then
    docker network create --driver bridge --subnet 172.30.87.0/24 --gateway 172.30.87.1 \
        --opt com.docker.network.bridge.name=br-kuakua-rss kuakua-feeds
fi
[[ $(docker network inspect -f '{{.Driver}}:{{index .Options "com.docker.network.bridge.name"}}:{{(index .IPAM.Config 0).Gateway}}' kuakua-feeds) == bridge:br-kuakua-rss:172.30.87.1 ]]
cat >/etc/systemd/system/kuakua-feed-proxy.socket <<'EOF'
[Unit]
DefaultDependencies=no
Conflicts=shutdown.target
Before=shutdown.target
After=docker.service
Requires=docker.service
[Socket]
ListenStream=172.30.87.1:17890
BindToDevice=br-kuakua-rss
[Install]
WantedBy=multi-user.target
EOF
cat >/etc/systemd/system/kuakua-feed-proxy.service <<'EOF'
[Service]
ExecStart=/usr/lib/systemd/systemd-socket-proxyd 127.0.0.1:7890
DynamicUser=yes
NoNewPrivileges=yes
EOF
systemctl daemon-reload
systemctl enable --now kuakua-feed-proxy.socket
docker compose config -q
docker compose up -d --wait --wait-timeout 150
docker compose exec -T rsshub sh -ec 'curl -fsS "http://localhost:1200/hackernews/best?key=$ACCESS_KEY&format=json"' |
    python3 -c 'import json,sys; items=json.load(sys.stdin)["items"]; assert items; print("Hacker News:",len(items))'
