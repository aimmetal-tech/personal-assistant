#!/usr/bin/env bash
set -euo pipefail
export BACKEND_IMAGE=${1:?backend} FRONTEND_IMAGE=${2:?frontend}
export POSTGRES_PASSWORD=offline_owner APP_DB_PASSWORD=offline_app TRUSTED_PROXY=127.0.0.1
dir=$(mktemp -d)
cp deploy/compose.yaml "$dir/"
sed -i 's/127.0.0.1:8080:3000/127.0.0.1::3000/' "$dir/compose.yaml"
cp -r deploy/postgres "$dir/"
cp deploy/scripts/backup.sh "$dir/"
export PUBLIC_ORIGIN=https://smoke.invalid
export RESEND_FROM=test@smoke.invalid RESEND_API_KEY=offline TURNSTILE_SITE_KEY=offline TURNSTILE_SECRET_KEY=offline
export APP_ENCRYPTION_KEY
APP_ENCRYPTION_KEY=$(openssl rand -base64 32 | tr '+/' '-_')
cd "$dir"
export COMPOSE_PROJECT_NAME=assistant-smoke-$(openssl rand -hex 6)
trap 'docker compose down -v --timeout 5; cd /; sudo rm -rf -- "$dir"' EXIT
sudo install -d -o 10001 -g 10001 -m 700 data
docker compose up -d --wait postgres
docker compose run --rm --no-deps migrate
docker compose up -d --pull never --wait --wait-timeout 120
export SMOKE_ORIGIN="http://$(docker compose port frontend 3000)"
curl -fsS -H 'Host: smoke.invalid' "$SMOKE_ORIGIN/login" > login.html
docker compose exec -T frontend node -e 'console.log(require("fs").readdirSync("dist/assets").filter(x=>x.endsWith(".js")).join(" "))' > chunks
python3 - <<'PY'
import os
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
    req = urllib.request.Request(os.environ["SMOKE_ORIGIN"] + path, headers={"Host":"smoke.invalid"})
    with urllib.request.urlopen(req, timeout=5) as response:
        assert response.status == 200 and response.read(1)
PY
test "$(curl -so /dev/null -w '%{http_code}' -H 'Host: smoke.invalid' "$SMOKE_ORIGIN/api/history")" = 401
docker compose exec -T frontend node -e 'if (Object.keys(process.env).some(k=>/^(SITE_|APP_|RESEND_|TURNSTILE_|DATABASE_|POSTGRES_)/.test(k))) process.exit(1)'
db() { docker compose exec -T postgres "$@"; }
docker compose run --rm --no-deps -T backend python - <<'PY'
from pathlib import Path
from assistant.database.session import session
from assistant.mcp_server.dao import save

for uid in ("left", "right"):
    with session(Path("/data/users") / uid) as db:
        assert save(db, "notes", title=uid, body="private")["id"] == 1
PY
mkdir backups
sudo mkdir -p data/test/files
echo attachment | sudo tee data/test/files/source >/dev/null
sed -i "s|^cd /opt/digital-assistant$|cd $dir|;s/project=digital-assistant/project=$COMPOSE_PROJECT_NAME/" backup.sh
sudo bash backup.sh
for service in backend worker; do
  test -n "$(docker compose ps -q --status running "$service")"
done
docker compose stop worker
sed 's/pg_dump -U da_owner/pg_dump -U missing_role/' backup.sh > fail.sh
if sudo bash fail.sh; then exit 1; fi
test -n "$(docker compose ps -q --status running backend)"
test -z "$(docker compose ps -q --status running worker)"
docker compose stop frontend backend
sudo chown -R "$(id -u):$(id -g)" backups
cd backups/*
sha256sum -c SHA256SUMS
tar -xf files.tar
grep -qx attachment test/files/source
cd "$dir"
db createdb -U da_owner cold_restore
db pg_restore -U da_owner -d cold_restore --exit-on-error < backups/*/assistant.dump
docker compose run --rm --no-deps -T backend python - <<'PY'
import os
from pathlib import Path
from sqlalchemy import func, select
from assistant.database.session import session
from assistant.mcp_server.do import NoteDO

os.environ["DATABASE_URL"] = os.environ["DATABASE_URL"].rsplit("/", 1)[0] + "/cold_restore"
for uid in ("left", "right"):
    with session(Path("/data/users") / uid) as db:
        assert db.scalar(select(func.current_database())) == "cold_restore"
        assert db.scalar(select(func.current_user())) == "da_app"
        assert db.execute(select(NoteDO.id, NoteDO.title)).all() == [(1, uid)]
with session(None) as db:
    assert db.scalar(select(NoteDO)) is None
PY
test "$(db psql -U da_owner cold_restore -Atc 'SELECT version_num FROM alembic_version')" = "$(db psql -U da_owner assistant -Atc 'SELECT version_num FROM alembic_version')"
