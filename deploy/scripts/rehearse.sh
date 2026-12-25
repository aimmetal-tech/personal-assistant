#!/usr/bin/env bash
# Use a disposable Linux container with only deploy/ mounted at /src, no Docker socket.
set -euo pipefail
src=$(cd "$(dirname "$0")/.." && pwd)
umask 077
sandbox=$(mktemp -d /tmp/assistant-rehearse.XXXXXX)
trap 'rm -rf -- "$sandbox"' EXIT
cd "$sandbox"
mkdir data bin backups releases registry
for script in backup deploy; do
  sed "s|^cd /opt/digital-assistant$|cd \"$sandbox\"|" "$src/scripts/$script.sh" > "bin/$script.sh"
  grep -Fxq "cd \"$sandbox\"" "bin/$script.sh"
done
cp "$src/compose.yaml" .
ln -s "$src" deploy
printf 'APP_ENCRYPTION_KEY=server-only\nSITE_LLM_API_KEY=local\n' > .env
cp .env original
cat > bin/ssh <<'SH'
#!/usr/bin/env bash
[[ ! -v ENV_FILE && $* != *canary* ]] || exit 1
exec bin/deploy.sh
SH
chmod +x bin/ssh bin/*.sh
export PATH="$PWD/bin:$PATH"
cat > bin/docker <<'SH'
#!/usr/bin/env bash
[[ $* != *canary* ]] || exit 1
case " $* " in
  *" config --format json "*)
    python3 -c '
import json
import os

env = {k: v.replace("$", "$$") for k, v in os.environ.items() if k.startswith("SITE_")}
services = {n: {"environment": env} for n in ("web", "worker")}
if os.path.exists("legacy"):
    services["worker"]["environment"] = {}
print(json.dumps({"services": services}))
' ;;
  *" stop "*)
    rm -f running
    if [[ -f fail-stop ]]; then rm fail-stop; exit 1; fi ;;
  *" up "*)
    echo "$APP_IMAGE" > running
    printf '%s\n' "${SITE_LLM_API_KEY-local}" "${SITE_LLM_BASE_URL-local}" "${SITE_LLM_MODEL-local}" >> running
    if [[ -f fail-up ]]; then rm fail-up; exit 1; fi ;;
esac
SH
cat > bin/curl <<'SH'
#!/usr/bin/env bash
if [[ $* == *https:* && -f fail-gateway ]]; then rm fail-gateway; exit 22; fi
test -s running
SH
chmod +x bin/{docker,curl}
python3 -c 'import sqlite3; db=sqlite3.connect("data/accounts.sqlite"); db.execute("CREATE TABLE sample AS SELECT 42 AS id")'
export DEPLOY_SSH_KEY=fake DEPLOY_KNOWN_HOSTS=fake DEPLOY_USER=fake DEPLOY_HOST=fake DEPLOY_PORT=22
remote() {
  local digest=
  if [[ $1 == release ]]; then digest=sha256:$(printf %s "$2" | sha256sum | cut -d' ' -f1); fi
  ACTION=$1 VERSION=v1.0.$2 DIGEST=$digest ENV_FILE=${3:-} bash deploy/scripts/remote.sh > log 2>&1
}
release() { remote release "$1" "${2:-}"; }
literal=$'canary =#$(touch injected) "quote" \' \\ $HOME 中文 '
site=$'SITE_LLM_MODEL=\r\n\r\nSITE_LLM_API_KEY='"$literal"
release 1 "$site"
test "$(stat -c %a active.site)" = 600
test "$(wc -l < active.site)" -eq 12
printf '%s\n\n\n' "$literal" | cmp - <(tail -n +2 running)
test ! -e injected
if grep -q canary log; then exit 1; fi
cp running initial
cp active.site saved
for invalid in 'APP_ENCRYPTION_KEY=canary' 'SITE_UNKNOWN=canary' 'SITE_LLM_MODEL' \
  $'SITE_LLM_MODEL=canary\nSITE_LLM_MODEL=' $'SITE_LLM_MODEL=a\rb' $'\n' ' SITE_LLM_MODEL=canary'; do
  if release 2 "$invalid"; then exit 1; fi
  if grep -q canary log; then exit 1; fi
done
if bin/deploy.sh <<< "release v1.0.2 sha256:$(printf %064d 0) $(printf %064d 0)"; then exit 1; fi
if bin/deploy.sh <<< "rollback v1.0.1 extra"; then exit 1; fi
touch legacy
if remote rollback 1 "$site"; then exit 1; fi
rm legacy
if printf 'site:100:rollback v1.0.1\nSITE_LLM_MODEL=x' | bin/deploy.sh; then exit 1; fi
for failure in fail-stop fail-up fail-gateway; do
  touch "$failure"
  if release 2 "SITE_LLM_API_KEY=canary-new"; then exit 1; fi
  test ! -e "$failure"
  test ! -e releases/v1.0.2
  test "$(readlink current)" = releases/v1.0.1
  cmp initial running
  cmp saved active.site
  if grep -q canary log; then exit 1; fi
done
touch fail-up
if remote rollback 1 ""; then exit 1; fi
cmp saved active.site
cmp initial running
release 2
test ! -e active.site
test "$(tail -1 running)" = local
remote rollback 1 "$site"
cmp initial running
for i in 3 4 5 6; do release "$i"; done
test "$(find releases -mindepth 1 -type d | wc -l)" -eq 5
test "$(readlink current)" = releases/v1.0.6
cmp original .env
if compgen -G 'releases/.pending.*' >/dev/null; then exit 1; fi
if remote rollback 2; then exit 1; fi
python3 - <<'PY'
import sqlite3
from pathlib import Path

copies = list(Path("backups").glob("*/accounts.sqlite"))
assert len(copies) == 10, len(copies)
for path in copies:
    assert sqlite3.connect(path).execute("select id from sample").fetchone() == (42,)
print("ENV_FILE, rollback, retention and SQLite backups verified")
PY
