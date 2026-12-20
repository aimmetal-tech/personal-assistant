#!/usr/bin/env bash
set -euo pipefail
export APP_IMAGE=${1:?image}
dir=$(mktemp -d)
cp deploy/compose.yaml "$dir/"
export PUBLIC_ORIGIN=https://smoke.invalid
export RESEND_FROM=test@smoke.invalid RESEND_API_KEY=offline TURNSTILE_SITE_KEY=offline TURNSTILE_SECRET_KEY=offline
export APP_ENCRYPTION_KEY
APP_ENCRYPTION_KEY=$(openssl rand -base64 32 | tr '+/' '-_')
cd "$dir"
export COMPOSE_PROJECT_NAME=assistant-smoke-$$
trap 'docker compose down --timeout 5; cd /; sudo rm -rf -- "$dir"' EXIT
sudo install -d -o 10001 -g 10001 -m 700 data
docker compose up -d --pull never --wait --wait-timeout 120
curl -fsS -H 'Host: smoke.invalid' http://127.0.0.1:8080/login > login.html
grep -q 'login.js' login.html
test "$(curl -so /dev/null -w '%{http_code}' -H 'Host: smoke.invalid' http://127.0.0.1:8080/api/history)" = 401
docker compose exec -T web python -c 'import sqlite3; sqlite3.connect("/data/accounts.sqlite").execute("SELECT id FROM users")'
