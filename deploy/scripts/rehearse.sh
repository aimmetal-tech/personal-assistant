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
services = {n: {"environment": env} for n in ("backend", "worker")}
if os.path.exists("cache-enabled"):
    services["assistant-redis"] = {"image": "redis:test", "environment": {"REDIS_PASSWORD": "abcdef"}}
if os.path.exists("legacy"):
    services["worker"]["environment"] = {}
print(json.dumps({"services": services}))
' ;;
  " image inspect redis:test ") exit 1 ;;
  " pull redis:test ") touch cache-pull; exit 1 ;;
  " stop -t 120 backend ") mv running paused ;;
  " start backend ") mv paused running ;;
  *" stop "*)
    rm -f running
    if [[ -f fail-stop ]]; then rm fail-stop; exit 1; fi ;;
  *" ps "*"service=postgres "*) echo database ;;
  *" ps "*"service=web "*)
    if [[ -f legacy-running ]]; then echo old-web; fi ;;
  *" ps "*"service=backend "*)
    if [[ -f running ]]; then echo backend; fi ;;
  *" ps "*"service=worker "*)
    if [[ -f restarting && $* != *status=running* ]]; then echo worker; fi ;;
  *" psql "*)
    cat revision ;;
  *" pg_dump "*)
    if [[ -f restarting ]]; then touch unsafe-dump; fi
    if [[ -f fail-backup ]]; then rm fail-backup; exit 1; fi
    echo archive ;;
  *" pg_restore "*) grep -qx archive ;;
  *" run "*" migrate "*)
    touch migrated
    if [[ -f change-schema ]]; then mv change-schema revision; fi
    if [[ -f fail-migrate ]]; then rm fail-migrate; exit 1; fi ;;
  *" up "*" postgres "*) exit 0 ;;
  *" up "*)
    echo "$BACKEND_IMAGE $FRONTEND_IMAGE" > running
    printf '%s\n' "${SITE_LLM_API_KEY-local}" "${SITE_LLM_BASE_URL-local}" "${SITE_LLM_MODEL-local}" >> running
    if [[ -f fail-up ]]; then rm fail-up; exit 1; fi ;;
esac
SH
cat > bin/curl <<'SH'
#!/usr/bin/env bash
if [[ $* == *https:* && -f gateway-offline ]]; then exit 22; fi
if [[ $* == *https:* && -f fail-gateway ]]; then rm fail-gateway; exit 22; fi
test -s running
SH
chmod +x bin/{docker,curl}
mkdir -p data/test/files/previews
echo sample > data/test/files/source
touch data/accounts.sqlite
export DEPLOY_SSH_KEY=fake DEPLOY_KNOWN_HOSTS=fake DEPLOY_USER=fake DEPLOY_HOST=fake DEPLOY_PORT=22
remote() {
  local digest= frontend=
  if [[ $1 == release ]]; then
    digest=sha256:$(printf %s "backend-$2" | sha256sum | cut -d' ' -f1)
    frontend=sha256:$(printf %s "frontend-$2" | sha256sum | cut -d' ' -f1)
  fi
  ACTION=$1 VERSION=v1.0.$2 BACKEND_DIGEST=$digest FRONTEND_DIGEST=$frontend ENV_FILE=${3:-} bash deploy/scripts/remote.sh > log 2>&1
}
release() { remote release "$1" "${2:-}"; }
literal=$'canary =#$(touch injected) "quote" \' \\ $HOME 中文 '
site=$'SITE_LLM_MODEL=\r\n\r\nSITE_LLM_API_KEY='"$literal"
if release 1 "$site"; then exit 1; fi
echo rev_1 > revision
pair="v1.0.1 sha256:$(printf %s backend-1 | sha256sum | cut -d' ' -f1) sha256:$(printf %s frontend-1 | sha256sum | cut -d' ' -f1)"
printf '%s\n' "$pair" > postgres-write-enabled
if release 2 "$site"; then exit 1; fi
touch legacy-running
if release 1 "$site"; then exit 1; fi
test ! -f migrated
rm legacy-running
mkdir backups/20000101T000000000000Z
touch -d '8 days ago' backups/20000101T000000000000Z
release 1 "$site"
test ! -e backups/20000101T000000000000Z
grep -qF "backend@$(cat current/backend)" running
grep -qF "frontend@$(cat current/frontend)" running
if bin/deploy.sh <<< "release v1.0.1 $(cat current/backend) $(cat current/backend) $(sha256sum compose.yaml | cut -d' ' -f1)"; then exit 1; fi
test "$(stat -c %a active.site)" = 600
test "$(wc -l < active.site)" -eq 12
printf '%s\n\n\n' "$literal" | cmp - <(tail -n +2 running)
test ! -e injected
if grep -q canary log; then exit 1; fi
cmp revision current/schema
if bin/backup.sh --deployment; then exit 1; fi
cp running initial
test ! -e cache-pull
touch cache-enabled
if release 2; then exit 1; fi
test -e cache-pull
cmp initial running
rm cache-enabled
touch restarting
bin/backup.sh && exit 1 || test "$?" = 67
test ! -e unsafe-dump
cmp initial running
rm restarting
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
for failure in fail-stop fail-backup fail-migrate fail-up fail-gateway; do
  rm -f migrated
  touch "$failure"
  if release 2 "SITE_LLM_API_KEY=canary-new"; then exit 1; fi
  test ! -e "$failure"
  if [[ $failure == fail-backup ]]; then test ! -e migrated; fi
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
touch gateway-offline
if release 3 "$site"; then exit 1; fi
test ! -e running
rm gateway-offline
remote rollback 1 "$site"
cmp initial running
echo rev_2 > change-schema
touch fail-gateway
if release 3 "$site"; then exit 1; fi
test ! -e running
test ! -e releases/v1.0.3
release 3 "$site"
cmp revision current/schema
cp running new_schema
if remote rollback 1; then exit 1; fi
cmp new_schema running
test "$(readlink current)" = releases/v1.0.3
for i in 4 5 6; do release "$i"; done
test "$(find releases -mindepth 1 -type d | wc -l)" -eq 5
test "$(readlink current)" = releases/v1.0.6
cmp original .env
if compgen -G 'releases/.pending.*' >/dev/null; then exit 1; fi
if remote rollback 2; then exit 1; fi
for copy in backups/*; do
  (cd "$copy" && sha256sum -c SHA256SUMS >/dev/null)
  grep -qx archive "$copy/assistant.dump"
  tar -xOf "$copy/files.tar" ./test/files/source | cmp - data/test/files/source
done
echo "SQLite cutover, schema guards, ENV_FILE, paired rollback, retention and backup packaging verified"
