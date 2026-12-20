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
docker compose exec -T web python -c 'from web.server import STATIC; print(*(p.name for p in (STATIC/"assets").glob("*.js")))' > chunks
python3 - <<'PY'
import re
import urllib.request
from pathlib import Path

paths = re.findall(r'(?:href|src)="(/assets/[^"]+)"', Path("login.html").read_text())
assert any(p.endswith(".js") for p in paths) and any(p.endswith(".css") for p in paths)
chunks = Path("chunks").read_text().split()
for page in ("Login", "App", "Settings"):
    assert any(name.startswith(page + "-") for name in chunks), page
paths.extend("/assets/" + name for name in chunks)
for path in set(paths):
    req = urllib.request.Request("http://127.0.0.1:8080" + path, headers={"Host":"smoke.invalid"})
    with urllib.request.urlopen(req, timeout=5) as response:
        assert response.status == 200 and response.read(1)
PY
test "$(curl -so /dev/null -w '%{http_code}' -H 'Host: smoke.invalid' http://127.0.0.1:8080/api/history)" = 401
docker compose exec -T web python -c 'import sqlite3; sqlite3.connect("/data/accounts.sqlite").execute("SELECT id FROM users")'
