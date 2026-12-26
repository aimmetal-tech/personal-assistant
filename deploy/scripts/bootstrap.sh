#!/usr/bin/env bash
# Run on the Ubuntu host as root after provisioning deploy and its SSH keys.
set -euo pipefail
cd "$(dirname "$0")/.."
id deploy >/dev/null
docker compose version
systemctl enable --now docker
base=/opt/digital-assistant
install -d -m 700 "$base" "$base/releases" "$base/backups" "$base/bin" "$base/registry"
install -d -o 10001 -g 10001 -m 700 "$base/data"
install -m 600 compose.yaml "$base/compose.yaml"
install -d -m 700 "$base/postgres"
install -m 644 postgres/init.sh "$base/postgres/init.sh"
if [[ ! -f $base/.env ]]; then
  umask 077
  printf 'PUBLIC_ORIGIN=https://kuakua.liuliurq.com\nAPP_ENCRYPTION_KEY=%s\n' "$(openssl rand -base64 32 | tr '+/' '-_')" > "$base/.env"
  printf 'POSTGRES_PASSWORD=%s\nAPP_DB_PASSWORD=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" >> "$base/.env"
fi
install -m 700 scripts/deploy.sh scripts/backup.sh "$base/bin/"
printf 'deploy ALL=(root) NOPASSWD: %s/bin/deploy.sh ""\n' "$base" | visudo -cf -
printf 'deploy ALL=(root) NOPASSWD: %s/bin/deploy.sh ""\n' "$base" > /etc/sudoers.d/assistant-deploy
chmod 440 /etc/sudoers.d/assistant-deploy
