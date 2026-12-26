#!/usr/bin/env bash
# Root-owned forced command. No caller-provided paths, flags or shell commands.
set -euo pipefail
umask 077
cd /opt/digital-assistant
export DOCKER_CONFIG=$PWD/registry
exec 9>deployment.lock
flock -n 9 || exit 75
read -r action version digest frontend template extra
[[ $version =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ && -z $extra ]] || exit 64
repo=swr.cn-north-4.myhuaweicloud.com/kuakua/digital-assistant
target=releases/$version
size=
if [[ $action =~ ^site:([1-9][0-9]{0,4}):(release|rollback)$ ]]; then
  size=${BASH_REMATCH[1]}
  action=${BASH_REMATCH[2]}
fi
case "$action" in
  release)
    [[ $digest =~ ^sha256:[a-f0-9]{64}$ ]] || exit 64
    [[ $frontend =~ ^sha256:[a-f0-9]{64}$ ]] || exit 64
    [[ $template =~ ^[a-f0-9]{64}$ ]] || exit 64
    spec=compose.yaml
    if [[ -d $target ]]; then
      spec="$target/compose.yaml"
      [[ $(cat "$target/frontend") == "$frontend" ]] || exit 65
      [[ $(cat "$target/backend") == "$digest" ]] || exit 65
    fi
    [[ $(sha256sum "$spec" | cut -d' ' -f1) == "$template" ]] || {
      echo 'Compose template mismatch. Install the reviewed template first.' >&2
      exit 65
    } ;;
  rollback)
    [[ -z $digest && -z $template && -z $frontend && -f $target/frontend && -f $target/backend && -s $target/schema ]] || exit 66
    frontend=$(cat "$target/frontend")
    digest=$(cat "$target/backend") ;;
  *) exit 64 ;;
esac
stage=$(mktemp -d releases/.pending.XXXXXX)
trap 'rm -rf -- "$stage"' EXIT
if [[ -n $size ]]; then
  python3 -c '
import sys

allowed = [
    "SITE_LLM_BASE_URL",
    "SITE_LLM_API_KEY",
    "SITE_LLM_MODEL",
    "SITE_LLM_PROTOCOL",
    "SITE_EMBEDDING_API_KEY",
    "SITE_RERANK_BASE_URL",
    "SITE_RERANK_API_KEY",
    "SITE_RERANK_MODEL",
    "SITE_RERANK_PROTOCOL",
    "SITE_DASHSCOPE_BASE_URL",
    "SITE_DASHSCOPE_API_KEY",
    "SITE_DASHSCOPE_INTENT_MODEL",
]
size = int(sys.argv[1])
raw = sys.stdin.buffer.read(size + 1)
if len(raw) != size or b"\0" in raw:
    sys.exit("Invalid ENV_FILE payload")
try:
    lines = raw.decode().replace("\r\n", "\n").split("\n")
except UnicodeDecodeError:
    sys.exit("Invalid ENV_FILE encoding")
values = {}
for line in lines:
    if not line:
        continue
    key, sep, value = line.partition("=")
    if not sep or key not in allowed or key in values or "\r" in value:
        sys.exit("Invalid ENV_FILE entry")
    values[key] = value
if not values:
    sys.exit("No ENV_FILE entries")
for key in allowed:
    print(key, "=", values.get(key, ""), sep="")
' "$size" > "$stage/site"
fi
old=$(readlink current || true)
# The first PostgreSQL version must be the pair used for the offline import.
if [[ -z $old || ! -f $old/frontend ]]; then
  if [[ -n $old || -f data/accounts.sqlite ]]; then
    [[ $action == release && -f postgres-write-enabled &&
       $(cat postgres-write-enabled) == "$version $digest $frontend" ]] || {
      echo 'SQLite cutover is locked or the approved image pair differs' >&2
      exit 67
    }
  fi
  bin/backup.sh --check-stopped
  old=
fi
for image in "$repo-backend@$digest" "$repo-frontend@$frontend"; do
  if [[ $action == release ]] || ! docker image inspect "$image" >/dev/null 2>&1; then
    docker pull "$image"
  fi
done

if [[ ! -d $target ]]; then
  mkdir "$stage/version"
  cp compose.yaml "$stage/version/compose.yaml"
  printf '%s\n' "$digest" > "$stage/version/backend"
  printf '%s\n' "$frontend" > "$stage/version/frontend"
  candidate=$stage/version
else
  candidate=$target
fi
compose() (
  local profile=$1 site=$2 entry
  shift 2
  if [[ -f $site ]]; then
    while IFS= read -r entry; do export "$entry"; done < "$site"
  fi
  BACKEND_IMAGE="$repo-backend@$(cat "$profile/backend")" \
  FRONTEND_IMAGE="$repo-frontend@$(cat "$profile/frontend")" docker compose --project-directory "$PWD" \
    --env-file .env -p digital-assistant -f "$profile/compose.yaml" "$@"
)
schema_revision() {
  local revision
  revision=$(compose "$1" "$2" exec -T postgres psql -XAt -v ON_ERROR_STOP=1 -U da_owner -d assistant \
    -c 'SELECT version_num FROM alembic_version') || return 1
  [[ $revision =~ ^[a-zA-Z0-9_]+$ ]] || return 1
  printf '%s\n' "$revision"
}
compatible() {
  local revision
  revision=$(schema_revision "$1" "$2") || return 1
  [[ -s $1/schema && $(cat "$1/schema") == "$revision" ]]
}
start() {
  compose "$1" "$2" up -d --pull never --remove-orphans --wait --wait-timeout 120 &&
    curl -fsS --max-time 10 -H 'Host: kuakua.liuliurq.com' http://127.0.0.1:8080/readyz &&
    curl -fsS --max-time 15 https://kuakua.liuliurq.com/readyz
}
cache_image=$(compose "$candidate" "$stage/site" config --format json | python3 -c '
import json
import re
import sys

services = json.load(sys.stdin)["services"]
if cache := services.get("assistant-redis"):
    if not re.fullmatch("[0-9a-fA-F]+", cache["environment"]["REDIS_PASSWORD"]):
        sys.exit("Set a hexadecimal REDIS_PASSWORD for assistant-redis")
    print(cache["image"])
if not sys.argv[2]:
    sys.exit(0)
with open(sys.argv[1]) as source:
    for line in source:
        key, value = line.rstrip("\n").split("=", 1)
        for name in ("backend", "worker"):
            # Compose config escapes dollar signs for re-interpolation.
            if services[name]["environment"].get(key) not in (value, value.replace("$", "$$")):
                sys.exit("Compose template incompatible with ENV_FILE")
' "$stage/site" "$size")
if [[ -n $cache_image ]] && ! docker image inspect "$cache_image" >/dev/null 2>&1; then
  docker pull "$cache_image"
fi
if [[ $action == rollback ]] && ! compatible "$candidate" "$stage/site"; then
  echo 'Rollback requires an identical database revision' >&2
  exit 68
fi
if [[ -f active.site ]]; then cp active.site "$stage/old"; fi
recover() {
  trap - ERR HUP INT TERM
  echo 'Deployment failed' >&2
  compose "$candidate" "$stage/site" stop frontend backend worker || true
  bin/backup.sh --check-stopped || {
    echo 'Could not verify writer shutdown. Recovery blocked.' >&2
    exit 2
  }
  if [[ -f $stage/old ]]; then mv -f "$stage/old" active.site; else rm -f active.site; fi
  if [[ -n $old ]]; then
    compatible "$old" active.site || {
      echo 'Database revision changed or unavailable. Writers remain stopped.' >&2
      exit 2
    }
    if ! start "$old" active.site; then
      echo 'Recovery failed. Stopping application services.' >&2
      compose "$old" active.site stop frontend backend worker
      exit 2
    fi
    echo "Recovered $old" >&2
  fi
  exit 1
}
trap recover ERR HUP INT TERM
if [[ -n $old ]]; then compose "$old" active.site stop frontend backend worker || recover; fi
compose "$candidate" "$stage/site" up -d --pull never --wait postgres || recover
bin/backup.sh --deployment || recover
if [[ $action == release ]]; then
  compose "$candidate" "$stage/site" run --rm --no-deps migrate || recover
  if [[ $candidate != "$target" ]]; then
    schema_revision "$candidate" "$stage/site" > "$candidate/schema" || recover
  fi
fi
compatible "$candidate" "$stage/site" || recover
start "$candidate" "$stage/site" || recover
if [[ $candidate != "$target" ]]; then
  mv "$candidate" "$target"
  candidate=$target
fi
if [[ -n $size ]]; then mv "$stage/site" active.site; else rm -f active.site; fi
ln -sfn "$target" current.next
mv -Tf current.next current
trap - ERR HUP INT TERM
touch "$target"
echo "Active $version $digest $frontend"
mapfile -t versions < <(find releases -mindepth 1 -maxdepth 1 -type d -name 'v*' -printf '%T@ %p\n' | sort -rn | cut -d' ' -f2)
for path in "${versions[@]:5}"; do
  [[ $path != "$target" ]] || continue
  [[ -f $path/frontend ]] || continue
  for service in backend frontend; do
    previous=$(cat "$path/$service")
    if ! grep -lFx "$previous" releases/v*/"$service" | grep -qvFx "$path/$service"; then
      docker image rm "$repo-$service@$previous" >/dev/null || echo "Image retained $previous" >&2
    fi
  done
  rm -rf -- "$path"
done
